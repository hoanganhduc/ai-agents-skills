"""Local-only reader of a paper-companion tree. No project code or TeX is executed."""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile


def mapping(path, hx):
    raw = hx.read_file(path, hx.MIB)
    if raw.lstrip().startswith(b"{"):
        return hx.decode(raw)
    try:
        import yaml
    except ImportError:
        raise hx.Refused("PyYAML is required to read companion YAML and CFF files") from None

    class Loader(yaml.SafeLoader):
        def compose_node(self, parent, index):
            if self.check_event(yaml.AliasEvent):
                raise hx.Refused("YAML aliases are unsupported in companion metadata")
            return super().compose_node(parent, index)

        def construct_mapping(self, node, deep=False):
            data = super().construct_mapping(node, deep=deep)
            hx.require(len(data) == len(node.value), "duplicate companion metadata key")
            return data

    try:
        loader = Loader(raw)
        try:
            doc = loader.get_single_data()
        finally:
            loader.dispose()
    except yaml.YAMLError:
        raise hx.Refused("invalid companion YAML or CFF") from None
    hx.require(isinstance(doc, dict), "expected companion metadata mapping")
    return doc


def plain(value):
    if not isinstance(value, str) or re.search(r"\{\{[A-Z_]+\}\}|<[^>]+>", value):
        return ""
    return " ".join(value.split())


def visible_tex(source):
    # Ignore examples of TeX commands in verbatim material. Keep escaped
    # percent signs, remove real comments and ignore trailing editor notes.
    text = re.sub(r"\\begin\s*\{(verbatim\*?|Verbatim|lstlisting|minted|comment)\}.*?\\end\s*\{\1\}"
                  r"|\\verb\*?(?![a-zA-Z])([^\s]).*?\2", " ", source, flags=re.S)
    text = re.sub(r"(?m)(?<!\\)((?:\\\\)*)%[^\n]*(?:\n|$)", r"\1", text)
    return re.split(r"\\(?:end\s*\{document\}|endinput\b)", text, maxsplit=1)[0]


def tex_body(text, field):
    env = re.search(r"\\begin\s*\{" + field + r"\}(.*?)\\end\s*\{" + field + r"\}", text, re.S)
    if env:
        return plain(env[1])
    match = re.search(r"\\" + field + r"\s*(?:\[[^\]]*\])?\s*\{", text)
    if not match:
        return ""
    depth = 1
    for brace in re.finditer(r"\\.|[{}]", text[match.end():], re.S):
        depth += int(brace[0] == "{") - int(brace[0] == "}")
        if depth == 0:
            return plain(text[match.end():match.end() + brace.start()])
    return ""


TEX_COMMAND = re.compile(
    r"\\(input|include|includegraphics|includepdf|bibliography|addbibresource|bibliographystyle|"
    r"documentclass|LoadClass|RequirePackage|usepackage|lstinputlisting)\*?\s*"
    r"(?:\[[^\]]*\]\s*)?\{([^{}]*)\}|\\input[ \t]+([^\\\s{}%]+)"
)
OPTIONAL = {"bibliographystyle": ".bst", "documentclass": ".cls", "LoadClass": ".cls",
            "RequirePackage": ".sty", "usepackage": ".sty"}


