"""Local preparation, review, and immutable input snapshots for Zenodo deposits."""
from __future__ import annotations

import contextlib
import datetime
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
import tempfile
import unicodedata
import zipfile

HERE = Path(__file__).resolve().parent
MIB = 1024**2
MAX_BYTES = 50_000_000_000
MAX_FILES = 100
SCHEMA = "zenodo-submit.v1"
TYPES = ("software", "dataset", "publication-preprint", "publication-article")
DOI_MODES = ("auto", "reserve", "existing")
PUBLIC = {"record": "public", "files": "public"}


class Refused(ValueError):
    """Only locally defined messages are safe to display."""


def require(condition, reason):
    if not condition:
        raise Refused(reason)


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(encode(value)).hexdigest()


def decode(raw):
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), "duplicate JSON key")
        return obj
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    require(isinstance(obj, dict), "expected a JSON object")
    return obj


def path_of(path):
    p = Path(os.path.abspath(Path(path).expanduser()))
    require(p == p.resolve(), "paths through links are not allowed")
    return p


def relative(value, *, flat=False):
    require(isinstance(value, str) and value, "expected a nonempty relative file name")
    path = PurePosixPath(value)
    require(path.parts and path.as_posix() == value and not path.is_absolute()
            and not re.search(r'[\\:<>"|?*\x00-\x1f\x7f]', value) and (not flat or len(path.parts) == 1),
            "invalid file path")
    for item in path.parts:
        name = item.casefold()
        require(name not in (".", "..", ".git", ".ssh", ".aws", ".config", ".netrc", ".lake",
                             "__pycache__", "client.json", "credentials.json", "oauth.json", "secrets",
                             "id_ed25519", "id_rsa", "secrets.json", ".ds_store", "__macosx")
                and not name.startswith(".env") and name == name.rstrip(" .")
                and not name.endswith((".key", ".pem", ".pfx", ".p12", ".env"))
                and not re.fullmatch(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", name),
                "unsafe or private file name")
    return path


def identity(p):
    info = p.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            and not getattr(info, "st_file_attributes", 0) & 0x400, "expected a regular single-link file")
    return info


@contextlib.contextmanager
def opened(p, maximum=MAX_BYTES):
    p = path_of(p)
    before = identity(p)
    require(before.st_size <= maximum, "file exceeds the size limit")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(p, flags), "rb") as f:
        require(os.path.samestat(before, os.fstat(f.fileno())), "file changed before open")
        yield f
        after = os.fstat(f.fileno())
        require(os.path.samestat(after, identity(p)) and before.st_size == after.st_size
                and before.st_mtime_ns == after.st_mtime_ns and path_of(p) == p, "file changed during read")


def read(p, maximum=4*MIB):
    with opened(p, maximum) as f:
        data = f.read(maximum + 1)
    require(len(data) <= maximum, "file exceeds the size limit")
    return data


def write_json(path, data):
    with path.open("xb") as f:
        f.write(encode(data) + b"\n")
    path.chmod(0o600)


def screen(raw, token=""):
    require(not (token and token.encode() in raw) and not re.search(
        rb"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----|(?i:(?:zenodo_(?:sandbox_)?token|refresh_token|"
        rb"client_secret|access_token|private_key|hexagon_submission_token|api_key|password)"
        rb"['\"]?\s*[:=]\s*['\"]?[^\s\"'$]+)", raw), "possible credential in deposit")


def stream(source, target=None, *, token="", limit=MAX_BYTES):
    sha = hashlib.sha256()
    md5 = hashlib.md5(usedforsecurity=False)  # Match Zenodo's transport checksum, in addition to SHA-256.
    total = 0
    tail = b""
    while block := source.read(MIB):
        total += len(block)
        require(total <= limit, "file set exceeds size limit")
        screen(tail + block, token)
        tail = block[-max(512, len(token)):]
        sha.update(block)
        md5.update(block)
        if target is not None:
            target.write(block)
    return {"size": total, "sha256": sha.hexdigest(), "md5": md5.hexdigest()}


