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
import sys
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


TEXT_ORIGIN = {
    "human": "Văn bản chủ yếu do con người viết",
    "mixed": "Văn bản do người và AI cùng viết",
    "no-human-author-claimed": "Văn bản chủ yếu do AI tạo",
}
UNDERSTANDING = {
    "all": "Con người đã kiểm tra và hiểu toàn bộ đóng góp",
    "some": "Đã kiểm tra và hiểu một phần, cần mô tả trong provenance",
    "none": "Chưa có phần nào được con người kiểm tra và hiểu",
}
CONFIRMATIONS = {
    "correctnessConfirmed": "Tin có cơ sở rằng công trình đúng",
    "communityInterestConfirmed": "Tin có cơ sở rằng công trình đáng quan tâm với cộng đồng",
    "citationsConfirmed": "Đã cố gắng kiểm tra và trích dẫn chính xác các công trình liên quan",
    "rightsConfirmed": "Có thẩm quyền thay mặt mọi tác giả và có quyền phân phối toàn bộ gói",
}
DECISIONS = ("authorshipMode", "humanUnderstanding", "license", *CONFIRMATIONS)


def display_name(name):
    return "".join(char if char.isprintable() else "?" for char in str(name))


def contributor_label(author, index):
    name = display_name(author.get("name") or f"#{index}")
    orcid = display_name(author.get("orcid") or "")
    return f"{name} ({orcid})" if orcid else name


def choices(meta):
    """Always include all alternatives, independently of any selected values."""
    require(isinstance(meta, dict), "metadata must be an object")
    authors = meta.get("authors") or []
    require(isinstance(authors, list) and all(isinstance(a, dict) for a in authors), "invalid authors")
    options = {
        "authorshipMode": list(TEXT_ORIGIN.items()),
        "humanUnderstanding": list(UNDERSTANDING.items()),
        "license": [(value, value) for value in LICENSES],
        "submittingContributorIndex": [(i, contributor_label(a, i)) for i, a in enumerate(authors)],
    }
    options.update({key: [(True, "Có"), (False, "Không")] for key in CONFIRMATIONS})
    return {key: {"label": CONFIRMATIONS.get(key, key), "selected": meta.get(key),
                  "options": [{"value": value, "label": label} for value, label in items]}
            for key, items in options.items()}


def choice_label(option):
    value, label = option["value"], option["label"]
    code = str(value).lower() if isinstance(value, bool) else str(value)
    return label if code == label else f"{code} — {label}"


def ask(meta):
    """Interactive preparation only. A response here cannot authorize transmission."""
    for key, field in choices(meta).items():
        options = field["options"]
        if not options or key == "submittingContributorIndex" and len(options) == 1:
            continue
        print(field["label"], file=sys.stderr)
        for i, option in enumerate(options, 1):
            print(f"  {i}. {choice_label(option)}", file=sys.stderr)
        print("Chọn số, Enter để bỏ trống", file=sys.stderr, flush=True)
        line = input().strip()
        require(not line or line in {str(i + 1) for i in range(len(options))}, "invalid choice number")
        meta[key] = options[int(line) - 1]["value"] if line else None
        if key == "humanUnderstanding" and meta[key] == "some":
            print("Phần đã được kiểm tra và những điểm còn thiếu (provenance)", file=sys.stderr, flush=True)
            meta["provenance"] = input().strip()


def answers_needed(meta):
    missing = sorted(key for key in REQUIRED if meta.get(key) in (None, "", []))
    if meta.get("humanUnderstanding") == "some" and not meta.get("provenance"):
        missing.append("provenance")
    blocked = [key for key in CONFIRMATIONS if meta.get(key) is False]
    return {"missing": missing, "blocks_upload": [k for k in blocked if k != "rightsConfirmed"],
            "blocks_final": blocked}


def show_choices(meta):
    for field in choices(meta).values():
        labels = [choice_label(option) for option in field["options"]]
        print(field["label"] + " — " + " / ".join(labels) + "  [" +
              json.dumps(field["selected"], ensure_ascii=False) + "]", file=sys.stderr)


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
    require(meta["authorshipMode"] in TEXT_ORIGIN, "invalid authorshipMode")
    require(meta["humanUnderstanding"] in UNDERSTANDING, "invalid humanUnderstanding")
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


def arxiv_work(value):
    require(isinstance(value, str), "expected an arXiv identifier")
    value = re.sub(r"^(?:arxiv:\s*|https?://arxiv\.org/(?:abs|pdf)/)", "", value.strip(), flags=re.I)
    return re.sub(r"v[0-9]+$", "", value.removesuffix(".pdf"))


