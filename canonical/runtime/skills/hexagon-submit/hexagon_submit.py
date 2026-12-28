#!/usr/bin/env python3
"""Hexagon v1 deposit client. All file and metadata decisions precede any upload."""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import http.client
import io
import json
import mimetypes
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import stat
import tempfile
import time
import unicodedata
import zipfile

HOST = "hexagonmath.org"
BASE = "/api/v1/submissions"
CONTRACT = "1.13.0-beta"
MIB = 1024**2
MAX_FILE = 100 * MIB
MAX_TEXT = 4 * MIB
REQUIRED = set("""title abstract subject mscCodes authorshipMode authors submittingContributorIndex
sponsorName humanUnderstanding correctnessConfirmed communityInterestConfirmed citationsConfirmed
license rightsConfirmed""".split())
ALLOWED = REQUIRED | set("""comments crossListSubjects tags aiSystems formalizations depositorAttribution
submittingOrganizationId provenance mathlibCommitUrl palomarUrl prove2Url arxivId""".split())
SUBJECTS = set("""math.AC math.AG math.AP math.AT math.CA math.CO math.CT math.CV math.DG math.DS math.FA
math.GM math.GN math.GR math.GT math.HO math.IT math.KT math.LO math.MG math.MP math.NA math.NT math.OA
math.OC math.PR math.QA math.RA math.RT math.SG math.SP math.ST cs.AI cs.CC cs.CG cs.DM cs.DS cs.FL cs.GT
cs.IT cs.LO cs.MS cs.NA cs.SC math-ph quant-ph stat.TH""".split())
LICENSES = ("HEX 1.0", "HEX NOAI 1.0", "CC BY 4.0", "CC BY-SA 4.0", "CC BY-NC-ND 4.0", "CC0 1.0")


class Refused(ValueError):
    """Messages contain no response bodies, local credentials or manuscript text."""


def require(condition, message):
    if not condition:
        raise Refused(message)


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def decode(raw):
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), "duplicate JSON key")
        return obj
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    require(isinstance(value, dict), "expected a JSON object")
    return value


def reject_credential_keys(value):
    if isinstance(value, dict):
        for key, child in value.items():
            name = re.sub("[^a-z]", "", key.lower())
            require(not name.endswith(("secret", "token", "authorization", "password", "privatekey", "apikey")),
                    "credential-like field in deposit")
            reject_credential_keys(child)
    elif isinstance(value, list):
        for child in value:
            reject_credential_keys(child)


def validate(meta):
    require(isinstance(meta, dict), "metadata must be an object")
    require(REQUIRED <= meta.keys(), "missing metadata fields " + ", ".join(sorted(REQUIRED - meta.keys())))
    require(meta.keys() <= ALLOWED, "unknown metadata field")
    for key, limit in {"title": 240, "abstract": 8000, "sponsorName": 180, "comments": 2000, "provenance": 12000,
                       "submittingOrganizationId": 100, "arxivId": 200, "mathlibCommitUrl": 1000,
                       "palomarUrl": 1000, "prove2Url": 1000}.items():
        if key in meta and (meta[key] is not None or key in REQUIRED or key in ("comments", "provenance")):
            require(isinstance(meta[key], str) and len(meta[key]) <= limit
                    and (key not in REQUIRED or meta[key].strip()), "invalid " + key)
    require(meta["license"] in LICENSES, "invalid license")
    require(meta["authorshipMode"] in ("human", "mixed", "no-human-author-claimed"), "invalid authorshipMode")
    require(meta["humanUnderstanding"] in ("all", "some", "none"), "invalid humanUnderstanding")
    if meta["humanUnderstanding"] == "some":
        require(meta.get("provenance", "").strip(), "partial understanding requires provenance")
    if "depositorAttribution" in meta:
        require(meta["depositorAttribution"] in ("organization", "representative"), "invalid depositorAttribution")
    for key in ("correctnessConfirmed", "communityInterestConfirmed", "citationsConfirmed"):
        require(meta[key] is True, "author confirmation required for " + key)
    require(type(meta["rightsConfirmed"]) is bool, "rightsConfirmed must be a boolean")
    for key, size in (("authors", 20), ("aiSystems", 10), ("formalizations", 10), ("mscCodes", 5),
                      ("tags", 12), ("crossListSubjects", 8)):
        value = meta.get(key, [])
        require(isinstance(value, list) and len(value) <= size and (key not in REQUIRED or value), "invalid " + key)
        if key in ("authors", "aiSystems", "formalizations"):
            require(all(isinstance(x, dict) and x for x in value), "invalid object in " + key)
        else:
            require(all(isinstance(x, str) and x.strip() for x in value), "invalid string in " + key)
    i = meta["submittingContributorIndex"]
    require(type(i) is int and 0 <= i < len(meta["authors"]), "invalid submittingContributorIndex")
    for link in meta.get("formalizations", []):
        require(link.get("platform") in ("Mathlib", "Palomar", "Prove2.me", "Tau Ceti")
                and isinstance(link.get("url"), str) and link["url"].startswith("https://")
                and len(link["url"]) <= 1000, "invalid formalization")
    subjects = [meta["subject"], *meta.get("crossListSubjects", [])]
    require(all(isinstance(x, str) and x in SUBJECTS for x in subjects)
            and len(subjects) == len(set(subjects)), "invalid or repeated subject")
    codes = meta["mscCodes"]
    require(all(re.fullmatch(r"[0-9]{2}(?:[A-Z]|-)[0-9]{2}", x) for x in codes)
            and len(codes) == len(set(codes)), "invalid or repeated MSC code")
    require(all(len(t) <= 80 for t in meta.get("tags", [])), "tag too long")


