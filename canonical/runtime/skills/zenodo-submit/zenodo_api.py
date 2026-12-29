"""Zenodo InvenioRDM deposits. Remote links are never used as request destinations."""
from __future__ import annotations

import contextlib
import hashlib
import http.client
import os
from pathlib import Path
import re
import stat
import tempfile
import time
from urllib.parse import quote, urlencode

from zenodo_package import (MIB, PUBLIC, Refused, decode, digest, doi, encode, identifier,
                            inspect_package, metadata, path_of, read, relative, require, screen, validate)

MEDIA = "application/vnd.inveniordm.v1+json"
HOSTS = {"sandbox": "sandbox.zenodo.org", "production": "zenodo.org"}
RECORDS = "/api/records"
REJECTIONS = (400, 401, 403, 404, 409, 412, 415, 422, 429)


class APIError(Refused):
    def __init__(self, status, wait=None):
        self.status = status
        message = f"Zenodo HTTP {status}"
        if status == 429:
            message += ", rate limited"
            if wait and re.fullmatch(r"[0-9]{1,9}", wait):
                message += f" (Retry-After {wait} s)"
        super().__init__(message)


class Client:
    def __init__(self, environment, token):
        self.host = HOSTS[environment]
        self.environment = environment
        self.token = token
        self.identity = {"environment": environment, "host": self.host,
                         "credential_id": hashlib.sha256(token.encode()).hexdigest()[:24] if token else None}

    def call(self, method, path, body=None, *, status=(200,), etag=None, public=False):
        require(path.startswith("/api/") and not any(x in path for x in ("..", "\\", "#", "\r", "\n")),
                "invalid API route")
        # Zenodo negotiates records and file operations independently. The
        # records vendor type on a file route is rejected with HTTP 406.
        is_file = re.fullmatch(r"/api/records/[^/]+/(?:draft/)?files(?:/.*)?", path)
        headers = {"Accept": "application/json" if is_file else MEDIA,
                   "User-Agent": "ai-agents-skills/zenodo-submit (research archive client)"}
        if public:
            require(method == "GET" and path.startswith("/api/vocabularies/licenses"), "invalid public request")
            headers["Accept"] = "application/json"
        else:
            require(self.token and re.fullmatch(r"[!-~]+", self.token), "missing or invalid Zenodo token")
            headers["Authorization"] = "Bearer " + self.token
        if etag is not None:
            # Zenodo sends a quoted numeric ETag but parses If-Match as an integer.
            require(re.fullmatch(r'"[0-9]+"', etag), "invalid revision ETag")
            headers["If-Match"] = etag[1:-1]
        if isinstance(body, (dict, list)):
            body = encode(body)
            screen(body, self.token)
            # The vendor media type selects the response only. Zenodo
            # rejects it on JSON request bodies with HTTP 415.
            headers["Content-Type"] = "application/json"
        elif body is not None:
            require(method == "PUT" and path.endswith("/content"), "unexpected binary transfer")
            headers["Content-Type"] = "application/octet-stream"
            headers["Content-Length"] = str(os.fstat(body.fileno()).st_size)
        conn = http.client.HTTPSConnection(self.host, timeout=90, blocksize=MIB)
        try:
            conn.request(method, path, body=body, headers=headers)
            response = conn.getresponse()
            if response.status not in status:
                raise APIError(response.status, response.getheader("Retry-After"))
            data = response.read(8 * MIB + 1)
            require(len(data) <= 8 * MIB, "Zenodo response too large")
            obj = decode(data) if data else {}
            require(not self.token or self.token.encode() not in encode(obj), "credential echoed by API")
            tag = response.getheader("ETag")
            if tag and re.fullmatch(r'"[a-zA-Z0-9._:-]+"', tag):
                obj["_etag"] = tag
            return obj
        finally:
            conn.close()

    def probe(self):
        result = self.call("GET", "/api/user/records?size=1")
        require(isinstance(result.get("hits", {}).get("hits"), list), "unknown authenticated response")
        return {"authenticated_read": True, "write_permissions_verified": False}

    def licenses(self, query):
        screen(query.encode(), self.token)
        path = "/api/vocabularies/licenses?" + urlencode({"q": query, "size": 20})
        data = self.call("GET", path, public=True)
        return [{"id": row["id"], "name": row.get("title", {}).get("en")}
                for row in data["hits"]["hits"]]

    def record(self, record_id, suffix=""):
        rid = identifier(record_id)
        result = self.call("GET", RECORDS + "/" + rid + suffix)
        require(identifier(result.get("id")) == rid, "unexpected record ID; check the selected version")
        return result