def collision_key(name):
    return unicodedata.normalize("NFC", name).casefold()


def zip_members(path, token):
    members = []
    seen, regular = set(), set()
    total = 0
    with opened(path) as f:
        is_zip = zipfile.is_zipfile(f)
        require(is_zip == (path.suffix.lower() == ".zip"), "invalid or disguised ZIP archive")
        if not is_zip:
            return []
        with zipfile.ZipFile(f) as archive:
            require(len(archive.infolist()) <= 100000, "too many ZIP entries")
            for info in archive.infolist():
                name = info.filename.removesuffix("/")
                relative(name)
                screen(name.encode(), token)
                key = collision_key(name)
                mode = stat.S_IFMT(info.external_attr >> 16)
                require(info.filename == info.orig_filename and key not in seen and not info.flag_bits & 1
                        and mode in (0, stat.S_IFDIR if info.is_dir() else stat.S_IFREG)
                        and info.compress_type in (zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED), "unsafe ZIP entry")
                seen.add(key)
                if info.is_dir():
                    continue
                require(not name.lower().endswith((".zip", ".7z", ".tar", ".gz", ".xz", ".rar")),
                        "nested archives are not supported")
                regular.add(key)
                total += info.file_size
                require(total <= MAX_BYTES, "ZIP expansion exceeds deposit budget")
                with archive.open(info, mode="r", pwd=None) as member:
                    data = stream(member, token=token, limit=info.file_size)
                members.append({"path": name, "size": data["size"], "sha256": data["sha256"]})
            require(not any(str(parent) in regular for k in seen for parent in PurePosixPath(k).parents),
                    "ZIP file/directory collision")
    require(members, "empty archive")
    return members


def identifier(value):
    require(isinstance(value, (str, int)) and type(value) is not bool
            and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,127}", str(value)), "invalid record or draft ID")
    return str(value)


def doi(value):
    require(isinstance(value, str), "expected DOI")
    value = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", value.strip(), flags=re.I)
    require(re.fullmatch(r"10\.[0-9]{4,9}/[^\s\x00-\x1f]+", value), "invalid DOI")
    return value


def person(row):
    require(isinstance(row, dict), "invalid creator")
    if "person_or_org" in row:
        return row
    family = row.get("family-names") or row.get("family_name")
    given = row.get("given-names") or row.get("given_name")
    name = row.get("name", "")
    if not family and row.get("type") != "organizational" and "," in name:
        family, given = map(str.strip, name.split(",", 1))
    if family:
        data = {"type": "personal", "family_name": family}
        if given:
            data["given_name"] = given
        if row.get("orcid"):
            data["identifiers"] = [{"scheme": "orcid", "identifier": row["orcid"].removeprefix("https://orcid.org/")}]
    else:
        require(name and row.get("type") == "organizational" and "orcid" not in row,
                "supply family and given names, or an organization")
        data = {"type": "organizational", "name": name}
    result = {"person_or_org": data}
    affiliations = row.get("affiliations") or ([{"name": row["affiliation"]}] if row.get("affiliation") else [])
    if affiliations:
        result["affiliations"] = affiliations
    if row.get("role"):
        result["role"] = {"id": row["role"]} if isinstance(row["role"], str) else row["role"]
    return result