class Package:
    """Snapshot only explicitly named inputs. Upload the bytes whose hashes were reviewed."""

    def __init__(self, base, token, *, revise_of=None):
        base = Path(os.path.abspath(Path(base).expanduser()))
        spec = decode(read_file(base / "hexagon.json", MAX_TEXT))
        require(spec.keys() <= {"metadata", "source", "assets", "main", "attempt", "reviseOf", "expectedArxivId"}, "unknown package field")
        if "reviseOf" in spec:
            require(revise_of is None or revise_of == spec["reviseOf"], "different revision parent in package")
            revise_of = identifier(spec["reviseOf"])
        self.revise_of = identifier(revise_of) if revise_of is not None else None
        self.expected_arxiv = spec.get("expectedArxivId")
        if "expectedArxivId" in spec:
            require(self.revise_of and arxiv_work(self.expected_arxiv), "expectedArxivId requires a revision")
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
        if self.revise_of:
            self.plan["reviseOf"] = self.revise_of
            if self.expected_arxiv:
                self.plan["expectedArxivId"] = self.expected_arxiv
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
        if (method == "PATCH" or method == "POST" and path.endswith("/commit")) and self.etag is not None:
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
        if self.pkg.revise_of:
            self.open_revision()
        elif not self.state.get("draftId"):
            self.write(phase="creating")
            result = self.api.request("POST", BASE, self.pkg.meta, key=self.pkg.sha, expected=(200, 201))
            self.write(draftId=extract_id(result, "draft"), phase="uploading")
        for request, data in self.pkg.files:
            self.upload(request, data)
        self.write(phase="staged")

    @staticmethod
    def _revision_identity(data, expected_id):
        draft = data.get("draft", data)
        require(isinstance(draft, dict), "unknown draft response")
        for obj in (data, draft):
            for key in ("draftId", "id"):
                require(obj.get(key, expected_id) == expected_id, "draft id changed")
        return draft

    @staticmethod
    def _work(data):
        # Public Hexagon identifiers can end in a version suffix.
        value = data.get("workIdentifier") or data.get("identifier")
        return re.sub(r"v[0-9]+$", "", identifier(value)) if value else None

    @staticmethod
    def _metadata(draft):
        meta = draft.get("metadataJson", draft.get("metadata"))
        if isinstance(meta, str):
            meta = decode(meta.encode())
        require(isinstance(meta, dict), "cannot verify remote metadata")
        return dict(meta)

    def _check_revision(self, data):
        child = self.state["draftId"]
        draft = self._revision_identity(data, child)
        require(self.state.get("reviseOf") == self.pkg.revise_of, "revision parent mismatch")
        for obj in (data, draft):
            for key in ("reviseOf", "parentDraftId", "sourceDraftId", "revisionOfDraftId"):
                if obj.get(key) is not None:
                    require(obj[key] == self.pkg.revise_of, "revision parent changed")
            work = self._work(obj)
            if work and self.state.get("parentWork"):
                require(work == self.state["parentWork"], "revision belongs to another work")
            if obj.get("arxivId") is not None:
                require(obj["arxivId"] == self.state["parentArxivId"], "record arXiv identifier changed")
        state = draft.get("status", draft.get("state"))
        require(state in ("uploading", "draft", "editable"), "revision is not editable; inspect status")
        return draft

    def open_revision(self):
        """Open only a server-authorized revision. Never fall back to a new deposit."""
        parent = self.pkg.revise_of
        if not self.state.get("draftId"):
            require(self.state["phase"] != "revising", "earlier revise outcome uncertain; inspect Hexagon")
            base = BASE + "/" + parent
            prior = self.api.request("GET", base)
            previous = self._revision_identity(prior, parent)
            status = previous.get("status", previous.get("state"))
            require(status in ("published", "changes_requested", "compilation_hold"),
                    "parent is not published or correctable; inspect status")
            inherited = self._metadata(previous)
            inherited.pop("comments", None)
            arxiv = previous.get("arxivId", prior.get("arxivId", inherited.pop("arxivId", None)))
            for expected in (self.pkg.expected_arxiv, self.pkg.meta.get("arxivId")):
                if expected:
                    require(arxiv and arxiv_work(expected) == arxiv_work(arxiv),
                            "revision cannot change the record-level arXiv identifier")
            self.write(phase="revising", reviseOf=parent, parentArxivId=arxiv,
                       parentWork=self._work(previous) or self._work(prior), inheritedSha256=digest(encode(inherited)))
            try:
                result = self.api.request("POST", base + "/revise")
            except ApiError as exc:
                if exc.status in (400, 401, 403, 404, 409, 422, 429):
                    self.write(phase="new")
                raise
            child = extract_id(result, "draft")
            require(child != parent, "expected a distinct editable revision draft")
            self.write(draftId=child, phase="revision_metadata")
        data = self.api.request("GET", self.draft)
        draft = self._check_revision(data)
        # arxivId is on the work. Omit it from the revision PATCH.
        metadata = {k: v for k, v in self.pkg.meta.items() if k != "arxivId"}
        current = self._metadata(draft)
        require(current.pop("arxivId", self.state["parentArxivId"]) == self.state["parentArxivId"],
                "record arXiv identifier changed")
        same = encode(current) == encode(metadata)
        if not same:
            if current.get("comments") == "":
                current.pop("comments")
            require(self.state["phase"] == "revision_metadata"
                    and (not current or digest(encode(current)) == self.state["inheritedSha256"]),
                    "revision already edited; review it before proceeding")
        uploads = data.get("uploads", draft.get("uploads"))
        require(isinstance(uploads, list), "cannot verify existing revision uploads")
        planned = {r["relativePath"]: r for r in self.pkg.plan["uploads"]}
        existing = dict(self.state["files"])
        conflict = "revision files differ; only the owner can remove obsolete private uploads in the browser"
        for row in uploads:
            name = row.get("relativePath") if isinstance(row, dict) else None
            require(isinstance(name, str) and name in planned, conflict)
            wanted = planned.pop(name)
            upload_id = extract_id(row, "upload")
            require(all(row.get(k) == wanted[k] for k in ("kind", "sizeBytes")), conflict)
            if name in existing:
                require(upload_id == existing[name]["id"], conflict)
                if not existing[name].get("complete"):
                    continue
            if self.state.get("pendingUpload") == name and not row.get("sha256"):
                # The create succeeded but its reply was lost. Recover the part
                # size via the documented create-or-resume call for the same path.
                self.write(pendingId=upload_id)
                continue
            require(row.get("sha256") == wanted["sha256"], conflict)
            existing[name] = {"id": upload_id, "sha256": wanted["sha256"], "complete": True}
        require(not planned.keys() & existing.keys(), "staged upload vanished; inspect the revision")
        if not same:
            self.write(phase="patch_pending")
            self.api.request("PATCH", self.draft, metadata)
        self.write(phase="uploading", files=existing)

    def upload(self, request, data):
        filename = request["relativePath"]
        files = self.state["files"]
        base = self.draft + "/uploads"
        if filename not in files:
            # Hexagon documents POST /uploads as create-or-resume for an
            # identical file. A lost response can thus use this exact body again.
            if self.pkg.revise_of:
                if self.state.get("pendingUpload") != filename:
                    self.write(pendingUpload=filename, pendingId=None)
            reply = self.api.request("POST", base, request, expected=(200, 201))
            upload_id = extract_id(reply, "upload")
            if self.pkg.revise_of:
                require(self.state.get("pendingId") in (None, upload_id), "resumed upload id changed")
                self.state.pop("pendingUpload", None)
                self.state.pop("pendingId", None)
            upload = reply.get("upload") if isinstance(reply.get("upload"), dict) else reply
            size = upload.get("partSizeBytes") or upload.get("partSize") or reply.get("partSizeBytes") or 8 * MIB
            require(type(size) is int and 0 < size <= MAX_FILE and (len(data) + size - 1) // size <= 10000,
                    "invalid multipart size")
            files[filename] = {"id": upload_id, "part_size": size, "next_part": 1}
            self.write()
        entry = files[filename]
        route = base + "/" + identifier(entry["id"])
        if not entry.get("complete"):
            size = entry["part_size"]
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
        draft = self._check_revision(data) if self.pkg.revise_of else self._revision_identity(data, self.state["draftId"])
        expected = dict(self.pkg.meta)
        remote = self._metadata(draft)
        arxiv = draft.get("arxivId", data.get("arxivId", remote.pop("arxivId", None)))
        approved_id = expected.pop("arxivId", None)
        if self.pkg.revise_of:
            require(self.state.get("reviseOf") == self.pkg.revise_of, "revision parent mismatch")
            approved_id = self.state["parentArxivId"]
        require(arxiv == approved_id and encode(expected) == encode(remote),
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
        return {key: self.state[key] for key in ("draftId", "reviseOf", "phase", "plan_sha256", "receipt") if key in self.state}


def companion_arguments(command):
    command.add_argument("--repo", required=True, help="existing local paper-companion directory")
    command.add_argument("--out", help="create a new package directory outside the repository")
    command.add_argument("--revise-of", help="private source draft ID for a new revision")
    command.add_argument("--include-lean", action="store_true", help="attach project sources under anc/lean/")
    command.add_argument("--evidence", help="explicit verification.v1 JSON to include under anc/")
    mode = command.add_mutually_exclusive_group()
    mode.add_argument("--answers", help="approved metadata fields in a separate JSON file, or - for stdin")
    mode.add_argument("--ask", action="store_true", help="ask the author to select each declaration locally")


def parser():
    root = argparse.ArgumentParser(prog="hexagon-submit", allow_abbrev=False)
    sub = root.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor", help="offline credential presence and client version")
    companion_arguments(sub.add_parser("from-companion", allow_abbrev=False, help="prepare locally from a companion repository"))
    menu = sub.add_parser("choices", allow_abbrev=False, help="show all personal decisions")
    menu.add_argument("package", nargs="?")
    menu.add_argument("--ask", action="store_true", help="return selections without modifying the package")
    plan = sub.add_parser("plan", allow_abbrev=False, help="validate hexagon.json and hash only listed inputs")
    plan.add_argument("package")
    plan.add_argument("--revise-of", help="bind a revision plan to the source draft ID")
    receipt = sub.add_parser("receipt", allow_abbrev=False, help="read the local receipt for this exact package")
    receipt.add_argument("package")
    receipt.add_argument("--revise-of")
    for command in ("stage", "submit", "revise", "commit", "preview", "status", "check", "preview-status"):
        p = sub.add_parser(command, allow_abbrev=False)
        if command in ("status", "check", "preview-status", "preview"):
            p.add_argument("draft_id")
        else:
            p.add_argument("package")
            p.add_argument("--plan-sha256", required=True)
        if command in ("commit", "revise"):
            p.add_argument("--revise-of", help="parent draft ID, as in plan or hexagon.json")
        if command == "revise":
            p.add_argument("--confirm-revise", action="store_true", required=True)
        if command in ("stage", "submit", "revise"):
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
    if command == "from-companion":
        from types import ModuleType, SimpleNamespace
        helper = Path(__file__).with_name("companion_export.py")
        source = read_file(helper, MIB)
        if os.name == "posix" and token:
            info = helper.stat()
            require(info.st_uid in (0, os.geteuid()) and not info.st_mode & 0o022, "untrusted companion helper")
        module = ModuleType("companion_export")
        exec(compile(source, str(helper), "exec"), module.__dict__)
        helpers = SimpleNamespace(MIB=MIB, MAX_TEXT=MAX_TEXT, MAX_FILE=MAX_FILE, ALLOWED=ALLOWED,
                                  DECISIONS=DECISIONS, LICENSES=LICENSES, Refused=Refused, require=require,
                                  read_file=read_file, file_limit=file_limit, screen=screen, check_zip=check_zip,
                                  relative=relative, identifier=identifier, encode=encode, decode=decode, ask=ask,
                                  reject_credential_keys=reject_credential_keys, choices=choices, validate=validate,
                                  answers_needed=answers_needed)
        return module.prepare(args, helpers, token)
    if command == "choices":
        meta = {}
        if args.package:
            base = Path(os.path.abspath(Path(args.package).expanduser()))
            meta = decode(read_file(base / "hexagon.json", MAX_TEXT)).get("metadata")
            reject_credential_keys(meta)
            screen(encode(meta), token)
        require(isinstance(meta, dict), "metadata must be an object")
        if args.ask:
            ask(meta)
            screen(encode(meta), token)
        return {"choices": choices(meta), **answers_needed(meta), "network_required": False}
    pkg = Package(args.package, token, revise_of=getattr(args, "revise_of", None))
    if command == "plan":
        return {"plan_sha256": pkg.sha, "plan": pkg.plan, "choices": choices(pkg.meta),
                **answers_needed(pkg.meta), "network_required": False}
    if command == "receipt":
        require(token, "use the same submission credential to identify the receipt")
        path = private_root() / (pkg.sha + ".json")
        require(path.is_file(), "no receipt for this exact plan and credential")
        return Submission(pkg, None, path).result()
    require(args.plan_sha256 == pkg.sha, "plan changed; review content, credential and metadata again")
    if command == "revise":
        require(pkg.revise_of, "revise requires the source draft ID via --revise-of or reviseOf")
    elif command != "commit":
        require(not pkg.revise_of, "use revise for a revision package")
    show_choices(pkg.meta)
    if command in ("commit", "submit"):
        require(pkg.meta["rightsConfirmed"] is True, "final submission requires confirmed rights")
    api = Client(token)
    directory = private_root()
    lock_id = digest(encode(["revise", pkg.revise_of])) if pkg.revise_of else pkg.sha
    with locked(directory / (lock_id + ".lock")):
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
    except (OSError, ValueError, TypeError, KeyError, EOFError, OverflowError, RecursionError, RuntimeError,
            zipfile.BadZipFile, http.client.HTTPException) as exc:
        print(json.dumps({"ok": False, "error": type(exc).__name__, "hint": "inspect saved draft status before retrying"}))
        return 1
    print(json.dumps({"ok": True, **result}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