def paper_files(repo, hx, token):
    root = repo / "paper"
    hx.require(root.is_dir() and root.resolve() == root, "expected a regular paper directory")
    main = "paper.tex" if (root / "paper.tex").exists() else "main.tex"
    hx.require((root / main).is_file(), "missing paper/paper.tex or paper/main.tex")
    files, sources, graphics = {}, [], [""]
    pending = [main]
    while pending:
        name = pending.pop()
        if name in files:
            continue
        rel = hx.relative(name)
        hx.require(rel.parts[0].lower() != "anc", "anc/ is reserved for explicit attachments")
        data = hx.read_file(root / rel, hx.file_limit(rel))
        hx.screen(data, token)
        files[name] = data
        hx.require(sum(map(len, files.values())) <= hx.MAX_FILE, "selected sources exceed ZIP budget")
        if rel.suffix.lower() not in (".tex", ".sty", ".cls", ".ltx"):
            continue
        text = visible_tex(data.decode("utf-8"))
        if rel.suffix.lower() == ".tex":
            sources.append(text)
        for group in re.findall(r"\\graphicspath\s*\{((?:\s*\{[^{}]*\}\s*)+)\}", text):
            for value in re.findall(r"\{([^{}]+)\}", group):
                if value not in (".", "./"):
                    graphics.append(hx.relative(value.removeprefix("./").rstrip("/")).as_posix() + "/")
        if re.search(r"\\(?:input|include|includegraphics|includepdf|bibliography|addbibresource|lstinputlisting)\b",
                     TEX_COMMAND.sub("", text)):
            raise hx.Refused("unresolved TeX dependency; prepare an explicit package")
        for match in TEX_COMMAND.finditer(text):
            command = match[1] or "input"
            raw = match[2] if match[1] else match[3]
            for part in raw.split(",") if command in ("usepackage", "RequirePackage", "bibliography") else [raw]:
                value = part.strip().removeprefix("./")
                hx.require(not re.search(r"[\\#$]", value), "dynamic TeX dependency; prepare an explicit package")
                path = hx.relative(value)
                suffix = OPTIONAL.get(command, ".tex")
                if command in ("bibliography", "addbibresource"):
                    suffix = ".bib"
                elif command == "includepdf":
                    suffix = ".pdf"
                variants = [value] if path.suffix else [value + suffix]
                if command == "includegraphics" and not path.suffix:
                    variants = [value + ext for ext in (".pdf", ".png", ".jpg", ".jpeg", ".eps")]
                prefixes = graphics if command == "includegraphics" else [""]
                if str(rel.parent) != ".":
                    prefixes = [*prefixes, str(rel.parent) + "/"]
                found = next((p + v for p in prefixes for v in variants if (root / (p + v)).is_file()), None)
                if found is None:
                    hx.require(command in OPTIONAL, "missing paper dependency " + value)
                    continue
                hx.require(found != str(PurePosixPath(main).with_suffix(".pdf")), "compiled paper cannot be an asset")
                pending.append(found)
    return main, files, "\n".join(sources)


def contributors(rows):
    people = []
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict):
            name = plain(row.get("name")) or " ".join(filter(None, (
                plain(row.get("given-names")), plain(row.get("name-particle")),
                plain(row.get("family-names")), plain(row.get("name-suffix")))))
            orcid = plain(row.get("orcid")).removeprefix("https://orcid.org/")
        else:
            name, orcid = plain(row), ""
        if not name:
            return []
        author = {"name": name}
        if re.fullmatch(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]", orcid):
            author["orcid"] = orcid
        people.append(author)
    return people


def arxiv(value):
    value = re.sub(r"^(?:arxiv:\s*|https?://arxiv\.org/(?:abs|pdf)/)", "", plain(value), flags=re.I)
    value = value.removesuffix(".pdf")
    if re.fullmatch(r"(?:\d{2}(?:0[1-9]|1[0-2])\.\d{4,5}|[a-zA-Z.-]+/\d{7})(?:v[1-9]\d*)?", value):
        return value
    return ""