def metadata(raw):
    """Map .zenodo.json and explicit human answers to InvenioRDM metadata."""
    require(isinstance(raw, dict), "expected metadata object")
    meta = dict(raw)
    require(meta.pop("access_right", "open") == "open", "only public deposits are supported")
    resource = meta.pop("upload_type", None)
    if resource == "publication":
        resource += "-" + meta.pop("publication_type", "preprint")
    if resource:
        require("resource_type" not in meta, "ambiguous resource type")
        meta["resource_type"] = {"id": resource}
    if "license" in meta:
        require("rights" not in meta, "ambiguous license")
        license_id = meta.pop("license")
        if isinstance(license_id, dict):
            license_id = license_id.get("id")
        require(isinstance(license_id, str) and re.fullmatch("[a-zA-Z0-9.+-]+", license_id), "invalid license ID")
        meta["rights"] = [{"id": license_id.lower()}]
    if "keywords" in meta:
        require("subjects" not in meta, "ambiguous keywords")
        meta["subjects"] = [{"subject": word} for word in meta.pop("keywords")]
    for field in ("creators", "contributors"):
        if field in meta:
            require(isinstance(meta[field], list), "expected a list of people")
            meta[field] = [person(item) for item in meta[field]]
    for item in meta.get("related_identifiers", []):
        if "relation" in item:
            require("relation_type" not in item, "ambiguous identifier relation")
            item["relation_type"] = {"id": item.pop("relation").lower()}
    allowed = {"title", "description", "resource_type", "creators", "contributors", "publication_date",
               "version", "rights", "subjects", "related_identifiers", "languages", "publisher", "funding",
               "additional_descriptions", "references", "dates", "sizes", "formats", "additional_titles"}
    require(meta.keys() <= allowed, "unknown metadata field; use reviewed InvenioRDM metadata")
    return meta