def relative(name):
    require(isinstance(name, str) and 1 <= len(name) <= 500, "expected a relative file name")
    path = PurePosixPath(name)
    require(path.parts and name == path.as_posix() and not path.is_absolute()
            and len(path.name) <= 180 and not re.search(r"[\\:\x00-\x1f\x7f]", name), "unsafe path")
    for part in path.parts:
        require(not part.startswith(".") and part.lower() not in ("client.json", "oauth.json", "hexagon.json",
                "credentials.json", "id_rsa", "id_ed25519", "secrets", "token")
                and not part.lower().endswith((".env", ".key", ".p12", ".pem", ".pfx")), "private or unsafe path")
    return path


def read_file(path, limit):
    initial = path.lstat()
    require(path.resolve() == path and stat.S_ISREG(initial.st_mode) and initial.st_nlink == 1
            and 0 < initial.st_size <= limit, "unsafe, missing, empty or oversized file")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        require(os.path.samestat(initial, os.fstat(stream.fileno())), "file changed before open")
        data = stream.read(initial.st_size + 1)
        require(len(data) == initial.st_size and initial.st_mtime_ns == os.fstat(stream.fileno()).st_mtime_ns,
                "file changed during read")
    return data


def file_limit(path):
    binary = {".png", ".jpg", ".jpeg", ".pdf", ".gif", ".webp", ".tif", ".tiff", ".eps", ".zip"}
    return MAX_FILE if path.suffix.lower() in binary else MAX_TEXT


def screen(data, token):
    require(not (token and token.encode() in data) and not re.search(
        rb"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----|(?i:(?:client_secret|refresh_token|access_token|"
        rb"api[_-]?key|authorization|password|bearer_token|hexagon_submission_token)"
        rb"['\"]?\s*[:=]\s*['\"]?[^\s\"']+)", data), "possible credential in deposit")