def extract(repo, tex, hx):
    cff = mapping(repo / "CITATION.cff", hx)
    formal_path = repo / "formalization.yaml"
    formal = mapping(formal_path, hx) if formal_path.exists() else {}
    cited = cff.get("preferred-citation") or {}
    hx.require(isinstance(cited, dict), "invalid preferred citation")
    hx.require(isinstance(formal.get("sources", []), list) and isinstance(formal.get("automation", {}), dict),
               "invalid formalization metadata")
    primary = [s for s in formal.get("sources", []) if isinstance(s, dict) and s.get("relationship") == "formalizes"]
    source = primary[0] if len(primary) == 1 else {}
    classification = formal.get("classification") or {}
    hx.require(isinstance(classification, dict), "invalid classification")
    warnings = []
    meta = dict.fromkeys(hx.DECISIONS)
    title = plain(cited.get("title")) or plain(source.get("title")) or tex_body(tex, "title")
    authors = contributors(cited.get("authors")) or contributors(source.get("authors"))
    if plain(source.get("title")) and plain(cited.get("title")) and plain(source["title"]) != title:
        warnings.append("paper title differs between CITATION.cff and formalization.yaml")
    if contributors(source.get("authors")) and [a["name"] for a in authors] != [
            a["name"] for a in contributors(source["authors"])]:
        warnings.append("paper author list differs between CITATION.cff and formalization.yaml")
    cats = classification.get("arxiv") or []
    codes = classification.get("msc2020") or []
    hx.require(isinstance(cats, list) and isinstance(codes, list), "expected classification lists")
    if not codes:
        codes = re.findall(r"\b\d{2}(?:[A-Z]|-)\d{2}\b", tex_body(tex, "subjclass"))
    meta.update(title=title or None, abstract=tex_body(tex, "abstract") or None, authors=authors,
                subject=plain(cats[0]) if cats else None,
                mscCodes=[plain(c) for c in codes if plain(c)])
    if len(cats) > 1:
        meta["crossListSubjects"] = [plain(c) for c in cats[1:] if plain(c)]
    identifiers = {arxiv(cited.get("url")), arxiv(source.get("id"))} - {""}
    if len(identifiers) == 1:
        meta["arxivId"] = identifiers.pop()
    elif identifiers:
        warnings.append("conflicting arXiv identifiers omitted")
    kw = tex_body(tex, "keywords")
    if not kw:
        match = re.search(r"\bpdfkeywords\s*=\s*\{([^{}]*)\}", tex)
        kw = match[1] if match else ""
    if kw:
        tags = list(dict.fromkeys(t.strip() for t in re.split("[,;]", kw) if t.strip()))
        if len(tags) <= 12 and all(len(t) <= 80 for t in tags):
            meta["tags"] = tags
        else:
            warnings.append("review keywords manually; they exceed the API limits")
    if meta["abstract"] and "\\" in meta["abstract"]:
        warnings.append("abstract contains TeX; review custom commands before submission")
    # These are suggestions only. A software licence never licenses the paper.
    licence = plain(source.get("license"))
    suggested = {re.sub(r"\s+", "-", x): x for x in hx.LICENSES}.get(licence)
    hints = {"paper_license": suggested or licence or None,
             "lean_automation_notes": plain((formal.get("automation") or {}).get("notes")) or None,
             "figures_in_tex": len(re.findall(r"\\begin\s*\{figure\*?\}", tex))}
    pdf = repo / "paper/paper.pdf"
    if pdf.is_file() and pdf.resolve() == pdf and Path("/usr/bin/pdfinfo").is_file():
        try:
            result = subprocess.run(["/usr/bin/pdfinfo", str(pdf)], env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"},
                                    timeout=10, capture_output=True, encoding="utf-8", errors="replace")
            count = re.search(r"(?m)^Pages:\s*(\d+)$", result.stdout)
            if result.returncode == 0 and count:
                hints["pages_in_companion_pdf"] = int(count[1])
        except (OSError, subprocess.SubprocessError):
            warnings.append("unable to read companion PDF page count")
    return meta, hints, warnings


def additional_files(repo, args, hx):
    files = {}
    if args.include_lean:
        try:
            import tomllib
        except ImportError:
            raise hx.Refused("attaching Lean sources requires Python 3.11 or later") from None
        lake = hx.read_file(repo / "lakefile.toml", hx.MAX_TEXT)
        libraries = tomllib.loads(lake.decode("utf-8")).get("lean_lib", [])
        paths = {repo / "lakefile.toml", repo / "lean-toolchain", repo / "lake-manifest.json"}
        if (repo / "LICENSE").is_file():
            paths.add(repo / "LICENSE")
        for library in libraries:
            hx.require(isinstance(library, dict), "invalid lakefile library")
            name = library.get("name")
            hx.require(isinstance(name, str) and name.isidentifier(), "unsupported Lean library name")
            if name in ("Challenge", "Meta"):
                continue
            root = repo / name
            if root.with_suffix(".lean").is_file():
                paths.add(root.with_suffix(".lean"))
            if root.is_dir():
                hx.require(root.resolve() == root, "unsafe Lean source directory")
                paths.update(root.rglob("*.lean"))
        hx.require(any(p.suffix == ".lean" for p in paths), "no Lean library sources found")
        for path in sorted(paths):
            name = hx.relative(path.relative_to(repo).as_posix())
            files["anc/lean/" + str(name)] = hx.read_file(path, hx.MAX_TEXT)
    if args.evidence:
        path = Path(os.path.abspath(Path(args.evidence).expanduser()))
        evidence = hx.decode(hx.read_file(path, hx.MAX_TEXT))
        # Only the public verification fields, never runner URLs, paths or private logs.
        steps = evidence.get("steps")
        keys = ("checkout", "lean", "lake_check", "comparator", "axioms", "inventory",
                "forbidden_tokens", "correspondence")
        hx.require(isinstance(steps, dict) and all(steps.get(k) in
                   ("success", "failure", "skipped", "cancelled", "not_run") for k in keys)
                   and re.fullmatch(r"[a-f0-9]{40}", str(evidence.get("commit")))
                   and re.fullmatch(r"[a-f0-9]{64}", str(evidence.get("source_sha256"))),
                   "expected a companion verification report with commit, source_sha256 and steps")
        files["anc/verification.json"] = hx.encode({
            "commit": evidence["commit"], "source_sha256": evidence["source_sha256"],
            "steps": {k: steps[k] for k in keys}})
    return files