def validate(meta):
    for k in ("title", "description", "publication_date", "publisher"):
        require(isinstance(meta.get(k), str) and meta[k].strip(), "missing " + k)
    require(not re.search(rb"<[A-Z][A-Z0-9_-]+>", encode(meta)), "unresolved template value")
    datetime.date.fromisoformat(meta["publication_date"])
    kind = meta.get("resource_type", {}).get("id")
    require(kind in TYPES, "unsupported resource type")
    if kind == "software":
        require(isinstance(meta.get("version"), str) and meta["version"].strip(), "missing software version")
    require(meta.get("creators"), "at least one creator is required")
    for row in [*meta["creators"], *meta.get("contributors", [])]:
        who = row["person_or_org"]
        field = {"personal": "family_name", "organizational": "name"}.get(who.get("type"))
        require(field and isinstance(who.get(field), str) and who[field].strip(), "incomplete creator identity")
        for item in who.get("identifiers", []):
            if item.get("scheme") == "orcid":
                require(re.fullmatch(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]", item["identifier"]), "invalid ORCID")
    for row in meta.get("contributors", []):
        require(row.get("role", {}).get("id"), "missing contributor role")
    require(meta.get("rights") and all(isinstance(item.get("id"), str) and item["id"] for item in meta["rights"]),
            "select a Zenodo license")
    for item in meta.get("related_identifiers", []):
        require(item.get("identifier") and item.get("scheme") and item.get("relation_type", {}).get("id"),
                "incomplete related identifier")


def choices():
    return {"resource_types": list(TYPES), "actions": ["new", "new-version", "edit-metadata"],
            "doi": list(DOI_MODES), "access": ["public"], "rights_confirmed": [True, False],
            "licenses": "Use licenses --query TEXT for the current Zenodo catalogue",
            "verification": ["unverified", "failed", "verified against supplied evidence"],
            "publisher": "Zenodo for a new deposit, original publisher for a previously published work",
            "review": ["title", "description", "publication_date", "publisher", "version", "creators, ORCIDs and affiliations",
                       "contributors and roles", "licenses", "links to related works", "all files and checksums"]}


def validate_doi(settings):
    require(isinstance(settings, dict) and settings.get("mode") in DOI_MODES, "choose auto, reserve or existing DOI")
    if settings["mode"] == "existing":
        require(set(settings) == {"mode", "identifier"}, "provide the DOI of this object")
        require(doi(settings["identifier"]) == settings["identifier"], "use the bare DOI")
    else:
        require(set(settings) == {"mode"}, "unexpected DOI value")


def decisions(raw, answers, ask):
    settings = raw.get("doi", {"mode": "auto"})
    if isinstance(settings, str):
        settings = {"mode": "existing", "identifier": doi(settings)}
    form = {"metadata": dict(raw["metadata"]), "rights_confirmed": raw.get("rights_confirmed", False),
            "doi": settings}
    if answers:
        obj = decode(sys.stdin.buffer.read(4*MIB + 1) if answers == "-" else read(Path(answers)))
        require(obj.keys() <= form.keys(), "unknown answer field")
        meta = obj.pop("metadata", {})
        if "license" in meta:
            form["metadata"].pop("rights", None)
        if "rights" in meta:
            form["metadata"].pop("license", None)
        form["metadata"].update(meta)
        form.update(obj)
    if ask:
        print(json.dumps({"choices": choices(), "proposal": form}, ensure_ascii=False, indent=2), file=sys.stderr)
        print("Metadata changes as one JSON object, or Enter to keep proposed values", file=sys.stderr, flush=True)
        changes = json.loads(input().strip() or "{}")
        require(isinstance(changes, dict), "metadata answers must be an object")
        if "license" in changes:
            form["metadata"].pop("rights", None)
        if "rights" in changes:
            form["metadata"].pop("license", None)
        form["metadata"].update(changes)
        print("DOI mode (auto/reserve/existing)", file=sys.stderr, flush=True)
        mode = input().strip()
        require(mode in DOI_MODES, "unknown DOI mode")
        form["doi"] = {"mode": mode}
        if mode == "existing":
            print("DOI of this exact object", file=sys.stderr, flush=True)
            form["doi"]["identifier"] = doi(input())
        print("Confirm authority to publish all selected files under the chosen license? [yes/no]",
              file=sys.stderr, flush=True)
        form["rights_confirmed"] = input().strip().lower() in ("yes", "có")
    validate_doi(form["doi"])
    require(type(form["rights_confirmed"]) is bool, "rights_confirmed must be boolean")
    form["metadata"] = metadata(form["metadata"])
    # The API accepts a draft without a publisher but rejects DOI registration.
    # Include the suggested value before review so it is bound to the plan.
    if (form["doi"]["mode"] != "existing"
            and form["metadata"].get("resource_type", {}).get("id") != "publication-article"):
        form["metadata"].setdefault("publisher", "Zenodo")
    return form


def read_yaml(path):
    raw = read(path)
    if raw.lstrip().startswith(b"{"):
        return decode(raw)
    try:
        import yaml
    except ImportError:
        raise Refused("PyYAML is needed for companion YAML") from None

    class Loader(yaml.SafeLoader):
        def compose_node(self, parent, index):
            if self.check_event(yaml.AliasEvent):
                raise Refused("YAML aliases are unsupported")
            return super().compose_node(parent, index)

        def construct_mapping(self, node, deep=False):
            result = super().construct_mapping(node, deep=deep)
            require(len(result) == len(node.value), "duplicate metadata key")
            return result

    try:
        loader = Loader(raw)
        try:
            result = loader.get_single_data()
        finally:
            loader.dispose()
    except yaml.YAMLError:
        raise Refused("invalid companion YAML") from None
    require(isinstance(result, dict), "expected a mapping")
    return result


def artifact_helper():
    # The installer supplies this dependency in a sibling directory.
    location = HERE.parent / "zenodo-artifact"
    sys.path.insert(0, str(location))
    import zenodo_artifact
    return zenodo_artifact


def verification_result(raw, commit):
    require(commit and raw.get("commit") == commit, "evidence is for a different or unknown revision")
    steps = raw.get("steps")
    required = {"checkout", "lean", "lake_check", "comparator", "axioms", "inventory",
                "forbidden_tokens", "correspondence"}
    require(isinstance(steps, dict) and required <= steps.keys()
            and all(value in ("success", "failure", "cancelled", "skipped", "not_run")
                    for value in steps.values()), "unknown Verify evidence")
    if "failure" in steps.values():
        return "failed"
    return "verified" if all(value == "success" for value in steps.values()) else "unverified"


def evidence_status(repo, proof, commit, tracked):
    if not proof:
        return "unverified", None
    raw = decode(read(Path(proof)))
    verdict = verification_result(raw, commit)
    # Match the companion workflow's ordered directory walk, restricted to the
    # tracked tree at checkout. Extra local build products confer no credit.
    sha = hashlib.sha256()
    for item in sorted(tracked, key=lambda p: (p.parts[:-1], p.name)):
        if item.name == "verification.json" or item.suffix == ".log" or set(item.parts) & {".lake", ".git", ".cache", "__pycache__"}:
            continue
        with opened(repo / item) as f:
            file_hash = hashlib.file_digest(f, "sha256") if hasattr(hashlib, "file_digest") else None
            if file_hash is None:
                file_hash = hashlib.sha256()
                for block in iter(lambda: f.read(MIB), b""):
                    file_hash.update(block)
        sha.update(item.as_posix().encode() + b"\0" + file_hash.digest())
    require(sha.hexdigest() == raw.get("source_sha256"), "evidence differs from the companion source tree")
    report = {"commit": commit, "steps": raw["steps"], "source_sha256": sha.hexdigest()}
    for key in ("run_id", "run_attempt"):
        if key in raw:
            require(str(raw[key]).isdigit(), "invalid verification run reference")
            report[key] = str(raw[key])
    return verdict, report


def git_tree(repo):
    if not os.path.lexists(repo / ".git"):
        return None, set()
    env = {"PATH": os.defpath, "HOME": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_ALLOW_PROTOCOL": "", "GIT_NO_REPLACE_OBJECTS": "1", "GIT_OPTIONAL_LOCKS": "0"}
    if os.name == "nt":
        env.update({k: os.environ[k] for k in ("SystemRoot", "PATH") if k in os.environ})
    artifact_helper().admit_git_config(repo, env, allow_ssh_origin=True)

    def git(*args):
        return subprocess.check_output(["git", "--no-pager", "-c", "core.fsmonitor=false", "-c",
                                        "core.hooksPath=" + os.devnull, "-C", str(repo), *args],
                                       cwd=repo, env=env, stderr=subprocess.DEVNULL, timeout=60).decode()
    commit = git("rev-parse", "--verify", "HEAD").strip()
    require(re.fullmatch(r"[a-f0-9]{40}", commit) and not git("status", "--porcelain", "--untracked-files=no"),
            "use a clean companion revision")
    rows = git("ls-tree", "-r", "-z", commit).split("\0")
    tracked = set()
    for row in filter(None, rows):
        entry, name = row.split("\t", 1)
        require(entry.split()[0] in ("100644", "100755"), "links or submodules in companion tree")
        tracked.add(PurePosixPath(name))
    return commit, tracked


def citation_person(row):
    if "name" in row and not row.get("family-names"):
        return person({**row, "type": "organizational"})
    return person(row)


def companion(repo, kind, extra, proof, work):
    repo = path_of(repo)
    require(repo.is_dir(), "expected companion directory")
    commit, tracked = git_tree(repo)
    cff = read_yaml(repo / "CITATION.cff")
    formal = read_yaml(repo / "formalization.yaml")
    paper = cff.get("preferred-citation", {})
    software = kind == "software"
    publication = kind.startswith("publication-")
    require(software or not proof, "Lean evidence belongs on a software record")
    owner = cff if software else paper if publication else {}
    meta = {"resource_type": {"id": kind}, "title": owner.get("title", ""),
            "creators": [citation_person(a) for a in owner.get("authors", [])],
            "publication_date": datetime.date.today().isoformat()}
    if software:
        meta["description"] = formal.get("project", {}).get("description") or meta["title"]
        meta["version"] = str(cff.get("version") or (commit[:12] if commit else ""))
        if cff.get("license"):
            meta["license"] = cff["license"]
    sources = [s for s in formal.get("sources", []) if s.get("relationship") == "formalizes"]
    source = sources[0] if len(sources) == 1 else {}
    links = []
    hints = {"paper_title": paper.get("title"), "paper_authors": paper.get("authors", []),
             "paper_license": source.get("license"), "software_license": cff.get("license"),
             "software_authors": cff.get("authors", []), "source_commit": commit}
    if not publication:
        if paper.get("doi") or str(source.get("id", "")).lower().startswith("doi:"):
            links.append(("doi", doi(paper.get("doi") or source["id"]), "issupplementto"))
        for candidate in (paper.get("url", ""), source.get("id", "")):
            match = re.fullmatch(r"(?:https://arxiv\.org/abs/|arxiv:)(\d{2}(?:0[1-9]|1[0-2])\.\d{4,5}(?:v\d+)?)",
                                 str(candidate), re.I)
            if match:
                links.append(("arxiv", match[1], "issupplementto"))
                break
    if cff.get("repository-code"):
        url = cff["repository-code"].rstrip("/")
        require(re.fullmatch(r"https://github\.com/[\w.-]+/[\w.-]+", url), "review repository URL")
        links.append(("url", url + ("/tree/" + commit if commit else ""), "issupplementedby" if publication else "isderivedfrom"))
    if links:
        meta["related_identifiers"] = [{"scheme": scheme, "identifier": value,
                                        "relation_type": {"id": relation}} for scheme, value, relation in links]
    msc = formal.get("classification", {}).get("msc2020", [])
    if msc:
        meta["subjects"] = [{"subject": "MSC2020 " + str(code)} for code in msc]
    tex_path = repo / "paper/paper.tex"
    if tex_path.is_file():
        tex = read(tex_path).decode("utf-8")
        abstract = re.search(r"\\begin\{abstract\}(.*?)\\end\{abstract\}", tex, re.S)
        if abstract:
            hints["paper_abstract"] = " ".join(re.sub(r"(?m)(?<!\\)%[^\n]*", "", abstract[1]).split())
            if publication:
                meta["description"] = hints["paper_abstract"]
        keywords = re.search(r"\bpdfkeywords\s*=\s*\{([^{}]+)\}", tex)
        if keywords:
            meta.setdefault("subjects", []).extend({"subject": x.strip()} for x in keywords[1].split(",") if x.strip())
    files, evidence = [], {"status": "unverified" if software else "not_applicable", "source_commit": commit}
    if publication:
        files.append(repo / "paper/paper.pdf")
    if software:
        try:
            import tomllib
        except ModuleNotFoundError:
            raise Refused("companion Lean export needs Python 3.11 or later") from None
        lake = tomllib.loads(read(repo / "lakefile.toml").decode())
        libs = {row["name"] for row in lake["lean_lib"]}
        require(all(name.isidentifier() for name in libs), "unexpected library name")
        names = {"lakefile.toml", "lean-toolchain", "lake-manifest.json", "LICENSE"}
        require(all((repo / name).is_file() for name in names), "incomplete Lean project")
        for item in (tracked if commit else (p.relative_to(repo) for lib in libs for p in
                    [repo / (lib + ".lean"), *(repo / lib).rglob("*.lean")] if p.is_file())):
            if item.suffix == ".lean" and item.parts[0].removesuffix(".lean") in libs:
                names.add(item.as_posix())
        require(any(n.endswith(".lean") for n in names), "no Lean source files")
        for name in ("NOTICE.md", "comparator.json"):
            if (repo / name).is_file():
                names.add(name)
        if (repo / "licenses").is_dir():
            names.update(p.relative_to(repo).as_posix() for p in (repo / "licenses").glob("LICENSE-*.txt"))
        if commit:
            require(all(PurePosixPath(n) in tracked for n in names), "untracked software input")
        archive = work / "source.zip"
        with zipfile.ZipFile(archive, "x", compression=zipfile.ZIP_DEFLATED) as z:
            for name in sorted(names):
                with opened(repo / relative(name)) as f, z.open(name, "w", force_zip64=True) as dest:
                    stream(f, dest)
        status, report = evidence_status(repo, proof, commit, tracked)
        evidence.update(status=status, toolchain=read(repo / "lean-toolchain").decode().strip(),
                        manifest_sha256=hashlib.sha256(read(repo / "lake-manifest.json")).hexdigest())
        if report:
            evidence["report_sha256"] = digest(report)
            write_json(work / "verification.json", report)
            files.append(work / "verification.json")
        files.append(archive)
        (work / "REPRODUCE.md").write_text(
            f"# Reproduce the Lean build\n\nVerification status for the original tree is **{status}**. "
            f"Source revision is {commit or 'unknown'}.\n\nUse the archived lean-toolchain and Lake manifest. "
            "In an isolated environment, fetch dependencies and run 'lake build'. "
            "The verification status refers to supplied evidence for the original tree. "
            "It does not establish mathematical equivalence or check this extracted subset.\n", encoding="utf-8")
        files.append(work / "REPRODUCE.md")
    if commit:
        require(git_tree(repo)[0] == commit, "companion changed during export")
    files.extend(repo / relative(name) for name in extra)
    require(files, "name the dataset files explicitly")
    return {"metadata": meta, "evidence": evidence, "hints": hints}, files


def from_artifact(base):
    base = path_of(base)
    require(artifact_helper().validate_bundle(base)["ok"], "zenodo-artifact validation failed")
    meta = decode(read(base / "metadata.json"))
    meta.setdefault("publication_date", datetime.date.today().isoformat())
    report = decode(read(base / "verification-summary.json"))
    evidence = {"status": "verified", "source_commit": report["source"]["commit"],
                "semantic_status": report.get("semantic_status", "pending")}
    return {"metadata": meta, "evidence": evidence}, sorted(base.iterdir())


def file_set(paths):
    require(0 < len(paths) <= MAX_FILES, "expected 1 to 100 files")
    seen = set()
    for p in paths:
        name = str(relative(p.name, flat=True))
        key = collision_key(name)
        require(key not in seen, "duplicate upload filename")
        seen.add(key)


def inventory(directory, token="", target=None):
    paths = sorted(directory.iterdir())
    file_set(paths)
    files = []
    total = 0
    for p in paths:
        screen(p.name.encode(), token)
        with opened(p) as f, (open(target / p.name, "xb") if target else contextlib.nullcontext()) as out:
            item = stream(f, out, token=token, limit=MAX_BYTES-total)
        require(item["size"] > 0, "empty upload file")
        total += item["size"]
        members = zip_members((target or directory) / p.name, token)
        files.append({"key": p.name, **item, **({"members": members} if members else {})})
    return files


def prepare(args, token=""):
    out = Path(os.path.abspath(Path(args.out).expanduser()))
    require(out.parent.is_dir() and out == out.resolve() and not os.path.lexists(out), "choose a new output directory")
    mode = args.command
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        work = Path(tmp)
        if mode == "prepare":
            manifest = path_of(args.manifest)
            obj = decode(read(manifest))
            require(obj.keys() <= {"files", "metadata", "doi", "rights_confirmed"}, "unexpected manifest field")
            require(isinstance(obj.get("files"), list), "provide explicit files")
            paths = [manifest.parent / relative(name) for name in obj["files"]]
        else:
            base = path_of(args.bundle if mode == "from-artifact" else args.repo)
            require(not out.is_relative_to(base), "output must be outside source")
            if mode == "from-artifact":
                obj, paths = from_artifact(base)
            else:
                obj, paths = companion(base, args.type, args.file, args.evidence, work)
        file_set(paths)
        screen(encode(obj), token)
        form = decisions(obj, args.answers, args.ask)
        screen(encode(form), token)
        pkg = work / "package"
        pkg.mkdir(mode=0o700)
        files = pkg / "files"
        files.mkdir(mode=0o700)
        total = 0
        for path in paths:
            with opened(path) as src, (files / path.name).open("xb") as dest:
                total += stream(src, dest, token=token, limit=MAX_BYTES - total)["size"]
            (files / path.name).chmod(0o600)
        if mode == "from-artifact":
            require(artifact_helper().validate_bundle(files)["ok"], "artifact changed during preparation")
        entries = inventory(files, token)
        meta = form.pop("metadata")
        missing = []
        try:
            validate(meta)
        except Refused as problem:
            missing.append(str(problem))
        write_json(pkg / "metadata.json", meta)
        evidence = obj.get("evidence", {"status": "unverified"})
        spec = {"schema": SCHEMA, "source": mode, "files": [e["key"] for e in entries],
                "evidence": evidence, **form}
        write_json(pkg / "zenodo-submit.json", spec)
        (pkg / "SHA256SUMS").write_text("".join(f"{e['sha256']}  {e['key']}\n" for e in entries), encoding="utf-8")
        (pkg / "SHA256SUMS").chmod(0o600)
        require(not os.path.lexists(out), "destination already exists")
        pkg.rename(out)
    return {"package": str(out), "status": "needs_answers" if missing else "prepared", "issues": missing,
            "metadata": meta, "evidence": evidence, "choices": choices(),
            "doi": spec["doi"], "rights_confirmed": spec["rights_confirmed"], "files": entries,
            "hints": obj.get("hints", {}), "network_required": False}


def inspect_package(base, token, snapshot=None):
    base = path_of(base)
    spec = decode(read(base / "zenodo-submit.json"))
    require(spec.keys() == {"schema", "source", "files", "evidence", "rights_confirmed", "doi"}
            and spec["schema"] == SCHEMA and spec["source"] in ("from-companion", "from-artifact", "prepare"),
            "unknown package format")
    require(type(spec["rights_confirmed"]) is bool, "rights confirmation must be boolean")
    validate_doi(spec["doi"])
    meta = decode(read(base / "metadata.json"))
    validate(meta)
    require(metadata(meta) == meta, "use normalized package metadata")
    screen(encode([spec, meta]), token)
    directory = path_of(base / "files")
    entries = inventory(directory, token, snapshot)
    require(spec["files"] == [e["key"] for e in entries], "file set changed; prepare again")
    sums = "".join(f"{e['sha256']}  {e['key']}\n" for e in entries)
    require(read(base / "SHA256SUMS").decode().splitlines() == sums.splitlines(), "checksum mismatch; prepare again")
    content = snapshot or directory
    evidence = spec["evidence"]
    kind = meta["resource_type"]["id"]
    if spec["source"] == "from-artifact":
        original, _ = from_artifact(content)
        require(evidence == original["evidence"] and kind == "software", "artifact evidence changed")
    elif spec["source"] == "from-companion":
        status = "not_applicable" if kind != "software" else "unverified"
        if kind == "software":
            require({"source.zip", "REPRODUCE.md"} <= set(spec["files"]), "incomplete software export")
            if "verification.json" in spec["files"]:
                report = decode(read(content / "verification.json"))
                require(evidence.get("report_sha256") == digest(report), "verification evidence changed")
                status = verification_result(report, evidence.get("source_commit"))
            require(("**" + status + "**") in read(content / "REPRODUCE.md").decode(),
                    "reproduction instructions disagree with evidence")
        require(status == evidence.get("status"), "incorrect verification claim")
    else:
        require(evidence == {"status": "unverified"}, "standalone uploads cannot claim verified status")
    return {**spec, "metadata": meta, "files": entries}