def check_zip(raw, entry, token):
    members = []
    seen = set()
    total = 0
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        for info in archive.infolist():
            name = info.filename
            path = relative(name.removesuffix("/") if info.is_dir() else name)
            key = unicodedata.normalize("NFC", path.as_posix()).casefold()
            kind = stat.S_IFMT(info.external_attr >> 16)
            require(name == info.orig_filename and key not in seen and not info.flag_bits & 1
                    and info.compress_type in (zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED)
                    and kind in (0, stat.S_IFDIR if info.is_dir() else stat.S_IFREG), "unsafe ZIP entry")
            seen.add(key)
            if info.is_dir():
                continue
            total += info.file_size
            require(total <= MAX_FILE and path.suffix.lower() not in (".zip", ".tar", ".gz", ".xz", ".rar", ".7z"),
                    "nested or oversized ZIP")
            require(0 < info.file_size <= file_limit(path), "ZIP member exceeds file limit or is empty")
            screen(name.encode(), token)
            payload = archive.read(info)
            require(not zipfile.is_zipfile(io.BytesIO(payload)), "nested ZIP")
            screen(payload, token)
            members.append({"path": name, "bytes": len(payload), "sha256": digest(payload)})
    require(entry in [m["path"] for m in members], "main TeX file is missing from ZIP")
    return members


class Package:
    """Snapshot only explicitly named inputs. Upload the bytes whose hashes were reviewed."""

    def __init__(self, base, token):
        base = Path(os.path.abspath(Path(base).expanduser()))
        spec = decode(read_file(base / "hexagon.json", MAX_TEXT))
        require(spec.keys() <= {"metadata", "source", "assets", "main", "attempt"}, "unknown package field")
        meta = spec.get("metadata")
        reject_credential_keys(meta)
        validate(meta)
        screen(encode(spec), token)
        attempt = identifier(spec.get("attempt", "initial"))
        self.files = []
        self.members = []
        source = relative(spec.get("source"))
        assets = spec.get("assets", [])
        require(isinstance(assets, list), "assets must list explicit paths")
        zipped = source.suffix.lower() == ".zip"
        require(zipped or source.suffix.lower() == ".tex", "source must be .tex or .zip")
        require(not zipped or not assets, "put supporting files inside the source ZIP")
        self.main = relative(spec.get("main") if zipped else str(source)).as_posix()
        require(self.main.lower().endswith(".tex") and not self.main.lower().startswith("anc/")
                and (zipped or spec.get("main", self.main) == self.main), "invalid TeX entry point")
        seen = set()
        for i, path in enumerate([source, *(relative(x) for x in assets)]):
            key = unicodedata.normalize("NFC", str(path)).casefold()
            require(key not in seen, "duplicate upload")
            seen.add(key)
            kind = "source-archive" if zipped else "source" if i == 0 else "source-asset"
            ext = path.suffix.lower()
            require(kind == "source-archive" or ext not in (".zip", ".tar", ".gz", ".xz", ".rar", ".7z"),
                    "archives must use source-archive")
            content_type = {".tex": "application/x-tex", ".zip": "application/zip"}.get(ext)
            content_type = content_type or mimetypes.guess_type(str(path))[0] or "application/octet-stream"
            limit = file_limit(path)
            data = read_file(base / path, limit)
            screen(data, token)
            if zipped:
                self.members = check_zip(data, self.main, token)
            else:
                require(not zipfile.is_zipfile(io.BytesIO(data)), "unexpected archive in individual file")
            request = dict(kind=kind, filename=path.name, relativePath=str(path), contentType=content_type,
                           sizeBytes=len(data))
            self.files.append((request, data))
        self.meta = meta
        self.plan = {"attempt": attempt, "origin": "https://" + HOST, "api_version": CONTRACT, "metadata": meta, "main": self.main,
                     "uploads": [dict(req, sha256=digest(data)) for req, data in self.files],
                     "members": self.members, "credential_id": digest(token.encode())[:24] if token else None}
        self.sha = digest(encode(self.plan))


def identifier(value):
    require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value),
            "unrecognized API identifier")
    return value


def extract_id(obj, kind):
    nested = obj.get(kind)
    values = [obj.get(kind + "Id"), obj.get("id"), nested.get("id") if isinstance(nested, dict) else None]
    ids = {identifier(value) for value in values if value is not None}
    require(len(ids) == 1, "unexpected " + kind + " response; inspect the draft before retrying")
    return ids.pop()