def private_root(api):
    require(api.token, "Zenodo token required for this operation")
    root = path_of(Path.home() / ".local/share/ai-agents-skills/zenodo-submit" /
                   api.environment / api.identity["credential_id"])
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(path_of(root) == root and root.is_dir(), "unsafe receipt directory")
    if os.name == "posix":
        info = root.stat()
        require(info.st_uid == os.geteuid() and info.st_mode & 0o077 == 0, "private receipt directory required")
    return root


@contextlib.contextmanager
def locked(root):
    path = path_of(root / "writer.lock")
    fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0), 0o600)
    with os.fdopen(fd, "r+b") as f:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "invalid state lock")
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def save(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        tmp = Path(handle.name)
        try:
            handle.write(encode(data) + b"\n")
            handle.flush()
            os.fsync(handle.fileno())
            handle.close()
            os.replace(tmp, path)
            if os.name == "posix":
                fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
        finally:
            tmp.unlink(missing_ok=True)


def record_path(root, rid):
    return root / ("record-" + identifier(rid) + ".json")


def load_receipt(root, rid):
    marker = decode(read(record_path(root, rid)))
    key = marker["plan_sha256"]
    require(re.fullmatch(r"[0-9a-f]{64}", key), "invalid receipt key")
    data = decode(read(root / (key + ".json"), 64*MIB))
    require(data["id"] == rid and digest(data["plan"]) == key, "receipt identity mismatch")
    return data


def write_receipt(root, data, **updates):
    data.update(updates, updated_at=time.time())
    key = digest(data["plan"])
    save(root / (key + ".json"), data)
    if data.get("id"):
        save(record_path(root, data["id"]), {"plan_sha256": key})


def public_receipt(data):
    plan = data["plan"]
    result = {k: data[k] for k in ("id", "phase", "doi", "concept_doi", "parent_id", "review_sha256",
                                  "record_url", "updated_at", "completed_files") if k in data}
    result.update(action=plan["action"], environment=plan["environment"], plan_sha256=digest(plan),
                  evidence=plan["package"].get("evidence"), base_id=plan.get("base_id"))
    if data.get("id") and result["phase"] != "published":
        result["draft_url"] = "https://" + plan["host"] + "/uploads/" + data["id"]
    return result


def pid(obj):
    value = obj.get("pids", {}).get("doi", {}).get("identifier")
    return doi(value) if value else None


def require_public(obj):
    access = obj.get("access", {})
    require(access.get("record") == "public" and access.get("files") == "public"
            and not (access.get("embargo") or {}).get("active"), "only public deposits supported")


def inventory(response):
    entries = response.get("entries")
    if isinstance(entries, dict):
        entries = list(entries.values())
    require(isinstance(entries, list), "missing Zenodo file inventory")
    result = {}
    for row in entries:
        name = str(relative(row["key"], flat=True))
        require(name not in result, "duplicate remote file")
        result[name] = row
    return result


def file_info(entry):
    size, checksum = entry.get("size"), entry.get("checksum")
    require(type(size) in (float, int) and size >= 0 and int(size) == size and isinstance(checksum, str)
            and re.fullmatch(r"md5:[a-f0-9]{32}|sha256:[a-f0-9]{64}", checksum), "unverifiable remote file")
    return {"key": entry["key"], "size": int(size), "checksum": checksum}


def match_file(remote, approved):
    value = file_info(remote)
    require(remote.get("status", "completed") == "completed" and value["size"] == approved["size"]
            and value["key"] == approved["key"], "unexpected remote file state or size")
    algorithm, checksum = value["checksum"].split(":")
    if "checksum" in approved:  # Existing file on a metadata-only edit.
        require(approved["checksum"] == value["checksum"], "published file changed")
    else:
        require(approved[algorithm] == checksum, "Zenodo file checksum mismatch")
    return value


def record_version(obj):
    parent = identifier(obj["parent"]["id"])
    version = obj["versions"]["index"]
    require(type(version) is int and version > 0, "invalid record version")
    return parent, version


def published_files(api, record):
    info = record.get("files", {})
    if info.get("entries") is None:
        info = api.call("GET", f"{RECORDS}/{identifier(record['id'])}/files")
    return inventory(info)


def check_doi(plan, obj):
    value = pid(obj)
    settings = plan["package"]["doi"]
    if settings.get("identifier"):
        require(value == settings["identifier"], "different DOI returned by Zenodo")
    if value:
        provider = obj["pids"]["doi"].get("provider")
        if settings["mode"] == "existing" or settings.get("provider") == "external":
            require(provider == "external", "unexpected DOI provider")
        else:
            require(provider == "datacite", "unexpected DOI provider")
        if plan["action"] == "new-version":
            require(value not in (plan["previous_doi"], plan["concept_doi"]), "new version reused an existing DOI")
    if plan.get("concept_doi") and pid(obj["parent"]):
        require(pid(obj["parent"]) == plan["concept_doi"], "record family DOI changed")
    return value


def base_record(api, rid, *, latest):
    # /versions/latest redirects on Zenodo. Check the explicitly requested
    # published record and never forward a bearer credential to a redirect.
    original = api.record(rid)
    require_public(original)
    require(original.get("is_published") is True, "expected a published record")
    parent, index = record_version(original)
    provider = original.get("pids", {}).get("doi", {}).get("provider")
    require(pid(original) and provider in ("external", "datacite"), "cannot confirm original DOI provider")
    if latest:
        require(provider != "external", "Zenodo cannot version records with external DOIs")
        require(original["versions"].get("is_latest") is True, "select the latest published version")
    files = [file_info(row) for _, row in sorted(published_files(api, original).items())]
    require(files, "expected published files")
    return {"id": rid, "parent_id": parent, "version_index": index, "revision_id": original["revision_id"],
            "metadata": original["metadata"], "custom_fields": original.get("custom_fields", {}),
            "files": files, "doi": pid(original), "doi_provider": provider, "concept_doi": pid(original["parent"])}


def make_plan(api, args, snapshot=None):
    action = args.command if args.command in ("new-version", "edit-metadata") else "new"
    plan = {**api.identity, "action": action}
    if action != "new":
        rid = identifier(args.record_id)
        old = base_record(api, rid, latest=action == "new-version")
        plan.update(base_id=rid, parent_id=old["parent_id"], base_sha256=digest(old),
                    base_version=old["version_index"], previous_doi=old["doi"], concept_doi=old["concept_doi"])
    if action == "edit-metadata":
        changes = decode(read(args.metadata))
        require(changes and changes.keys() <= {"title", "description", "creators", "contributors",
                "subjects", "related_identifiers", "languages", "references", "additional_descriptions"},
                "metadata edits cannot change files, DOI, version, license or visibility")
        updated = {**old["metadata"], **metadata(changes)}
        validate(updated)
        require(encode(updated) != encode(old["metadata"]), "empty edit")
        plan["changes"] = {k: {"old": old["metadata"].get(k), "new": updated[k]} for k in changes}
        package = {"metadata": updated, "custom_fields": old["custom_fields"], "files": old["files"],
                   "doi": {"mode": "preserve", "identifier": old["doi"], "provider": old["doi_provider"]}}
    else:
        package = inspect_package(args.package, api.token, snapshot)
        if action == "new-version":
            require(package["doi"]["mode"] != "existing", "new versions need a distinct Zenodo DOI")
            require(package["metadata"]["resource_type"]["id"] == old["metadata"]["resource_type"]["id"],
                    "record type changed")
            require(package["metadata"].get("version") is None or
                    package["metadata"]["version"] != old["metadata"].get("version"), "supply a new version")
            package["custom_fields"] = old["custom_fields"]
    if getattr(args, "draft_id", None):
        plan["reserved_draft"] = identifier(args.draft_id)
        require(package["doi"]["mode"] == "reserve", "expected a reserved DOI package")
    plan["package"] = package
    screen(encode(plan), api.token)
    return plan


def describe(plan):
    return {"plan": plan, "plan_sha256": digest(plan),
            "total_bytes": sum(f["size"] for f in plan["package"]["files"]),
            "network_required": plan["action"] != "new"}


def payload(plan):
    package = plan["package"]
    data = {"metadata": package["metadata"], "access": PUBLIC, "files": {"enabled": True}}
    if package.get("custom_fields"):
        data["custom_fields"] = package["custom_fields"]
    if package["doi"]["mode"] == "existing" or package["doi"].get("provider") == "external":
        data["pids"] = {"doi": {"provider": "external", "identifier": package["doi"]["identifier"]}}
    return data


def matches(expected, actual):
    """Zenodo expands vocabulary IDs and supplies display names. Compare all submitted fields."""
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(k in actual and matches(v, actual[k]) for k, v in expected.items())
    if isinstance(expected, list):
        return isinstance(actual, list) and len(expected) == len(actual) and all(
            matches(x, y) for x, y in zip(expected, actual))
    return type(expected) is type(actual) and expected == actual


def require_draft(plan, doc):
    # On a metadata edit Zenodo reports the existing public version's
    # publication status on both resources. Only the draft has is_draft=true.
    if plan["action"] == "edit-metadata":
        require(doc.get("is_draft") is True and identifier(doc["id"]) == plan["base_id"]
                and doc.get("status") in ("draft", "published"), "expected the editable metadata draft")
    else:
        require(doc.get("is_published") is False and doc.get("is_draft") is not False
                and doc.get("status") not in ("published", "deleted"), "expected private draft")


def draft_details(api, data, *, require_files=True):
    plan, rid = data["plan"], data["id"]
    package = plan["package"]
    require(api.identity["credential_id"] == plan["credential_id"] and api.environment == plan["environment"],
            "identity changed")
    doc = api.record(rid, "/draft")
    require_public(doc)
    parent, index = record_version(doc)
    require(parent == data["parent_id"] and index == data["version_index"], "wrong parent or version")
    require_draft(plan, doc)
    require(matches(package["metadata"], doc["metadata"])
            and package.get("custom_fields", {}) == doc.get("custom_fields", {}), "remote metadata changed")
    check_doi(plan, doc)
    if data.get("doi"):
        require(pid(doc) == data["doi"], "draft DOI changed")
    entries = inventory(api.call("GET", f"{RECORDS}/{rid}/draft/files"))
    approved = {row["key"]: row for row in package["files"]}
    require(entries.keys() <= approved.keys(), "unexpected remote file")
    if require_files:
        require(entries.keys() == approved.keys(), "missing remote files")
        for key in entries:
            match_file(entries[key], approved[key])
    return doc, entries


def review(api, data):
    doc, entries = draft_details(api, data)
    snapshot = {"environment": api.environment, "plan_sha256": digest(data["plan"]), "id": data["id"],
                "parent_id": data["parent_id"], "version_index": data["version_index"],
                "revision_id": doc["revision_id"], "metadata": doc["metadata"], "access": doc["access"],
                "pids": doc.get("pids", {}), "custom_fields": doc.get("custom_fields", {}),
                "files": [file_info(entries[key]) for key in sorted(entries)]}
    return snapshot, doc.get("_etag")


def upload_files(api, root, data, snapshot):
    _, entries = draft_details(api, data, require_files=False)
    finished = set(data.get("completed_files", []))
    items = data["plan"]["package"]["files"]
    for item in items:
        if item["key"] in finished:
            require(item["key"] in entries, "completed file disappeared")
            match_file(entries[item["key"]], item)
    if data["phase"] in ("initializing_file", "sending", "committing_file"):
        require(data.get("active_key") in entries, "previous file operation uncertain; inspect the draft")
    base = f"{RECORDS}/{data['id']}/draft/files"
    for item in items:
        key = item["key"]
        if key in finished:
            continue
        path = base + "/" + quote(key, safe="")
        row = entries.get(key)
        if row is None:
            write_receipt(root, data, phase="initializing_file", active_key=key)
            try:
                created = inventory(api.call("POST", base, [{"key": key}], status=(201,)))
            except APIError as error:
                if error.status in REJECTIONS:
                    write_receipt(root, data, phase="uploading", active_key=None)
                raise
            require(set(created) == {key}, "unexpected upload initialization")
            row = created[key]
        if row.get("status") == "pending":
            require(data["phase"] != "committing_file" or data.get("active_key") != key,
                    "file commit uncertain; inspect the draft")
            if row.get("checksum") and row.get("size"):
                match_file({**row, "status": "completed"}, item)
            else:
                require(not (data.get("active_key") == key and data["phase"] in ("sending", "committing_file")),
                        "previous transfer uncertain; inspect the draft before proceeding")
                write_receipt(root, data, phase="sending", active_key=key)
                try:
                    with (snapshot / key).open("rb") as stream:
                        result = api.call("PUT", path + "/content", stream)
                except APIError as error:
                    if error.status in REJECTIONS:
                        write_receipt(root, data, phase="uploading", active_key=None)
                    raise
                require(result.get("key") == key, "wrong file in upload response")
                if result.get("checksum"):
                    match_file({**result, "status": "completed"}, item)
            write_receipt(root, data, phase="committing_file", active_key=key)
            try:
                row = api.call("POST", path + "/commit")
            except APIError as error:
                if error.status in REJECTIONS:
                    write_receipt(root, data, phase="sending", active_key=key)
                raise
        match_file(row, item)
        finished.add(key)
        write_receipt(root, data, phase="uploading", completed_files=sorted(finished), active_key=None)


def start_draft(api, root, data):
    plan = data["plan"]
    action = plan["action"]
    if plan.get("reserved_draft"):
        old = load_receipt(root, plan["reserved_draft"])
        require(old["phase"] == "doi_reserved" and old["plan"]["action"] == action
                and old["plan"].get("base_id") == plan.get("base_id"), "reserved draft does not match plan")
        doc, files = draft_details(api, old, require_files=False)
        require(not files and pid(doc) == old.get("doi") and pid(doc), "reserved draft changed")
        write_receipt(root, data, phase="metadata", id=old["id"], parent_id=old["parent_id"],
                      version_index=old["version_index"], doi=old["doi"], prior_revision=doc["revision_id"])
        return
    if action != "new":
        rid = plan["base_id"]
        old = base_record(api, rid, latest=action == "new-version")
        require(digest(old) == plan["base_sha256"], "base record changed; review a new plan")
        try:
            api.record(rid, "/draft")
        except APIError as error:
            if error.status != 404:
                raise
        else:
            raise Refused("an editable draft already exists; inspect it first")
    write_receipt(root, data, phase="creating")
    try:
        if action == "new":
            doc = api.call("POST", RECORDS, payload(plan), status=(201,))
        else:
            suffix = "/versions" if action == "new-version" else "/draft"
            doc = api.call("POST", RECORDS + "/" + plan["base_id"] + suffix, status=(201,))
    except APIError as error:
        if error.status in REJECTIONS:
            write_receipt(root, data, phase="approved_for_upload")
        raise
    rid = identifier(doc["id"])
    parent, index = record_version(doc)
    require_public(doc)
    if action != "new":
        require(parent == plan["parent_id"] and index == plan["base_version"] + int(action == "new-version"),
                "unexpected record family or version")
        require((rid == plan["base_id"]) == (action == "edit-metadata"), "unexpected draft identity")
    require_draft(plan, doc)
    check_doi(plan, doc)
    write_receipt(root, data, phase="created" if action == "new" else "metadata",
                  id=rid, parent_id=parent, version_index=index, doi=pid(doc), prior_revision=doc["revision_id"])


def update_draft(api, root, data):
    plan = data["plan"]
    rid = data["id"]
    doc = api.record(rid, "/draft")
    require_public(doc)
    require(record_version(doc) == (data["parent_id"], data["version_index"]), "unexpected draft identity")
    require_draft(plan, doc)
    check_doi(plan, doc)
    if data.get("doi"):
        require(pid(doc) == data["doi"], "draft DOI changed")
    if data["phase"] == "updating_metadata":
        require(matches(plan["package"]["metadata"], doc["metadata"])
                and plan["package"].get("custom_fields", {}) == doc.get("custom_fields", {}),
                "metadata update uncertain; inspect the draft")
        write_receipt(root, data, phase="created")
        return
    require(doc["revision_id"] == data["prior_revision"], "draft changed after creation")
    files = inventory(api.call("GET", f"{RECORDS}/{rid}/draft/files"))
    if plan["action"] == "edit-metadata":
        require(sorted((file_info(v) for v in files.values()), key=lambda v: v["key"]) == plan["package"]["files"],
                "file inventory differs on metadata-only edit")
    else:
        require(not files, "unexpected pre-existing uploads; inspect draft")
    write_receipt(root, data, phase="updating_metadata")
    try:
        updated = api.call("PUT", f"{RECORDS}/{rid}/draft", payload(plan), etag=doc.get("_etag"))
    except APIError as error:
        if error.status in REJECTIONS:
            write_receipt(root, data, phase="metadata")
        raise
    require(identifier(updated["id"]) == rid, "unexpected draft ID after edit")
    write_receipt(root, data, phase="created")


def reserve(api, root, data):
    doc, files = draft_details(api, data, require_files=False)
    require(not files, "reserve before staging files")
    if not pid(doc):
        require(data["phase"] != "reserving", "reservation uncertain; inspect the private draft")
        write_receipt(root, data, phase="reserving")
        try:
            api.call("POST", f"{RECORDS}/{data['id']}/draft/pids/doi", status=(201,))
        except APIError as error:
            if error.status in REJECTIONS:
                write_receipt(root, data, phase="created")
            raise
        doc, files = draft_details(api, data, require_files=False)
    require(pid(doc) and not files, "could not confirm DOI reservation")
    write_receipt(root, data, phase="doi_reserved", doi=pid(doc))


def stage(api, args):
    root = private_root(api)
    with locked(root), tempfile.TemporaryDirectory(dir=root) as tmp:
        snapshot = Path(tmp)
        plan = make_plan(api, args, snapshot)
        require(args.plan_sha256 == digest(plan), "reviewed plan differs from this operation")
        require(args.command == "edit-metadata" or plan["package"]["rights_confirmed"],
                "confirm distribution rights before uploading")
        path = root / (args.plan_sha256 + ".json")
        if path.exists():
            data = decode(read(path, 64*MIB))
            require(data["plan"] == plan, "receipt differs from approved plan")
            if data.get("id"):
                require(load_receipt(root, data["id"])["plan"] == plan, "a newer plan owns this draft")
            if data["phase"] in ("published", "verified", "doi_reserved", "publish_pending"):
                return public_receipt(data)
        else:
            data = {"plan": plan, "phase": "approved_for_upload"}
            write_receipt(root, data)
        if data["phase"] == "approved_for_upload":
            start_draft(api, root, data)
        require(data.get("id"), "draft creation uncertain; inspect Zenodo before any new upload")
        if data["phase"] in ("metadata", "updating_metadata"):
            update_draft(api, root, data)
        if plan["package"]["doi"]["mode"] == "reserve" and not plan.get("reserved_draft"):
            reserve(api, root, data)
            return public_receipt(data)
        if plan["action"] != "edit-metadata":
            upload_files(api, root, data, snapshot)
        return verify(api, root, data)


def verify(api, root, data):
    require(data["phase"] not in ("published", "publish_pending", "doi_reserved"),
            "use status to reconcile this record")
    snapshot, _ = review(api, data)
    write_receipt(root, data, phase="verified", review_sha256=digest(snapshot))
    return {**public_receipt(data), "review": snapshot, "publication_requires_separate_approval": True}


def confirm_publication(api, root, data):
    try:
        record = api.record(data["id"])
    except APIError as error:
        if error.status == 404:
            return public_receipt(data)
        raise
    if record.get("is_published") is not True:
        return public_receipt(data)
    require_public(record)
    require(record_version(record) == (data["parent_id"], data["version_index"]), "published identity differs")
    package = data["plan"]["package"]
    if (not matches(package["metadata"], record["metadata"])
            or package.get("custom_fields", {}) != record.get("custom_fields", {})):
        return public_receipt(data)
    rows = published_files(api, record)
    require(set(rows) == {item["key"] for item in package["files"]}, "published file set differs")
    for item in package["files"]:
        match_file(rows[item["key"]], item)
    version_doi = check_doi(data["plan"], record)
    require(version_doi and (not data.get("doi") or data["doi"] == version_doi), "published DOI unconfirmed")
    write_receipt(root, data, phase="published", doi=version_doi, concept_doi=pid(record["parent"]),
                  record_url="https://" + api.host + "/records/" + data["id"])
    return public_receipt(data)


def publication(api, root, data, approved):
    require(approved and data.get("review_sha256") == approved, "review hash required")
    if data["phase"] == "published":
        return public_receipt(data)
    if data["phase"] == "publish_pending":
        return confirm_publication(api, root, data)
    require(data["phase"] == "verified", "run verify before publication")
    snapshot, etag = review(api, data)
    require(digest(snapshot) == approved, "draft changed since review; do not publish")
    write_receipt(root, data, phase="publish_pending")
    try:
        api.call("POST", f"{RECORDS}/{data['id']}/draft/actions/publish", status=(202,), etag=etag)
    except APIError as error:
        if error.status in REJECTIONS:
            write_receipt(root, data, phase="needs_review", review_sha256=None)
        raise
    return confirm_publication(api, root, data)


def operation(api, command, record_id, approved=None):
    root = private_root(api)
    with locked(root):
        if command == "receipt" and re.fullmatch(r"[a-f0-9]{64}", record_id):
            data = decode(read(root / (record_id + ".json"), 64*MIB))
            require(digest(data["plan"]) == record_id, "receipt identity mismatch")
        else:
            data = load_receipt(root, identifier(record_id))
        if command == "receipt":
            return public_receipt(data)
        if command == "verify":
            return verify(api, root, data)
        if command == "publish":
            return publication(api, root, data, approved)
        if data["phase"] == "publish_pending":
            return confirm_publication(api, root, data)
        if data["phase"] == "published":
            return {**public_receipt(data), "remote_published": api.record(data["id"])["is_published"]}
        doc = api.record(data["id"], "/draft")
        return {**public_receipt(data), "revision_id": doc["revision_id"], "remote_doi": pid(doc),
                "remote_files": [row["key"] for row in inventory(
                    api.call("GET", f"{RECORDS}/{data['id']}/draft/files")).values()]}
