# SPDX-License-Identifier: GPL-3.0-or-later
"""Build the Visual and Lean views of the paper from the files saved by Verify."""

from __future__ import annotations

import argparse
import ast
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

import tex_sanitize

HERE = Path(__file__).resolve().parent
REPORT_SCHEMA = "site.report.v1"
# Keep a literal placeholder only in the citations so replacing it leaves this shared file intact.
PENDING_ARXIV = "X" * 4 + "." + "X" * 6
# The date of a version of a paper that is not on arXiv.
DATE = r"\(\d{1,2} [A-Z][a-z]+ \d{4}\)"
# The repository's own checks that need no Lean, as its Verify workflow runs them. They read lakefile.toml with
# tomllib, which Python has since 3.11.
SCRIPTS_PYTHON = (3, 11)
SCRIPTS = {"inventory": ("check_inventory.py",), "forbidden_tokens": ("check_axioms.py", "--scan"),
           "correspondence": ("gen_correspondence.py", "--check")}
STANDARD_AXIOMS = {"propext", "Classical.choice", "Quot.sound"}
# The TeX filter takes the same names in a mark.
LEAN_NAME = re.compile(r"[A-Za-z_][\w.']*")


@dataclass
class Check:
    name: str
    status: str  # pass | fail | warn | not_run
    detail: str = ""


@dataclass
class Report:
    command: str
    status: str
    checks: list[Check] = field(default_factory=list)
    actions: list[dict[str, str]] = field(default_factory=list)
    missing_values: list[str] = field(default_factory=list)
    schema_version: str = field(default_factory=lambda: REPORT_SCHEMA)


def emit(report: Report) -> None:
    print(json.dumps(asdict(report), indent=1, ensure_ascii=False))


def usage_error(command: str, detail: str) -> int:
    emit(Report(command, "usage_error", [Check("arguments", "fail", detail)]))
    return 2


def paper_root(paper: Path) -> tuple[str | None, str]:
    """The name of the paper's top-level .tex file, the same in every repository, or None and why."""
    return ("paper.tex", "") if (paper / "paper.tex").is_file() else (None, "paper/paper.tex is missing")


def numbered_kinds(repo: Path) -> tuple[str, ...]:
    """The numbered environments of the paper, as the author lists them in scripts/gen_correspondence.py; the document
    class may declare them, where nothing here can see it."""
    path = repo / "scripts/gen_correspondence.py"
    found = re.search(r"(?m)^KINDS = (\([^()]*\))", path.read_text(encoding="utf-8")) if path.is_file() else None
    return tuple(ast.literal_eval(found[1])) if found else ()


class _ReadPosition(str):
    """A file's text that remembers the furthest position the TeX filter has read, by index or by slice.

    The filter scans the text from the start and stops at its first refusal without saying where; the
    position it had reached when it stopped is the place."""

    def __new__(cls, value: str):
        text = super().__new__(cls, value)
        text.furthest = -1
        return text

    def __getitem__(self, key):
        start = key.start if isinstance(key, slice) else key
        if isinstance(start, int) and start >= 0:
            self.furthest = max(self.furthest, start)
        return super().__getitem__(key)


END_MARKER = re.compile(r"\s*%\s*lax end\s*")


def tex_refusals(tex_filter, text: str) -> tuple[list[tuple[int | None, str]], bool]:
    """Every place where the TeX filter refuses ``text``, as (line, reason), and whether
    the list is complete. Line None is the end of the file.

    The filter is not changed: it stops at its first refusal, so this layer calls it again with each refused
    line blanked. A refusal after the first can therefore be a consequence of an earlier one."""
    lines = text.split("\n")
    found: list[tuple[int | None, str]] = []
    while True:
        plain = "\n".join(lines)
        traced = _ReadPosition(plain)
        try:
            tex_filter.sanitize_tex(traced)
            return found, True
        except ValueError as error:
            reason = str(error)
        if reason == "tex-unsupported-token-encoding":
            # Refused before the scan starts, for a ^^ or a NUL anywhere in the file.
            bad = [n for n, line in enumerate(lines) if "^^" in line or "\0" in line]
            if not bad:
                found.append((None, reason))
                return found, False
            for n in bad:
                found.append((n + 1, reason))
                lines[n] = ""
            continue
        if traced.furthest < 0:
            found.append((None, reason))
            return found, False
        index = plain.count("\n", 0, traced.furthest)
        if reason == "tex-unbalanced-lax-marker" and not END_MARKER.fullmatch(lines[index]):
            # The scan reached the end with a marker that was opened above and never closed.
            found.append((None, reason))
            return found, True
        if not lines[index].strip():
            # Blanking would change nothing: the place is not where this layer thinks it is.
            found.append((index + 1, reason))
            return found, False
        found.append((index + 1, reason))
        lines[index] = ""


def tex_refusal_lines(tex_filter, name: str, text: str) -> list[str]:
    """The refusals of one file as "name:line: reason" for a report."""
    found, complete = tex_refusals(tex_filter, text)
    described = [f"{name}:{line}: {reason}" if line else f"{name}: end of file: {reason}" for line, reason in found]
    if not complete:
        described.append(f"{name}: the filter stops here; later refusals are not listed")
    return described