def summary(obj):
    # Never echo HTTP errors, signed URLs, metadata or full private records.
    result = {}
    for key in ("status", "state", "identifier", "version", "draftId", "uploadId", "sourceDigest",
                "sourceTreeDigest", "engine", "code", "reopensAt", "commitAllowed", "canCommit"):
        item = obj.get(key)
        if type(item) in (int, bool) or isinstance(item, str) and re.fullmatch(r"[-a-zA-Z0-9_.:+ ]{1,160}", item):
            result[key] = item
    for key in ("draft", "submission", "preview", "latestPreview", "commitGate"):
        if isinstance(obj.get(key), dict):
            result[key] = summary(obj[key])
    return result


class ApiError(Refused):
    def __init__(self, status, retry_after=None):
        self.status = status
        message = f"Hexagon HTTP {status}"
        if status == 429:
            message += ", keep the draft and wait for quota"
            if retry_after and re.fullmatch(r"[0-9]{1,10}", retry_after):
                message += f" (Retry-After {retry_after} seconds)"
        super().__init__(message)


class Client:
    def __init__(self, token):
        require(isinstance(token, str) and re.fullmatch(r"[!-~]+", token), "missing or invalid submission credential")
        self.token = token
        self.etag = None

    def request(self, method, path, body=None, *, key=None, expected=(200,)):
        require(path == BASE or path.startswith(BASE + "/"), "outside the submission API")
        headers = {"Authorization": "Bearer " + self.token, "Accept": "application/json",
                   "User-Agent": "ai-agents-skills/hexagon-submit (API client)"}
        if method == "POST" and path.endswith("/commit") and self.etag is not None:
            headers["If-Match"] = self.etag
        if key:
            headers["Idempotency-Key"] = key
        if isinstance(body, dict):
            body = encode(body)
            headers["Content-Type"] = "application/json"
        elif body is not None:
            headers["Content-Type"] = "application/octet-stream"
        connection = http.client.HTTPSConnection(HOST, timeout=90)
        try:
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            if response.status not in expected:
                raise ApiError(response.status, response.getheader("Retry-After"))
            tag = response.getheader("ETag")
            self.etag = tag if isinstance(tag, str) and re.fullmatch(r'"[a-zA-Z0-9._:-]+"', tag) else None
            raw = response.read(4 * MIB + 1)
            require(len(raw) <= 4 * MIB, "oversized response")
            result = decode(raw) if raw else {}
            require(self.token.encode() not in raw and self.token.encode() not in encode(result), "credential echoed by API")
            return result
        finally:
            connection.close()


def private_root():
    root = Path.home() / ".local" / "share" / "ai-agents-skills" / "hexagon-submit"
    require(root.resolve() == root, "unsafe receipt directory")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(root.is_dir() and root.resolve() == root, "unsafe receipt directory")
    if os.name == "posix":
        info = root.stat()
        require(info.st_uid == os.getuid() and not info.st_mode & 0o077, "receipt directory must be private")
    return root