def prepare(args, hx, token):
    repo = Path(os.path.abspath(Path(args.repo).expanduser()))
    hx.require(repo.resolve() == repo and repo.is_dir(), "expected a non-link companion directory")
    main, files, tex = paper_files(repo, hx, token)
    meta, hints, warnings = extract(repo, tex, hx)
    if args.answers:
        raw = sys.stdin.buffer.read(hx.MAX_TEXT + 1) if args.answers == "-" else hx.read_file(
            Path(os.path.abspath(Path(args.answers).expanduser())), hx.MAX_TEXT)
        hx.require(len(raw) <= hx.MAX_TEXT, "answers file too large")
        answers = hx.decode(raw)
        hx.require(answers.keys() <= hx.ALLOWED, "unknown metadata override")
        meta.update(answers)
    hx.reject_credential_keys(meta)
    hx.screen(hx.encode([meta, hints]), token)
    if isinstance(meta.get("authors"), list) and len(meta["authors"]) == 1:
        meta.setdefault("submittingContributorIndex", 0)
    hx.choices(meta)
    if args.ask:
        hx.ask(meta)
    i = meta.get("submittingContributorIndex")
    people = meta.get("authors")
    if type(i) is int and isinstance(people, list) and 0 <= i < len(people) and isinstance(people[i], dict):
        meta.setdefault("sponsorName", people[i].get("name"))
    spec = {"source": "paper.zip", "main": main, "metadata": meta}
    if args.revise_of is not None:
        spec["reviseOf"] = hx.identifier(args.revise_of)
        if "arxivId" in meta:
            spec["expectedArxivId"] = hints["record_arxiv_id"] = meta.pop("arxivId")
        warnings.append("revision leaves the work's arXiv identifier unchanged; review version comments")
    hx.reject_credential_keys(meta)
    hx.screen(hx.encode(spec), token)
    if args.include_lean or args.evidence:
        extra = additional_files(repo, args, hx)
        hx.require(not files.keys() & extra.keys(), "duplicate ancillary path")
        files.update(extra)
        warnings.append("review all ancillary files; no proof, commit or paper correspondence verified")
    hx.require(sum(map(len, files.values())) <= hx.MAX_FILE, "package exceeds local ZIP budget")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name, data in sorted(files.items()):
            item = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            item.compress_type = zipfile.ZIP_DEFLATED
            item.external_attr = 0o600 << 16
            archive.writestr(item, data)
    data = buf.getvalue()
    hx.require(len(data) <= hx.MAX_FILE, "source ZIP too large")
    members = hx.check_zip(data, main, token)
    decisions = hx.answers_needed(meta)
    stage = "needs_answers"
    if not decisions["missing"] and not decisions["blocks_upload"]:
        hx.validate(meta)
        stage = "ready_for_plan" if meta["rightsConfirmed"] else "private_only"
    report = {"status": stage, "network_required": False, "metadata": meta, "main": main,
              "reviseOf": spec.get("reviseOf"), "choices": hx.choices(meta), **decisions, "suggestions": hints,
              "warnings": warnings, "members": members, "zip_sha256": hashlib.sha256(data).hexdigest()}
    if args.out:
        dest = Path(os.path.abspath(Path(args.out).expanduser()))
        hx.require(dest.resolve() == dest and not dest.is_relative_to(repo) and not os.path.lexists(dest)
                   and dest.parent.is_dir(), "choose a new directory outside the repository in an existing parent")
        with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
            stage_dir = Path(tmp) / "package"
            stage_dir.mkdir(mode=0o700)
            for name, content in [("paper.zip", data), ("hexagon.json", json.dumps(
                    spec, indent=2, ensure_ascii=False, allow_nan=False).encode() + b"\n")]:
                path = stage_dir / name
                path.write_bytes(content)
                path.chmod(0o600)
            hx.require(not os.path.lexists(dest), "destination already exists")
            stage_dir.rename(dest)
        report["package"] = str(dest)
    return report