def comparator_config(repo: Path) -> tuple[dict | None, str]:
    """comparator.json, which names the main theorems and the axioms their proofs may use, or None and why."""
    try:
        config = json.loads((repo / "comparator.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError) as error:
        return None, f"comparator.json could not be read: {error}"
    names, axioms = (config.get(k) if isinstance(config, dict) else None for k in ("theorem_names", "permitted_axioms"))
    if not isinstance(names, list) or not names or not all(isinstance(n, str) and LEAN_NAME.fullmatch(n) for n in names):
        return None, "comparator.json names no main theorem"
    if not isinstance(axioms, list) or not all(isinstance(a, str) for a in axioms) or not set(axioms) <= STANDARD_AXIOMS:
        return None, f"comparator.json may permit only {sorted(STANDARD_AXIOMS)}"
    return config, ""




def cited_paper(repo: Path) -> str:
    """The lines under preferred-citation in CITATION.cff, which describe the paper; empty without them."""
    path = repo / "CITATION.cff"
    text = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
    block = re.search(r"(?m)^preferred-citation:[ \t]*\n((?:[ \t#].*\n?|\n)*)", text)
    return block[1] if block else ""


def arxiv_pending(repo: Path) -> bool:
    """Keep the draft citation separate from the identifier used to build website links."""
    return re.search(r"""(?m)^\s+url:\s*["']?https://arxiv\.org/abs/""" +
                     re.escape(PENDING_ARXIV) + r"""["']?\s*$""", cited_paper(repo)) is not None


def paper_identity(repo: Path) -> tuple[str, str]:
    """The title of the paper and its arXiv identifier, from preferred-citation in CITATION.cff; empty without one."""
    cited = cited_paper(repo)
    title = re.search(r"""(?m)^\s+title:\s*("(?:[^"\\]|\\.)*"|.+)""", cited)
    arxiv = re.search(r"arxiv\.org/abs/((?:[A-Za-z.-]+/)?[\d.]+)", cited)
    name = " ".join(title[1].split()) if title else ""
    if name[:1] == '"':
        try:
            name = json.loads(name)
        except ValueError:
            name = name.strip('"')
    elif name[:1] == "'":
        name = name[1:-1].replace("''", "'")
    return name, arxiv[1] if arxiv else ""


def one_line(path: Path) -> str:
    """The text of a file with single spaces, however an editor wrapped it; empty without the file."""
    return " ".join(path.read_text(encoding="utf-8", errors="replace").split()) if path.is_file() else ""


def paper_version(repo: Path) -> tuple[int, str, str]:
    """The number of the version of the paper that the repository holds, its date in paper/CHANGES.md, and what is wrong
    with this file: it has one section for each version after the first, the newest first, and each section compares its
    version with the one before. A paper with one version has no such file."""
    path = repo / "paper/CHANGES.md"
    if not path.is_file():
        return 1, "", ""
    arxiv = paper_identity(repo)[1]
    text = re.sub(r"(?ms)^(```|~~~).*?^\1|<!--.*?-->", "", path.read_text(encoding="utf-8", errors="replace"))
    sections = re.split(r"(?m)^##[ \t]+(.+)$", text)[1:]
    titles, bodies = [" ".join(title.split()) for title in sections[::2]], sections[1::2]
    named = [re.fullmatch(rf"Version (\d+)(?: {DATE}){'?' if arxiv else ''}", title) for title in titles]
    numbers = [int(found[1]) if found else 0 for found in named]
    if not numbers or numbers != list(range(len(numbers) + 1, 1, -1)):
        example = "“## Version 3” above “## Version 2”" if arxiv else (
            "“## Version 2 (3 May 2027)”, with a date because CITATION.cff has no address on arXiv")
        return 0, "", (f"paper/CHANGES.md needs one section for each version after the first, the newest first, such as "
                       f"{example}; it has " + (", ".join(f"“## {title}”" for title in titles)
                                                or "none, and a paper with only one version has no such file"))
    for number, body in zip(numbers, bodies):
        before = number - 1
        # The address of an earlier version on arXiv is known; a paper that is not there may have none.
        begins = [f"Version {number} differs from [version {before}](https://arxiv.org/abs/{arxiv}v{before})"] if arxiv else [
            f"Version {number} differs from version {before} ", f"Version {number} differs from [version {before}](https://"]
        if not " ".join(body.split()).startswith(tuple(begins)):
            return 0, "", (f"in paper/CHANGES.md, the section of version {number} does not begin with “"
                           + "” or “".join(begins) + "”")
        if wrong := sorted({int(found) for found in re.findall(r"(?m)^[-*+]\s+Version\s+(\d+):", body)} - {before, number}):
            return 0, "", f"in paper/CHANGES.md, the section of version {number} quotes version {wrong[0]}"
    if moving := [target for _, target in markdown_links("\n".join(bodies), False)[0]
                  if not re.match(r"[A-Za-z][A-Za-z0-9+.-]*:|#", target)]:
        return 0, "", f"a section of paper/CHANGES.md links to {moving[0]}, which a later version can move"
    return numbers[0], (re.search(DATE, titles[0]) or [""])[0], ""


def check_versions(repo: Path) -> Check:
    """README.md and formalization.yaml name the version of the paper that paper/CHANGES.md describes first."""
    version, date, problem = paper_version(repo)
    if problem:
        return Check("paper_version", "fail", problem)
    readme, metadata = one_line(repo / "README.md"), one_line(repo / "formalization.yaml")
    places = {"README.md": re.search(r"\bIts source, (.*?) is compiled from it\.", readme),
              "formalization.yaml": re.search(r"""\blocation: ["']paper/paper\.tex, (.*?)["'](?= \w+:|$)""", metadata)}
    said = {name: found[1] if found else "" for name, found in places.items()}
    problems = []
    for name, text in said.items():
        named = sorted({int(number) for number in re.findall(r"\bversion (\d+)\b", text)})
        if named != [version]:
            problems.append(f"{name} names " + (" and ".join(f"version {number}" for number in named) or "no version"))
    if problems:
        held = (f"the newest section of paper/CHANGES.md is version {version}" if version > 1 else
                "without paper/CHANGES.md the paper has only version 1")
        return Check("paper_version", "fail", f"{held}, but " + " and ".join(problems))
    arxiv = paper_identity(repo)[1]
    if any(PENDING_ARXIV in text for text in (readme, metadata, cited_paper(repo))):
        marker = PENDING_ARXIV
        if not (arxiv_pending(repo) and f"[arXiv:{marker}](https://arxiv.org/abs/{marker})" in readme
                and f"eprint = {{{marker}}}" in readme and f'id: "arXiv:{marker}"' in metadata):
            return Check("paper_version", "fail", "The arXiv link, BibTeX, CITATION.cff and formalization.yaml disagree")
        if version != 1 or "/abs/" in said["README.md"] or "on arXiv" in said["formalization.yaml"]:
            return Check("paper_version", "fail", "A pending identifier is only for the first draft awaiting arXiv")
        return Check("paper_version", "warn", "Version 1 awaits an arXiv identifier. Replace the placeholder before publication.")
    if not arxiv:
        dates = {name: (re.search(DATE, text) or [""])[0] for name, text in said.items()}
        if version > 1:
            dates["paper/CHANGES.md"] = date
        if "" in dates.values() or len(set(dates.values())) > 1:
            return Check("paper_version", "fail", "a paper that is not on arXiv has the date of its version in each of "
                         + ", ".join(f"{name} {given or '(no date)'}" for name, given in dates.items()))
    address = f"https://arxiv.org/abs/{arxiv}v{version}"
    if "/abs/" in said["README.md"] and f"({address})" not in said["README.md"]:
        return Check("paper_version", "fail", f"the address in README.md is not {address}, with the identifier in CITATION.cff")
    if ("/abs/" in said["README.md"]) != ("on arXiv" in said["formalization.yaml"]):
        return Check("paper_version", "fail", "only one of README.md and formalization.yaml says that arXiv has this version")
    if version > 1 and "](paper/CHANGES.md)" not in readme:
        return Check("paper_version", "fail", "README.md does not say that paper/CHANGES.md lists the changes")
    return Check("paper_version", "pass", f"version {version}")


# A link of Markdown: its text, its target, alone or in <...>, and its title. Then the definition of a name for a target.
LINK = re.compile(r"""(?<!\\)\[((?:[^\[\]]|\[[^\[\]]*\])*)\]\(\s*(?:<([^<>\n]*)>|(?!<)((?:[^()\s]|\([^()\s]*\))+))"""
                  r"""(?:\s+(?:"[^"]*"|'[^']*'))?\s*\)""")
LINK_NAME = re.compile(r"(?m)^ {0,3}\[([^\[\]]+)\]:[ \t]*<?([^\s<>]+)>?.*$")
# Not a link: a block of code, a comment, a formula, and code that shows a link.
NO_LINK = re.compile(r"(?ms)^(```|~~~).*?^\1|<!--.*?-->|\$\$.*?\$\$|\$[^$\n]+\$|(`+)(?!`)[^\n]*?(?<!`)\2(?!`)")


def markdown_links(text: str, prose: bool) -> tuple[list[tuple[str, str]], list[str]]:
    """The links of a Markdown text, as (text, target), and what a reader sees as raw brackets: a link that Markdown
    does not read, and a name without a definition. ``prose`` says that no other text of it stands in brackets."""
    body = NO_LINK.sub(lambda m: m[0] if m[2] and "](" not in m[0] else "", text)
    names = {name.lower(): target for name, target in LINK_NAME.findall(body)}
    body = LINK_NAME.sub("", body)
    found = [(m[1], m[2] or m[3] or "") for m in LINK.finditer(body)]
    rest = LINK.sub("", body)
    raw = [" ".join(piece.split()) for piece in re.findall(r"(?<!\\)\[[^\[\]]*\]\([^\n]{0,40}", rest)]
    for shown, name in re.findall(r"(?<!\\)\[([^\[\]]+)\](?:\[([^\[\]]*)\])?(?!\()", rest):
        if prose and (name or not re.match(r"[ xX]$|[!^]", shown)) and (name or shown).lower() not in names:
            raw.append(f"[{shown}]" + (f"[{name}]" if name else ""))
    return found + list(names.items()), raw


def script_checks(repo: Path) -> list[Check]:
    """The repository's own checks that need no Lean, run as its Verify workflow runs them."""
    checks = []
    for script, *options in SCRIPTS.values():
        path, name = repo / "scripts" / script, " ".join([script, *options])
        if not path.is_file():
            checks.append(Check(name, "fail", f"scripts/{script} is missing"))
            continue
        if sys.version_info < SCRIPTS_PYTHON:
            checks.append(Check(name, "not_run", "the scripts of the repository need Python 3.11 or later"))
            continue
        proc = subprocess.run([sys.executable, "-B", str(path), *options], cwd=repo, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", env={**os.environ, "PYTHONUTF8": "1"})
        said = (proc.stdout if proc.returncode == 0 else proc.stderr or proc.stdout).strip()
        checks.append(Check(name, "pass" if proc.returncode == 0 else "fail", said))
    return checks


def overall(checks: list[Check]) -> str:
    if any(c.status == "fail" for c in checks):
        return "fail"
    return "incomplete" if any(c.status == "not_run" for c in checks) else "pass"


def existing_repo(value: str) -> Path | None:
    repo = Path(value).absolute()
    return repo if repo.is_dir() else None


def unresolved(names: list[str], facts: dict[str, dict]) -> str:
    """Why some marked names have no single declaration or module in the built library; empty when all do."""
    missing = [n for n in names if facts.get(n, {}).get("kind", "missing") == "missing"]
    ambiguous = [n for n in names if facts.get(n, {}).get("kind") == "ambiguous"]
    return "; ".join(part for part in (missing and f"names that Verify did not find, or that were marked after it ran: {missing}",
                                       ambiguous and f"names of both a module and a declaration: {ambiguous}") if part)


def attach_sources(repo: Path, facts: dict[str, dict]) -> dict[str, str]:
    """Add each declaration's file path (when it is in the repository) and return the code to colour:
    ``sig:<name>`` the statement as Lean prints it, ``src:<name>`` the source lines."""
    code: dict[str, str] = {}
    keywords = {"theorem", "def", "axiom", "opaque", "inductive"}

    def visit(item: dict) -> None:
        if item.get("kind") == "module":
            for declaration in item.get("declarations", []):
                visit(declaration)
            return
        if item.get("kind") in (None, "missing", "ambiguous"):
            return
        keyword = item["kind"] if item["kind"] in keywords else ""
        code[f"sig:{item['name']}"] = f"{keyword} {item['signature']}".strip()
        module = item.get("module")
        path = repo / (module.replace(".", "/") + ".lean") if module else None
        start, end = item.get("start_line"), item.get("end_line")
        if path and path.is_file() and not path.is_symlink() and start and end:
            item["path"] = path.relative_to(repo).as_posix()
            lines = path.read_text(encoding="utf-8").split("\n")
            code[f"src:{item['name']}"] = "\n".join(lines[start - 1:end])
            if item["kind"] == "def":
                item["definition_source"] = code[f"src:{item['name']}"]

    for item in facts.values():
        visit(item)
    return code


def highlight(code: dict[str, str], node_modules: Path, work: Path, timeout: int) -> dict[str, str]:
    node = shutil.which("node")
    if node is None:
        raise ValueError("node is not on PATH; Shiki needs Node.js")
    source, target = work / "code-in.json", work / "code-out.json"
    source.write_text(json.dumps(code), encoding="utf-8")
    result = subprocess.run([node, str(HERE / "assets" / "highlight.mjs"), str(node_modules), str(source), str(target)],
                            capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    if result.returncode != 0:
        raise ValueError(f"highlight.mjs failed: {result.stderr[-1500:]}")
    return json.loads(target.read_text(encoding="utf-8"))


# What LaTeX and its tools write next to the source. A copy of paper/ for a build leaves these out, and the
# PDF of the top-level file, so that a build never reads an old .aux or ends with an old PDF; compile_tree asks
# its caller for this. A .bbl stays, since a paper may ship it instead of its .bib.
BUILD_OUTPUTS = (".aux", ".log", ".out", ".toc", ".lof", ".lot", ".loe", ".fls", ".fdb_latexmk", ".synctex",
                 ".synctex.gz", ".synctex(busy)", ".blg", ".bcf", ".brf", ".run.xml", ".xdv", ".dvi", ".idx", ".ilg",
                 ".spl")


def build_outputs(paper: Path) -> list[str]:
    """The files of paper/ a build copy leaves out, relative to paper/: build outputs, and the PDF of each
    top-level .tex file."""
    roots = {p.stem for p in paper.glob("*.tex")} if paper.is_dir() else set()
    found = []
    for path in sorted(paper.rglob("*")) if paper.is_dir() else []:
        rel = path.relative_to(paper)
        if path.is_file() and (path.name.endswith(BUILD_OUTPUTS)
                               or (len(rel.parts) == 1 and path.suffix == ".pdf" and path.stem in roots)):
            found.append(rel.as_posix())
    return found


def copy_for_build(paper: Path, target: Path) -> None:
    """Copy paper/ to target without the files build_outputs names."""
    skip = set(build_outputs(paper))
    shutil.copytree(paper, target, symlinks=False,
                    ignore=lambda directory, names: [n for n in names
                                                     if (Path(directory) / n).relative_to(paper).as_posix() in skip])


def public_paper(paper: Path, target: Path) -> list[str]:
    """Copy the paper, without build outputs, with every .tex file replaced by the TeX filter's public text;
    the refusals."""
    copy_for_build(paper, target)
    refused = []
    for tex in sorted(target.rglob("*.tex")):
        name = tex.relative_to(target).as_posix()
        try:
            text = tex.read_text(encoding="utf-8")
        except UnicodeDecodeError as error:
            refused.append(f"{name}: {error}")
            continue
        try:
            tex.write_text(tex_sanitize.sanitize_tex(text)["text"], encoding="utf-8")
        except ValueError:
            refused += tex_refusal_lines(tex_sanitize, name, text)
    return refused


def paper_authors(repo: Path) -> str:
    """The authors of the paper from preferred-citation in CITATION.cff, in order, as "Given Family" joined by commas;
    empty without them. The list at the top of the file gives those of the formalization."""
    found = re.search(r"(?m)^([ \t]+)authors:(.*(?:\n(?:\1[ \t-].*|[ \t]*(?:#.*)?$))*)", cited_paper(repo))
    names = []
    for entry in re.split(r'(?m)^\s*-\s|\{', found[2])[1:] if found else ():
        given = re.search(r'"?given-names"?\s*:\s*"?([^"\n,]+)"?', entry)
        family = re.search(r'"?family-names"?\s*:\s*"?([^"\n,]+)"?', entry)
        if family:
            names.append(f"{given.group(1).strip()} {family.group(1).strip()}" if given else family.group(1).strip())
    return ", ".join(names)


@contextlib.contextmanager
def source_date(repo: Path):
    """For the builds inside the block, the PDF's dates, \\today included, are those of the HEAD commit, so
    that builds of one commit agree: SOURCE_DATE_EPOCH, unless already set, and FORCE_SOURCE_DATE. Both are
    restored after the block. Yields the epoch, or "" when there is no commit."""
    saved = {name: os.environ.get(name) for name in ("SOURCE_DATE_EPOCH", "FORCE_SOURCE_DATE")}
    epoch = saved["SOURCE_DATE_EPOCH"] or commit_time(repo)
    if epoch:
        os.environ["SOURCE_DATE_EPOCH"], os.environ["FORCE_SOURCE_DATE"] = epoch, "1"
    try:
        yield epoch
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def commit_time(repo: Path) -> str:
    """The time of the repository's HEAD commit in seconds since the epoch, or "" without one."""
    try:
        out = subprocess.run(["git", "-C", str(repo), "log", "-1", "--format=%ct"], capture_output=True, text=True,
                             encoding="utf-8", timeout=60).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""
    return out if out.isdigit() else ""


def git_source(repo: Path) -> tuple[str, str]:
    """The repository's https address and HEAD commit, each empty when git does not give one."""
    def git(*argv: str) -> str:
        result = subprocess.run(["git", "-C", str(repo), *argv], capture_output=True, text=True, encoding="utf-8",
                                timeout=60)
        return result.stdout.strip() if result.returncode == 0 else ""
    url = git("remote", "get-url", "origin")
    match = re.fullmatch(r"(?:https://|git@)github\.com[/:]([\w.-]+/[\w.-]+?)(?:\.git)?/?", url)
    commit = git("rev-parse", "--verify", "-q", "HEAD")
    return (f"https://github.com/{match.group(1)}" if match else ""), (commit if re.fullmatch(r"[0-9a-f]{40}", commit) else "")


def other_content(repo: Path, commit: str) -> str:
    """Why the work tree is not what ``commit`` holds; empty when it is. The pages are made from the work tree, and they
    say that they show the commit."""
    def git(*argv: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", str(repo), *argv], capture_output=True, text=True, encoding="utf-8", timeout=120)
    if git("cat-file", "-e", f"{commit}^{{commit}}").returncode != 0:
        return f"the repository has no commit {commit}"
    if git("diff", "--quiet", commit, "--").returncode != 0:
        return f"the work tree differs from commit {commit}"
    if git("ls-files", "--others", "--exclude-standard").stdout.strip():
        return "the work tree has files that are not committed"
    return ""


# What the Verify workflow of the repository saves, and what its results depend on: results of an older commit
# still hold while none of these files changed.
VERIFY_FILES = ("verification.json", "axioms.txt", "facts.jsonl")
LEAN_CONTENT = ("*.lean", "lakefile.toml", "lake-manifest.json", "lean-toolchain", "comparator.json")
# The steps of Verify that every declaration rests on, with the name the site gives each.
LIBRARY_STEPS = (("lake_check", "lake check"), ("inventory", "module inventory"), ("forbidden_tokens", "source scan"),
                 ("correspondence", "correspondence"), ("axioms", "axiom audit"))
AXIOM_LINE = re.compile(r"'([^\s']+(?:'+[^\s']+)*'*)' (?:depends on axioms: \[([^\]]*)\]|does not depend on any axioms)")


def other_lean_content(repo: Path, commit: str) -> str:
    """Why results of ``commit`` say nothing about the Lean files of the work tree; empty when they do."""
    def git(*argv: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", str(repo), *argv], capture_output=True, text=True, encoding="utf-8", timeout=120)
    if git("cat-file", "-e", f"{commit}^{{commit}}").returncode != 0:
        return f"the repository has no commit {commit}"
    if git("diff", "--quiet", commit, "--", *LEAN_CONTENT).returncode != 0:
        return f"the Lean files, the pins or comparator.json have changed since commit {commit}"
    if git("ls-files", "--others", "--exclude-standard", "--", "*.lean").stdout.strip():
        return "the work tree has Lean files that are not committed"
    return ""


def verify_results(repo: Path, directory: Path, names: list[str], scripts: list[Check]) -> tuple[dict, dict]:
    """The files that Verify saved, as the record the pages show and the facts of the Lean names. ValueError when
    one cannot be read or they belong to other Lean content.

    Verify records one outcome for each step: success, failure, or that it did not run. A step's outcome holds for
    every name it covers; the comparator covers the theorems of comparator.json. The steps that need no Lean also
    read paper/ and scripts/, which may have changed since that run. Keep their results on this work
    tree in a separate list, in the order of SCRIPTS."""
    texts = {}
    for name in VERIFY_FILES:
        try:
            texts[name] = (directory / name).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            hint = "; Verify saves it only when lake check passes" if name != "verification.json" else ""
            raise ValueError(f"{name} could not be read: {error}{hint}") from error
    try:
        record = json.loads(texts["verification.json"])
        facts = {item["name"]: item for item in
                 (json.loads(line) for line in texts["facts.jsonl"].split("\n") if line.startswith("{"))}
    except (ValueError, KeyError, TypeError) as error:
        raise ValueError(f"the results of Verify are not in its format: {error}") from error
    steps, commit = (record.get(k) if isinstance(record, dict) else None for k in ("steps", "commit"))
    if not isinstance(steps, dict) or not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("verification.json has no steps or no commit")
    reruns = [{"check": dict(LIBRARY_STEPS)[step],
               "result": {"pass": "passed", "fail": "failed"}.get(check.status, "not run")}
              for step, check in zip(SCRIPTS, scripts)]
    other = other_lean_content(repo, commit)
    if other:
        raise ValueError(other)
    config, why = comparator_config(repo)
    if config is None:
        raise ValueError(why)

    def result(step: str, passed: str = "passed") -> str:
        return {"success": passed, "failure": "failed"}.get(str(steps.get(step)), "not run")

    printed = {m[1]: [a.strip() for a in m[2].split(",")] if m[2] else [] for m in AXIOM_LINE.finditer(texts["axioms.txt"])}
    entries = {}
    for name in dict.fromkeys([*config["theorem_names"], *names]):
        checks = [{"check": shown, "result": result(step)} for step, shown in LIBRARY_STEPS]
        if name in config["theorem_names"]:
            checks.append({"check": "comparator", "result": result("comparator", "accepted")})
        entries[name] = {"lean_name": name, "checks": checks, **({"axioms": printed[name]} if name in printed else {})}
    # Older downloads kept the run number in a separate file.
    run = directory / "run-id"
    number = record.get("run_id")
    if number is None:
        number = run.read_text(encoding="utf-8").strip() if run.is_file() else ""
    source = {"workflow": "Verify", "commit": commit, "run_id": str(number) if re.fullmatch(r"[0-9]+", str(number)) else ""}
    if "run_id" in record:
        attempt = record.get("run_attempt")
        if not source["run_id"] or not re.fullmatch(r"[0-9]+", str(attempt)):
            raise ValueError("verification.json has an invalid run number or attempt")
        source["run_attempt"] = str(attempt)
        # Report Verify's actual outcomes even when local scripts were re-run successfully.
        recorded = record["steps"]
        required = ("checkout", "cleanup", "sandbox", "lean", "lake_check", "comparator", "axioms", "facts", *SCRIPTS)
        passed = all(recorded.get(step) == "success" for step in required)
        if "failure" in recorded.values():
            source["status"] = "failed"
        else:
            source["status"] = "passed" if passed else "incomplete"
    main = set(config["theorem_names"])
    return {"sources": [source], "reruns": reruns, "theorems": [e for n, e in entries.items() if n in main],
            "declarations": [e for n, e in entries.items() if n not in main]}, facts


def cmd_preview(args: argparse.Namespace) -> int:
    repo = existing_repo(args.repo)
    if repo is None:
        return usage_error("preview", f"{args.repo} is not a directory")
    out = Path(args.out).absolute()
    if out.exists() or out.is_symlink():
        return usage_error("preview", f"{out} exists; give a new directory")
    work_dir = Path(args.work).absolute() if args.work else None
    if work_dir is not None and (work_dir.is_symlink() or (work_dir.exists() and (not work_dir.is_dir()
                                                                                    or any(work_dir.iterdir())))):
        return usage_error("preview", f"{work_dir} exists and is not an empty directory; give a new or empty one")
    reference = Path(args.reference_pdf).absolute() if args.reference_pdf else None
    if reference is not None and not reference.is_file():
        return usage_error("preview", f"{reference} is not a file; give the reference PDF of the paper")
    if args.commit and not re.fullmatch(r"[0-9a-f]{40}", args.commit):
        return usage_error("preview", "--commit must be a full commit: 40 hexadecimal characters")
    node_modules, results = Path(args.node_modules), Path(args.results)
    if not results.is_dir():
        return usage_error("preview", f"{results} is not a directory; give the files that the Verify workflow saved")
    if not all((node_modules / name).is_dir() for name in ("shiki", "pdfjs-dist", "katex")):
        return usage_error("preview", f"{node_modules} lacks shiki, pdfjs-dist or katex")
    pandoc, dot = shutil.which("pandoc"), shutil.which("dot")
    if pandoc is None:
        return usage_error("preview", "pandoc is not on PATH; the visual view converts LaTeX with it")
    if dot is None:
        return usage_error("preview", "Graphviz (dot) is not on PATH; the visual view draws its map with it")
    config, why = comparator_config(repo)
    problems = [] if config else [why]
    title, arxiv_id = paper_identity(repo)
    if not title:
        problems.append("CITATION.cff gives no title of the paper under preferred-citation")
    if (versions := check_versions(repo)).status == "fail":
        problems.append(versions.detail)
    if problems:
        return usage_error("preview", "; ".join(problems))
    url, head = git_source(repo)
    commit = args.commit or head
    uncommitted = other_content(repo, commit) if commit else ""
    if args.commit and uncommitted:
        return usage_error("preview", f"--commit: {uncommitted}")
    scripts = script_checks(repo)
    if overall(scripts) != "pass":
        emit(Report("preview", overall(scripts), scripts))
        return 1
    try:
        verify_results(repo, results, [], scripts)  # before the long builds; read again below with the marked names
    except ValueError as error:
        emit(Report("preview", "fail", [*scripts, Check("verify_results", "fail", str(error))]))
        return 1
    import site_build
    import site_lean
    import site_visual
    from tex_compile import compile_tree
    paper = repo / "paper"
    root, why = paper_root(paper)
    if root is None:
        return usage_error("preview", why)
    roots = [root]
    checks = [*scripts]
    if commit:
        checks.append(Check("source_commit", "warn" if uncommitted else "pass",
                            f"{uncommitted}, so the pages name no commit" if uncommitted else commit))
    with tempfile.TemporaryDirectory(prefix="paper-site-") as scratch, source_date(repo) as epoch:
        work = work_dir or Path(scratch)
        work.mkdir(parents=True, exist_ok=True)
        checks.append(Check("build_date", "pass" if epoch else "warn",
                            f"SOURCE_DATE_EPOCH={epoch}" if epoch else "no commit: the PDF carries the time of the build"))
        left_out = [name for name in build_outputs(paper) if not name.endswith(".pdf")]
        if left_out:
            checks.append(Check("build_outputs", "warn", "left out of the builds: " + ", ".join(left_out)))
        refused = public_paper(paper, work / "public")
        checks.append(Check("tex_filter", "fail" if refused else "pass", "; ".join(refused) or "every file accepted"))
        if refused:
            emit(Report("preview", "fail", checks))
            return 1
        try:
            positions = site_lean.mark_positions(work / "public", roots[0], work / "positions", compile_tree)
            copy_for_build(paper, work / "author")
            author = compile_tree(str(work / "author"), roots[0])
            if author.returncode != 0 or not author.pdf_path:
                raise ValueError(f"the author's build failed: {author.latex_output[-1500:]}")
            fatal, said = site_lean.compile_problems(author.warnings)
            if fatal:
                raise ValueError(f"the author's build: {'; '.join(fatal)}")
            differing = site_lean.differing_pages(Path(positions["pdf"]), Path(author.pdf_path), work)
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            checks.append(Check("positions", "fail", str(error)))
            emit(Report("preview", "fail", checks))
            return 1
        unlike, not_compared = None, ""
        if reference is not None:
            try:
                unlike = site_lean.differing_pages(Path(positions["pdf"]), reference, work)
            except (ValueError, OSError, subprocess.SubprocessError) as error:
                not_compared = f"{reference.name} could not be compared: {error}"
        unplaced = site_lean.unplaced_marks(positions)
        checks.append(Check("positions", "fail" if unplaced else "pass",
                            "marked passages that fit no words of the page: " + "; ".join(unplaced) if unplaced else
                            f"{len(positions['marks'])} marked passages on {positions['pages']} pages"))
        notes = positions["compile_notes"] + [w for w in said if w not in positions["compile_notes"]]
        if notes:
            checks.append(Check("compile_notes", "warn", "; ".join(notes)))
        checks.append(Check("marks_change_nothing", "fail" if positions["differing_pages"] else "pass",
                            f"pages that differ with marks: {positions['differing_pages'] or 'none'}"))
        checks.append(Check("public_matches_author", "fail" if differing else "pass",
                            f"pages of the public build that differ from the author's: {differing or 'none'}"))
        if reference is not None:
            checks.append(Check("reference_pdf", "fail" if unlike or not_compared else "pass", not_compared or
                                f"pages of the public build that differ from {reference.name}: {unlike or 'none'}"))
        try:
            found = site_visual.extract(work / "public", roots[0], numbered_kinds(repo))
        except (ValueError, OSError, UnicodeDecodeError) as error:
            checks.append(Check("numbered_results", "fail", str(error)))
            emit(Report("preview", "fail", checks))
            return 1
        if found["problems"]:
            checks.append(Check("numbered_results", "fail", "; ".join(found["problems"])))
            emit(Report("preview", "fail", checks))
            return 1
        checks.append(Check("numbered_results", "warn" if found["notes"] else "pass",
                            "; ".join([f"{len(found['items'])} numbered results", *found["notes"]])))
        plain = work / "positions" / "plain"
        bbl = plain / (roots[0][:-4] + ".bbl")
        aux = site_visual.read_aux((plain / (roots[0][:-4] + ".aux")).read_text(encoding="utf-8", errors="replace"),
                                   bbl.read_text(encoding="utf-8", errors="replace") if bbl.is_file() else "")
        try:
            aux["pdf_pages"] = site_visual.pdf_pages(aux, Path(positions["pdf"]), args.timeout)
        except (OSError, subprocess.SubprocessError) as error:
            checks.append(Check("visual_numbers", "fail", f"the pages of the labels could not be read from the "
                                                          f"PDF: {error}"))
            emit(Report("preview", "fail", checks))
            return 1
        unnumbered = [item.label for item in found["items"] if item.label and item.label not in aux["labels"]]
        sections = (len(found["section_titles"]), len(aux["sections"]))
        aux_problems, aux_notes = site_visual.aux_mismatches(found, aux)
        unanchored = [item.label for item in found["items"] if item.label and item.label not in aux["pdf_pages"]]
        if unanchored:
            aux_notes.append("results with no anchor in the PDF, so their pages link to no page: "
                             + ", ".join(unanchored[:10]))
        if unnumbered or sections[0] != sections[1] or aux_problems:
            checks.append(Check("visual_numbers", "fail",
                                "; ".join([f"labels missing from the .aux file: {unnumbered}; sections in the source "
                                           f"and in the .aux file: {sections[0]} and {sections[1]}", *aux_problems])))
            emit(Report("preview", "fail", checks))
            return 1
        checks.append(Check("visual_numbers", "warn" if aux_notes else "pass",
                            "; ".join([f"numbers and pages of {len(found['items'])} results and {sections[0]} "
                                       "sections read from the .aux file", *aux_notes])))
        try:
            done, failed = site_visual.convert(found, aux, found["macros"], pandoc, node_modules, work, args.timeout)
        except (ValueError, OSError, KeyError, subprocess.SubprocessError) as error:
            checks.append(Check("visual_conversion", "fail", str(error)))
            emit(Report("preview", "fail", checks))
            return 1
        checks.append(Check("visual_conversion", "warn" if failed else "pass",
                            "shown as LaTeX source: " + "; ".join(f"{k} ({v})" for k, v in sorted(failed.items()))
                            if failed else f"{len(done)} fragments converted"))
        arrows = site_visual.uses(found)
        try:
            svg = site_visual.graph_svg(site_visual.graph_dot(found, aux, done, arrows), dot, args.timeout)
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            checks.append(Check("visual_graph", "fail", str(error)))
            emit(Report("preview", "fail", checks))
            return 1
        checks.append(Check("visual_graph", "pass", f"{len(arrows)} arrows taken from \\ref commands, not checked"))
        names = sorted({m["name"] for m in positions["marks"]} | set(config["theorem_names"]))
        try:
            verification, facts = verify_results(repo, results, names, scripts)
            code = highlight(attach_sources(repo, facts), node_modules, work, args.timeout)
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            checks.append(Check("lean_facts", "fail", str(error)))
            emit(Report("preview", "fail", checks))
            return 1
        problem = unresolved(names, facts)
        checks.append(Check("lean_facts", "fail" if problem else "pass", problem or f"{len(names)} names found"))
        meta = {"title": title, "arxiv_id": arxiv_id, "version": paper_version(repo)[0], "authors": paper_authors(repo),
                "repository_url": args.repository_url or url, "commit": "" if uncommitted else commit,
                "built": site_build.built_now()}
        changes = ""
        if (paper / "CHANGES.md").is_file():
            try:
                changes = site_visual.changes_html((paper / "CHANGES.md").read_text(encoding="utf-8"),
                                                   f"{roots[0][:-4]}.pdf", meta, pandoc, node_modules, work, args.timeout)
            except (ValueError, OSError, subprocess.SubprocessError) as error:
                checks.append(Check("changes", "fail", f"paper/CHANGES.md: {error}"))
                emit(Report("preview", "fail", checks))
                return 1
            checks.append(Check("changes", "pass", "the site has a page of paper/CHANGES.md"))
        written = site_build.write_site(out, positions=positions, pdf=Path(positions["pdf"]), infos=facts, code=code,
                                        meta=meta, verification=verification,
                                        pdfjs=node_modules / "pdfjs-dist", results=len(found["items"]),
                                        changes=changes)
        written += site_visual.write_pages(out, found=found, aux=aux, done=done, failed=failed,
                                           marks=positions["marks"], meta=meta, verification=verification,
                                           svg=svg, arrows=arrows)
        checks.append(Check("site", "pass", f"{len(written)} files in {out}"))
        changed = site_visual.fragments_on_pages(out, found, done)
        checks.append(Check("visual_fragments", "fail" if changed else "pass", "; ".join(changed) if changed else
                            "every converted statement, proof and title is on its page as converted"))
        mismatches = site_visual.pages_against_records(out, work / "public", roots[0], numbered_kinds(repo), facts,
                                                       verification)
        more = f"; and {len(mismatches) - 20} more" if len(mismatches) > 20 else ""
        checks.append(Check("pages_match_records", "fail" if mismatches else "pass",
                            "; ".join(mismatches[:20]) + more if mismatches else
                            "badges, check results, quoted TeX and Lean statements agree with the records"))
        listing = site_build.third_party_problems(out, node_modules)
        checks.append(Check("third_party", "fail" if listing else "pass", "; ".join(listing) if listing else
                            f"{site_build.THIRD_PARTY} lists every published third-party file and the locked pdf.js"))
        broken = site_build.link_problems(out, meta["repository_url"])
        more = f"; and {len(broken) - 20} more" if len(broken) > 20 else ""
        checks.append(Check("links", "fail" if broken else "pass", "; ".join(broken[:20]) + more if broken else
                            "every link inside the site resolves, and every link to the source names a full commit"))
    status = overall(checks)
    emit(Report("preview", status, checks))
    return 0 if status != "fail" else 1


def cmd_interactions(args: argparse.Namespace) -> int:
    site = existing_repo(args.site)
    if site is None or not (site / "lean" / "index.html").is_file():
        return usage_error("interactions", f"{args.site} is not a site that preview built")
    browser = shutil.which(args.browser) if args.browser else None
    if browser is None:
        return usage_error("interactions", f"{args.browser} is not a browser on this machine")
    import site_interactions
    try:
        checks = [Check(*result) for result in site_interactions.check(site, browser)]
    except site_interactions.BrowserUnavailable as error:
        checks = [Check("browser", "not_run", str(error))]
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        checks = [Check("browser", "fail", f"the browser could not be driven: {error}")]
    status = overall(checks)
    emit(Report("interactions", status, checks))
    return 0 if status == "pass" else 1


def site_commands(sub) -> None:
    preview = sub.add_parser("preview", help="build the site into a new directory")
    preview.add_argument("--repo", required=True)
    preview.add_argument("--out", required=True, help="a directory that does not exist yet")
    preview.add_argument("--results", required=True,
                         help="the files that the Verify workflow saved: " + ", ".join(VERIFY_FILES))
    preview.add_argument("--node-modules", required=True,
                         help="node_modules installed from site/package-lock.json")
    preview.add_argument("--repository-url", default="", help="https address of the repository; default: git origin")
    preview.add_argument("--commit", default="", help="the commit the pages describe, which must hold the files of the "
                                                      "work tree; default: git HEAD, or none while the work tree differs")
    preview.add_argument("--work", help="keep the intermediate files in this directory")
    preview.add_argument("--reference-pdf", help="the author's PDF of the paper, built from the same source with the "
                                                 "same TeX installation, to compare the public build with, page by "
                                                 "page; a PDF built elsewhere, such as arXiv's, which also stamps "
                                                 "page 1, differs at least on page 1")
    preview.add_argument("--timeout", type=int, default=1800, help="seconds for each Node step")
    interactions = sub.add_parser("interactions", help="try a built site in a headless Chromium")
    interactions.add_argument("--site", required=True, help="the directory preview wrote")
    interactions.add_argument("--browser", required=True, help="Chromium or Chrome: a path or a name on PATH")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    site_commands(parser.add_subparsers(dest="command", required=True))
    args = parser.parse_args()
    return {"preview": cmd_preview, "interactions": cmd_interactions}[args.command](args)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