@contextlib.contextmanager
def locked(path):
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    require(path.resolve() == path, "unsafe lock")
    with os.fdopen(os.open(path, flags, 0o600), "r+b") as handle:
        info = os.fstat(handle.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "unsafe lock")
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def save(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        try:
            handle.write(encode(data) + b"\n")
            handle.flush()
            os.fsync(handle.fileno())
            handle.close()
            os.replace(temp, path)
            if os.name == "posix":
                fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
        finally:
            temp.unlink(missing_ok=True)


class Submission:
    def __init__(self, package, client, path):
        self.pkg, self.api, self.path = package, client, path
        if path.exists():
            self.state = decode(read_file(path, 4 * MIB))
            require(self.state.get("plan_sha256") == package.sha, "receipt does not match package")
        else:
            self.state = {"plan_sha256": package.sha, "created": time.time(), "phase": "new", "files": {}}

    def write(self, **fields):
        self.state.update(fields)
        save(self.path, self.state)

    @property
    def draft(self):
        return BASE + "/" + identifier(self.state.get("draftId"))

    def stage(self):
        if self.state["phase"] in ("staged", "committed", "commit_pending"):
            return
        require(time.time() - self.state["created"] < 86400, "draft may have expired; check status before proceeding")
        if not self.state.get("draftId"):
            self.write(phase="creating")
            result = self.api.request("POST", BASE, self.pkg.meta, key=self.pkg.sha, expected=(200, 201))
            self.write(draftId=extract_id(result, "draft"), phase="uploading")
        for request, data in self.pkg.files:
            self.upload(request, data)
        self.write(phase="staged")

    def upload(self, request, data):
        filename = request["relativePath"]
        files = self.state["files"]
        base = self.draft + "/uploads"
        if filename not in files:
            # Hexagon documents POST /uploads as create-or-resume for an
            # identical file. A lost response can thus use this exact body again.
            reply = self.api.request("POST", base, request, expected=(200, 201))
            upload_id = extract_id(reply, "upload")
            upload = reply.get("upload") if isinstance(reply.get("upload"), dict) else reply
            size = upload.get("partSizeBytes") or upload.get("partSize") or reply.get("partSizeBytes") or 8 * MIB
            require(type(size) is int and 0 < size <= MAX_FILE and (len(data) + size - 1) // size <= 10000,
                    "invalid multipart size")
            files[filename] = {"id": upload_id, "part_size": size, "next_part": 1}
            self.write()
        entry = files[filename]
        route = base + "/" + identifier(entry["id"])
        size = entry["part_size"]
        if not entry.get("complete"):
            for number, start in enumerate(range(0, len(data), size), 1):
                if number < entry["next_part"]:
                    continue
                self.api.request("PUT", f"{route}/parts/{number}", data[start:start + size])
                entry["next_part"] = number + 1
                self.write()
            result = self.api.request("POST", route + "/complete")
            remote = result.get("upload", result)
            if isinstance(remote, dict) and remote.get("sha256") is not None:
                require(remote["sha256"] == digest(data), "server upload digest mismatch")
                entry["sha256"] = remote["sha256"]
            entry["complete"] = True
            self.write()
        if request["kind"] == "source-archive" and not entry.get("selected"):
            self.api.request("POST", route + "/expand", expected=(200, 201))
            self.api.request("POST", route + "/entry-point", {"relativePath": self.pkg.main})
            entry["selected"] = True
            self.write()

    def verify_remote(self):
        # The API describes the private draft but does not publish a full
        # response schema. Refuse ambiguous shapes instead of guessing at approval.
        data = self.api.request("GET", self.draft)
        draft = data.get("draft", data)
        require(isinstance(draft, dict), "unknown draft response")
        for key in ("draftId", "id"):
            require(draft.get(key, self.state["draftId"]) == self.state["draftId"], "draft id changed")
        meta = draft.get("metadataJson", draft.get("metadata"))
        if isinstance(meta, str):
            meta = decode(meta.encode())
        require(isinstance(meta, dict), "cannot verify remote metadata")
        expected = dict(self.pkg.meta)
        remote = dict(meta)
        arxiv = draft.get("arxivId", remote.pop("arxivId", None))
        require(arxiv == expected.pop("arxivId", None) and encode(expected) == encode(remote),
                "remote metadata differs from approved plan")
        uploads = data.get("uploads", draft.get("uploads"))
        require(isinstance(uploads, list) and len(uploads) == len(self.pkg.files), "unexpected remote files")
        approved = {r["relativePath"]: r for r in self.pkg.plan["uploads"]}
        for row in uploads:
            require(isinstance(row, dict), "unknown file response")
            name = row.get("relativePath")
            require(isinstance(name, str) and name in approved, "changed or duplicate remote path")
            wanted = approved.pop(name)
            item = self.state["files"][name]
            require(item.get("complete") and extract_id(row, "upload") == item["id"]
                    and row.get("sizeBytes") == wanted["sizeBytes"] and row.get("kind") == wanted["kind"],
                    "staged upload identity or size changed")
            require(row.get("sha256", item.get("sha256")) == wanted["sha256"],
                    "remote file digest changed or unavailable")
            if wanted["kind"] == "source-asset" and "sourceRole" in row:
                require(row["sourceRole"] == "compilation-input", "source role changed")
            if wanted["kind"] == "source-archive":
                entry = row.get("entryPoint", draft.get("entryPoint", data.get("entryPoint")))
                require(entry == self.pkg.main, "cannot verify selected ZIP entry point")

    def commit(self):
        require(self.pkg.meta["rightsConfirmed"] is True, "final submission requires confirmed rights")
        if self.state["phase"] == "committed":
            return
        require(self.state["phase"] == "staged", "not staged or earlier commit uncertain; inspect status")
        require(time.time() - self.state["created"] < 86400, "draft may have expired; inspect status")
        self.verify_remote()
        self.write(phase="commit_pending")
        try:
            response = self.api.request("POST", self.draft + "/commit", expected=(202,))
        except ApiError as exc:
            if exc.status in (400, 401, 403, 404, 409, 412, 422, 429):
                self.write(phase="staged")
            raise
        self.write(phase="committed", receipt=summary(response))

    def result(self):
        return {key: self.state[key] for key in ("draftId", "phase", "plan_sha256", "receipt") if key in self.state}


def parser():
    root = argparse.ArgumentParser(prog="hexagon-submit", allow_abbrev=False)
    sub = root.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor", help="offline credential presence and client version")
    plan = sub.add_parser("plan", help="validate hexagon.json and hash only listed inputs")
    plan.add_argument("package")
    sub.add_parser("receipt", help="read the local receipt for this exact package").add_argument("package")
    for command in ("stage", "submit", "commit", "preview", "status", "check", "preview-status"):
        p = sub.add_parser(command, allow_abbrev=False)
        if command in ("status", "check", "preview-status", "preview"):
            p.add_argument("draft_id")
        else:
            p.add_argument("package")
            p.add_argument("--plan-sha256", required=True)
        if command in ("stage", "submit"):
            p.add_argument("--confirm-upload", action="store_true", required=True)
        if command in ("commit", "submit"):
            p.add_argument("--confirm-submit", action="store_true", required=True)
        if command == "commit":
            p.add_argument("--draft-id", required=True)
        if command == "preview":
            p.add_argument("--confirm-preview", action="store_true", required=True)
    return root


def run(args, token):
    command = args.command
    if command == "doctor":
        return {"status": "ok", "network_required": False, "api_version": CONTRACT,
                "credential_present": bool(token), "live_auth_verified": False}
    if command in ("status", "check", "preview", "preview-status"):
        suffix = {"status": "", "check": "/preview/check", "preview": "/preview",
                  "preview-status": "/preview"}[command]
        path = BASE + "/" + identifier(args.draft_id) + suffix
        if command == "preview":
            response = Client(token).request("POST", path, expected=(200, 202))
        else:
            response = Client(token).request("GET", path)
        return {"draftId": args.draft_id, "response": summary(response)}
    pkg = Package(args.package, token)
    if command == "plan":
        return {"plan_sha256": pkg.sha, "plan": pkg.plan, "network_required": False}
    if command == "receipt":
        require(token, "use the same submission credential to identify the receipt")
        path = private_root() / (pkg.sha + ".json")
        require(path.is_file(), "no receipt for this exact plan and credential")
        return Submission(pkg, None, path).result()
    require(args.plan_sha256 == pkg.sha, "plan changed; review content, credential and metadata again")
    if command in ("commit", "submit"):
        require(pkg.meta["rightsConfirmed"] is True, "final submission requires confirmed rights")
    api = Client(token)
    directory = private_root()
    with locked(directory / (pkg.sha + ".lock")):
        submission = Submission(pkg, api, directory / (pkg.sha + ".json"))
        if command == "commit":
            require(submission.state.get("draftId") == args.draft_id, "wrong or unknown draft")
        else:
            submission.stage()
        if command in ("commit", "submit"):
            submission.commit()
        return submission.result()


def main(argv=None):
    args = parser().parse_args(argv)
    token = os.environ.pop("HEXAGON_SUBMISSION_TOKEN", "")
    try:
        result = run(args, token)
    except Refused as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError, RuntimeError,
            zipfile.BadZipFile, http.client.HTTPException) as exc:
        print(json.dumps({"ok": False, "error": type(exc).__name__, "hint": "inspect saved draft status before retrying"}))
        return 1
    print(json.dumps({"ok": True, **result}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
