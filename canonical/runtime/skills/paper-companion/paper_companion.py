"""Runtime helper of the paper-companion lane.

The lane builds a companion repository for a mathematics paper: the paper, an
ordinary Lean project and a workflow that checks the Lean and then builds a
two-part website. The repository holds its own copy of the builder in site/.
It checks the Lean code with Lean's own `lake check` and `lake comparator` and the scripts in its
scripts/ directory; no command here runs Lean or judges a proof. The commands:

- ``init``: plan, then with ``--apply`` add, the template files that a paper
  repository lacks. Existing files are never overwritten.
- ``check``: the checks that need no Lean: the files that the template requires and
  no others, the text of the template and what it leaves to the author, the main
  theorems and the links in the texts, the TeX filter of the lax-formalization lane,
  unchanged, the marks and the numbered results of the paper, and the repository's own
  scripts.
- ``ready``: the checklist before publication. It reports ``ready`` only when
  every item passes; items this version cannot check are ``not_run``.
- ``preview``: build the site into a new directory, after the repository's own
  scripts have passed, from the files that its Verify workflow saved: the paper
  filtered and compiled with the same code as the GitHub job,
  the positions of its marked passages (site_lean.py), Shiki-coloured code
  (site/assets/highlight.mjs) and the pages (site_build.py, site_visual.py).
- ``interactions``: try a built site in a headless Chromium.

Every command prints one JSON object, except when argparse refuses its arguments,
which exits 2 with a message only, and when an error no check foresaw stops it with
a Python traceback and exit 1. Exit codes: 0 when nothing failed (for ``ready``
and ``interactions``, when every item passed, so an item that did not run also
exits 1), 1 otherwise, 2 for a usage error.
"""

from __future__ import annotations

import argparse
import ast
import importlib.util
import json
import os
import posixpath
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote

HERE = Path(__file__).resolve().parent
TEMPLATE_DIR = HERE / "companion-template"
LAX_TEX_FILTER = HERE.parent / "lax-formalization" / "tex_sanitize.py"

# The installed tools and the GitHub workflow use the same site builder.
SITE_DIR = TEMPLATE_DIR / "site"
sys.path.insert(0, str(SITE_DIR))
import build_site
from build_site import (
    Check, Report, build_outputs, check_versions, cmd_interactions, cmd_preview, comparator_config,
    emit, existing_repo, markdown_links, numbered_kinds, overall, paper_identity, paper_root, public_paper,
    script_checks, tex_refusal_lines, usage_error,
)

build_site.REPORT_SCHEMA = "paper-companion.report.v1"

# Template values. `init` fills `{{NAME}}` in file text and a `__NAME__` path segment.
VALUE_RULES = {
    "PAPER_TITLE": (r"[^\x00-\x1f\x7f]+", "one line of plain text, without TeX"),
    "AUTHORS": (r"[^\x00-\x1f\x7f]+", "one line of text"),
    "ARXIV_ID": (r"none|pending|\d{4}\.\d{4,5}|[a-z-]+(\.[A-Z]{2})?/\d{7}",
                 "an unversioned arXiv identifier, pending while awaiting one, or none for a paper without arXiv"),
    "REPOSITORY": (r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+", "the GitHub repository, as owner/name"),
    "LEAN_PACKAGE": (r"[A-Z][A-Za-z0-9_]*", "a Lean library name such as MyPaper"),
    "LEAN_TOOLCHAIN": (r"leanprover/lean4:v\d+\.\d+\.\d+", "an official Lean release such as leanprover/lean4:v4.37.0"),
    "MAIN_THEOREM": (r"[A-Za-z_][\w']*(\.[^\W\d][\w']*)+", "the full Lean name of the main theorem"),
    "MAIN_MODULE": (r"[A-Za-z_]\w*(\.[^\W\d]\w*)*", "the Lean module that declares every main theorem"),
    "MATHLIB_REV": (r"[0-9a-f]{40}", "a full Mathlib commit"),
    "PAPER_LICENSE": (r"none|CC0-1\.0|CC-BY(-NC)?(-ND|-SA)?-\d\.\d",
                      "the SPDX identifier of a Creative Commons licence, such as CC-BY-SA-4.0, or none when the authors "
                      "give the paper no public licence, as with arXiv's own licence"),
}
# Values that `init` derives, and the one that each comes from.
DERIVED_VALUES = {"WEBSITE": "REPOSITORY", "MAIN_FILE": "MAIN_MODULE", "LEAN_VERSION": "LEAN_TOOLCHAIN",
                  "PAPER_LICENSE_LINK": "PAPER_LICENSE"}
PLACEHOLDER = re.compile(r"(?<!\$)\{\{([A-Z][A-Z0-9_]*)\}\}")
PATH_PLACEHOLDER = re.compile(r"__([A-Z][A-Z0-9_]*)__")
# Values in these files sit inside double-quoted strings and are escaped as JSON strings.
QUOTED_SUFFIXES = {".json", ".cff", ".toml", ".yml", ".yaml"}

# What a repository holds besides the files of the template; the page numbers of CORRESPONDENCE.md are those of the PDF.
REQUIRED_FILES = ("lake-manifest.json", "paper/paper.tex", "paper/paper.pdf")
# A file of the template that a repository holds only from version 2 of its paper on.
OPTIONAL_FILES = {"paper/CHANGES.md"}
# These files of the template are the project's own, so their text may differ from it.
OWN_FILES = ("lakefile.toml", "lean-toolchain", "comparator.json", "Meta/AxiomsAudit.lean",
             "scripts/expected_paper_labels.tsv")
# These files mark what the author fills in as <...> too, the others only with a comment that begins with "fill:".
ANGLE_FILES = ("CITATION.cff", "formalization.yaml", "paper/CHANGES.md")
ANGLE = re.compile(r"<[^<>!\n][^<>\n]*>")
FILL = re.compile(r"(?:<!--|--|#)\s*fill:")
# The N of a version that a quoted text of the template leaves open.
OPEN_VERSION = re.compile(r"\b[Vv]ersion\s+N\b|/abs/[^\s()]*vN\)")
VALUE = re.compile(r"\{\{(?:" + "|".join([*VALUE_RULES, *DERIVED_VALUES]) + r")\}\}")
# Where a repository has its own text: a comment to fill, a value, and the settings of a script.
GAP = re.compile(r"<!--\s*fill:.*?-->|^[ \t]*(#|--)[ \t]*fill:[^\n]*(?:\n[ \t]*\1[^\n]*)*|\{\{[A-Z][A-Z0-9_]*\}\}"
                 r"|(?<=the rest of this file is the same\.\n).*?(?=# End of the settings\.)", re.M | re.S)
# In these files white space has a meaning, so it is compared too.
EXACT_SUFFIXES = {".py", ".yml"}
TOOLCHAIN = re.compile(r"leanprover/lean4:v\d+\.\d+\.\d+")
# What `ready` cannot judge in this version, and how to look at it by hand.
BY_HAND = {
    "verify_results": "Verify has finished on GitHub for this commit, or for one with the same Lean files, pins and "
                      "comparator.json, and every step in its verification.json succeeded",
    "credits": "README.md and NOTICE.md name the source of every idea, text and file that comes from elsewhere",
    "arxiv_version": "where README.md says that arXiv has this version, its address opens it, and the two PDFs differ "
                     "only in the stamp on the first page",
    "statements_approved": "the user has compared each statement in Challenge.lean with the paper and approved it, "
                           "with the differences that CORRESPONDENCE.md records",
    "readme_matches_correspondence": "README.md, CORRESPONDENCE.md and formalization.yaml give the same results, "
                                     "premises and differences, and every Lean name in them exists",
    "metadata": "CITATION.cff and formalization.yaml are valid YAML, and the user has confirmed the authors, the "
                "citation, the review status and the statement on the use of AI",
    "made_for_readers": "a reader who has only the paper and this folder can say what every file is for, those in "
                        "paper/ included, and no text or comment speaks of plans, of how the work was done or of the "
                        "tools that made it, except the statement on the use of AI",
    "no_private_dependencies": "every commit in lake-manifest.json is public, and no dependency is a local path",
    "no_planted_errors": "no error that was planted to try a script or a reviewer is left",
    "no_copy_review": "the licence of everything copied from elsewhere allows the copy, and its text is in the repository",
    "privacy_review_list": "the user has approved the list of what becomes public",
}


def template_files() -> list[Path]:
    """Files of the finished template, including the npm manifest generated from the lock file."""
    files = [SITE_DIR / "package.json"]
    for directory, dirs, names in os.walk(TEMPLATE_DIR):
        dirs[:] = [name for name in dirs if name not in ("__pycache__", "node_modules")]
        files.extend(Path(directory) / name for name in names)
    return sorted(files, key=lambda path: path.relative_to(TEMPLATE_DIR).as_posix())


def template_text(src: Path) -> str:
    if src != SITE_DIR / "package.json":
        return src.read_text(encoding="utf-8")
    # The runtime contains no active npm package. Only init writes one in the paper repository.
    lock = json.loads((SITE_DIR / "package-lock.json").read_text(encoding="utf-8"))
    root = lock["packages"][""]
    package = {"name": root["name"], "private": True, "version": root["version"], "dependencies": root["dependencies"]}
    return json.dumps(package, indent=2) + "\n"


def fill_text(text: str, values: dict[str, str], quoted: bool) -> str:
    if values.get("ARXIV_ID") == "pending":
        values = {**values, "ARXIV_ID": build_site.PENDING_ARXIV}
    elif values.get("ARXIV_ID") == "none":
        # What names an arXiv version goes: the link after the authors, and each line with the identifier. A comment
        # of the template may name it too; it leaves the choice to the author.
        text = re.sub(r" \(\[arXiv:[^()]*\]\([^()]*\)\)", "", text)
        text = "".join(line for line in text.splitlines(keepends=True)
                       if not re.search(r"\{\{ARXIV_ID\}\}|^  (?:archivePrefix|primaryClass) ",
                                        re.sub(r"<!--.*?-->", "", line)))
        values = {**values, "ARXIV_ID": ""}

    def value(m: re.Match[str]) -> str:
        v = values.get(m.group(1))
        if not v:
            return m.group(0)
        return json.dumps(v, ensure_ascii=False)[1:-1] if quoted else v
    return PLACEHOLDER.sub(value, text)


def fill_path(rel: Path, values: dict[str, str]) -> Path:
    return Path(*(PATH_PLACEHOLDER.sub(lambda m: values.get(m.group(1)) or m.group(0), part) for part in rel.parts))


def placeholders_of(src: Path) -> set[str]:
    names = set(PLACEHOLDER.findall(template_text(src)))
    rel = src.relative_to(TEMPLATE_DIR)
    return names | {n for part in rel.parts for n in PATH_PLACEHOLDER.findall(part)}


def unsafe_target(repo: Path, target: Path) -> bool:
    """A target is unsafe when an existing component between the repository and it is a symlink."""
    current = repo
    for part in target.relative_to(repo).parts[:-1]:
        current = current / part
        if current.is_symlink() or (current.exists() and not current.is_dir()):
            return True
    return False


def read_results(repo: Path, work: Path):
    """The numbered results of the filtered paper, as the visual view reads them: (found, "") or (None, reason)."""
    root, why = paper_root(repo / "paper")
    if root is None:
        return None, why
    refused = public_paper(repo / "paper", work)
    if refused:
        return None, "the TeX filter refused: " + "; ".join(refused)
    import site_visual
    try:
        found = site_visual.extract(work, root, numbered_kinds(repo))
    except (ValueError, OSError, UnicodeDecodeError) as error:
        return None, str(error)
    return found, ""


def derived_values(given: dict[str, str]) -> dict[str, str]:
    """The values that follow from the given ones; empty where those are missing."""
    owner, _, name = given["REPOSITORY"].partition("/")
    module, licence = given["MAIN_MODULE"], given["PAPER_LICENSE"]
    cc = re.fullmatch(r"CC-(BY(?:-NC)?(?:-ND|-SA)?)-(\d\.\d)", licence)
    link = (f"[CC {cc[1]} {cc[2]}](https://creativecommons.org/licenses/{cc[1].lower()}/{cc[2]}/)" if cc else
            "[CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/)" if licence == "CC0-1.0" else licence)
    return {"WEBSITE": f"https://{owner}.github.io/{name}/" if name else "",
            "MAIN_FILE": module.replace(".", "/") + ".lean" if module else "",
            "LEAN_VERSION": given["LEAN_TOOLCHAIN"].partition(":v")[2], "PAPER_LICENSE_LINK": link}


def cmd_init(args: argparse.Namespace) -> int:
    repo = Path(args.repo).absolute()
    if repo.is_symlink() or (repo.exists() and not repo.is_dir()):
        return usage_error("init", f"{repo} is not a directory")
    values = {"PAPER_TITLE": args.paper_title, "AUTHORS": args.authors, "ARXIV_ID": args.arxiv_id,
              "REPOSITORY": args.repository, "LEAN_PACKAGE": args.lean_package,
              "LEAN_TOOLCHAIN": args.lean_toolchain,
              "MATHLIB_REV": args.mathlib_rev, "PAPER_LICENSE": args.paper_license,
              "MAIN_THEOREM": args.main_theorem, "MAIN_MODULE": args.main_module}
    for name, value in values.items():
        pattern, meaning = VALUE_RULES[name]
        if value and not re.fullmatch(pattern, value):
            return usage_error("init", f"{name} must be {meaning}")
    values |= derived_values(values)
    actions, plan = [], []
    for src in template_files():
        rel = fill_path(src.relative_to(TEMPLATE_DIR), values)
        target = repo / rel
        if target.exists() or target.is_symlink():
            actions.append({"path": rel.as_posix(), "action": "keep", "reason": "exists; never overwritten"})
        elif unsafe_target(repo, target):
            actions.append({"path": rel.as_posix(), "action": "refuse", "reason": "a parent is a symlink or a file"})
        else:
            actions.append({"path": rel.as_posix(), "action": "add" if args.apply else "would_add"})
            plan.append((src, target))
    missing = sorted({DERIVED_VALUES.get(n, n) for src, _ in plan for n in placeholders_of(src) if not values.get(n)})
    refused = [a["path"] for a in actions if a["action"] == "refuse"]
    if args.apply and (missing or refused):
        for a in actions:
            if a["action"] == "add":
                a["action"] = "not_written"
        checks = [Check("values", "fail" if missing else "pass", "no value for " + ", ".join(missing) if missing else "all given"),
                  Check("paths", "fail" if refused else "pass", ", ".join(refused) or "all safe")]
        emit(Report("init", "refused", checks, actions, missing))
        return 1
    if args.apply:
        for src, target in plan:
            target.parent.mkdir(parents=True, exist_ok=True)
            text = template_text(src)
            if not src.is_relative_to(SITE_DIR):
                text = fill_text(text, values, src.suffix in QUOTED_SUFFIXES)
            with open(target, "x", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
    emit(Report("init", "applied" if args.apply else "planned", [], actions, missing))
    return 0


def load_module(path: Path, name: str):
    """Another lane's runtime file as a module, or None when it is not installed."""
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    # Registered first: a dataclass in the module looks its module up while it is created.
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def load_tex_filter():
    return load_module(LAX_TEX_FILTER, "_paper_companion_lax_tex_filter")


def check_tex(paper: Path) -> Check:
    sources = sorted(p for p in paper.rglob("*.tex") if p.is_file()) if paper.is_dir() else []
    if not sources:
        return Check("tex_filter", "fail", "no .tex file in paper/")
    tex_filter = load_tex_filter()
    if tex_filter is None:
        return Check("tex_filter", "not_run", "the lax-formalization runtime (tex_sanitize.py) is not installed")
    refused = []
    for tex in sources:
        name = tex.relative_to(paper).as_posix()
        try:
            refused += tex_refusal_lines(tex_filter, name, tex.read_text(encoding="utf-8"))
        except UnicodeDecodeError as error:
            refused.append(f"{name}: {error}")
    if refused:
        return Check("tex_filter", "fail", "; ".join(refused))
    return Check("tex_filter", "pass", f"{len(sources)} files accepted by the lax-formalization TeX filter")


GENERATED_INDEX = "<!-- generated by scripts/gen_correspondence.py: begin -->"


def check_results(repo: Path) -> Check:
    """Whether the website can read the numbered results of the paper."""
    if load_tex_filter() is None:
        return Check("numbered_results", "not_run", "the lax-formalization runtime (tex_sanitize.py) is not installed")
    with tempfile.TemporaryDirectory(prefix="paper-companion-") as scratch:
        found, why = read_results(repo, Path(scratch) / "public")
    if found is None or found["problems"]:
        return Check("numbered_results", "fail", why or "; ".join(found["problems"]))
    return Check("numbered_results", "warn" if found["notes"] else "pass",
                 "; ".join([f"{len(found['items'])} numbered results", *found["notes"]]))


def check_marks(repo: Path) -> Check:
    """Whether the website can place the marks: it takes none in display mathematics, verbatim text or a box, and no
    layout of two columns, which this check sees only where paper.tex asks for it."""
    import site_lean
    problems, columns = [], False
    for tex in sorted((repo / "paper").rglob("*.tex")):
        text = tex.read_text(encoding="utf-8", errors="replace")
        columns = columns or bool(re.search(r"(?m)^[^%\n]*(?:\\documentclass\s*\[[^\]]*\btwocolumn\b|\\twocolumn\b)", text))
        try:
            site_lean.mark_source(text, tex.relative_to(repo).as_posix(), 1)
        except ValueError as error:
            problems.append(str(error))
    if problems:
        return Check("marks", "fail", "; ".join(problems))
    return Check("marks", "warn" if columns else "pass", "no website can be built for a layout of two columns" if columns
                 else "each mark stands where the website can place it")


def check_places(repo: Path) -> Check:
    """What the template leaves to the author: every line of a "fill:" comment, <...> in ANGLE_FILES, {{NAME}}, and the N
    of a version, also where an editor wrapped it. A line with a byte that is not UTF-8 is listed too."""
    left = []
    for src in template_files():
        rel = src.relative_to(TEMPLATE_DIR).as_posix()
        if rel.startswith("site/") or not (repo / rel).is_file():
            continue
        template = src.read_text(encoding="utf-8")
        angles = [re.compile(r"\s+".join(map(re.escape, angle.split())))
                  for angle in ANGLE.findall(template) if rel in ANGLE_FILES]
        # The further lines of a comment of several lines, with any value for {{NAME}}.
        further = [re.compile(".+?".join(re.escape(piece) for piece in PLACEHOLDER.split(line)[::2]))
                   for gap in GAP.finditer(template) if FILL.match(gap[0].lstrip()) for line in gap[0].splitlines()[1:]]
        text = (repo / rel).read_text(encoding="utf-8", errors="replace")
        opened = {text.count("\n", 0, place.start()) + 1
                  for sign in (FILL, OPEN_VERSION, *angles) for place in sign.finditer(text)}
        for number, line in enumerate(text.split("\n"), start=1):
            if number in opened or VALUE.search(line) or any(comment.fullmatch(line) for comment in further):
                left.append(f"{rel}:{number}")
            elif "\ufffd" in line:
                left.append(f"{rel}:{number} (not saved as UTF-8)")
    return Check("places_to_fill", "fail" if left else "pass", ", ".join(left) or "none left")


def check_main_results(repo: Path) -> Check:
    """Section 2 begins with the comparator list. Additional exact-axiom results may follow it."""
    config, why = comparator_config(repo)
    if config is None:
        return Check("main_results", "fail", why)
    names = config["theorem_names"]
    readme, metadata = ((repo / name).read_text(encoding="utf-8", errors="replace") if (repo / name).is_file() else ""
                        for name in ("README.md", "formalization.yaml"))
    section = re.search(r"(?ms)^## 2\. .*?(?=^## |\Z)", readme)
    rows = re.findall(r"(?m)^\| *\[`([^`]+)`\]", section[0]) if section else []
    entries = ["".join(found) for found in
               re.findall(r"""(?m)^\s*- declaration:\s*(?:"([^"]+)"|'([^']+)'|([^\s"']\S*))""", metadata)]
    problems = []
    expected = list(names)
    if len(rows) > len(names):
        # Read the settings without importing repository code.
        path = repo / "scripts/check_axioms.py"
        if path.is_file():
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
                for node in tree.body:
                    if (isinstance(node, ast.Assign) and len(node.targets) == 1
                            and isinstance(node.targets[0], ast.Name) and node.targets[0].id == "EXACT_AXIOMS"):
                        extra = ast.literal_eval(node.value)
                        if isinstance(extra, (tuple, list)) and all(isinstance(n, str) for n in extra):
                            expected.extend(n for n in extra if n not in expected)
                        break
            except (SyntaxError, ValueError, UnicodeError):
                return Check("main_results", "fail", "Cannot read EXACT_AXIOMS in scripts/check_axioms.py")
    if len(rows) != len(expected) or not all(f".{name}".endswith(f".{row}") for name, row in zip(expected, rows)):
        problems.append(f"the table in Section 2 of README.md has {rows}")
    if entries != names:
        problems.append(f"main_results in formalization.yaml has {entries}")
    return Check("main_results", "fail" if problems else "pass",
                 "; ".join([*problems, f"comparator.json has {names}"]) if problems else ", ".join(names))


def heading_anchors(text: str) -> set[str]:
    """The anchors that GitHub gives the headings of a Markdown file."""
    found: set[str] = set()
    equal: dict[str, int] = {}
    for title in re.findall(r"(?m)^#{1,6} (.+?)\s*$", text):
        plain = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", title).replace("`", "").lower()
        anchor = re.sub(r"[^\w\- ]", "", plain).replace(" ", "-")
        number = equal[anchor] = equal.get(anchor, -1) + 1
        found.add(f"{anchor}-{number}" if number else anchor)
    return found


def check_links(repo: Path) -> Check:
    """Each relative link of a Markdown file leads to a file or folder of the repository, to a heading that exists, or to
    a line of the file; with a Lean name as its text, to the line of this name."""
    files = {name for name in repository_files(repo) if (repo / name).is_file()}
    folders = {parent.as_posix() for name in files for parent in Path(name).parents}
    problems, count = [], 0
    for name in sorted(name for name in files if name.endswith(".md")):
        # The list of changes and the index quote the paper, which may have brackets.
        found, raw = markdown_links((repo / name).read_text(encoding="utf-8", errors="replace"),
                                    name not in ("paper/CHANGES.md", "CORRESPONDENCE.md"))
        problems += [f"{name}: {piece} is no link for a reader" for piece in raw]
        for shown, target in found:
            if re.match(r"[A-Za-z][A-Za-z0-9+.-]*:", target):
                continue
            count += 1
            path, _, fragment = unquote(target).partition("#")
            # On GitHub a link that begins with a slash starts at the root of the repository.
            path = (posixpath.normpath(path.lstrip("/") if path.startswith("/")
                                       else posixpath.join(posixpath.dirname(name), path)) if path else name)
            if path not in files:
                if path not in folders or fragment:
                    problems.append(f"{name}: {target} does not exist")
                continue
            if lines := re.fullmatch(r"L(\d+)(?:-L(\d+))?", fragment):
                first, last = int(lines[1]), int(lines[2] or lines[1])
                source = (repo / path).read_text(encoding="utf-8", errors="replace").splitlines()
                if not 1 <= first <= last <= len(source):
                    problems.append(f"{name}: {target} names no line of the file")
                elif (path.endswith(".lean") and (lean := re.fullmatch(r"`([^`\s]+)`", shown))
                      and not path.endswith(lean[1])):
                    # The name may stand on the line after its keyword, and only its last part may be written there.
                    words = re.split(r"[^\w'!?]+", " ".join(source[first - 1:last + 1]))
                    if lean[1].rpartition(".")[2] not in words:
                        problems.append(f"{name}: {target} is not the line of {shown}")
            elif fragment and path.endswith(".md") and fragment not in heading_anchors(
                    (repo / path).read_text(encoding="utf-8", errors="replace")):
                problems.append(f"{name}: {target} names no heading")
    return Check("links", "fail" if problems else "pass", "; ".join(problems) or f"{count} links inside the repository")


def repository_files(repo: Path) -> list[str]:
    """The files that git would publish or, without a git repository, all files outside .lake and caches."""
    if (repo / ".git").exists():
        try:
            listed = subprocess.run(["git", "-C", str(repo), "ls-files", "-co", "--exclude-standard", "-z"],
                                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        except OSError:
            listed = None  # no git on PATH
        if listed is not None and listed.returncode == 0:
            # git publishes a symbolic link as a link, and a nested repository, which it lists as a folder, as a pointer.
            return sorted({name for name in listed.stdout.split("\0") if name and os.path.lexists(repo / name)})
    found = []
    for folder, dirs, files in os.walk(repo):
        dirs[:] = [d for d in dirs if d not in {".git", ".lake", "__pycache__"}]
        found += [(Path(folder) / name).relative_to(repo).as_posix() for name in
                  [*files, *(d for d in dirs if (Path(folder) / d).is_symlink())]]
    return sorted(found)


def check_files(repo: Path) -> list[Check]:
    """Every repository has the files of the template, the paper, its Lean libraries and licence texts, and no others."""
    template = {src.relative_to(TEMPLATE_DIR).as_posix() for src in template_files()}
    missing = [name for name in sorted({*template, *REQUIRED_FILES} - OPTIONAL_FILES)
               if (repo / name).is_symlink() or not (repo / name).is_file()]
    lakefile = repo / "lakefile.toml"
    libraries = set(re.findall(r"""(?ms)^\[\[lean_lib\]\]\s.*?^name\s*=\s*["'](.+?)["']""",
                               lakefile.read_text(encoding="utf-8", errors="replace") if lakefile.is_file() else "")
                    ) - {"Meta"}
    written = {f"paper/{name}" for name in build_outputs(repo / "paper") if not name.endswith(".pdf")}

    def belongs(name: str) -> bool:
        if (repo / name).is_symlink() or (repo / name).is_dir():
            return False
        top = name.partition("/")[0]
        return (name in template or name in REQUIRED_FILES
                or bool(re.fullmatch(r"licenses/LICENSE-[^/]+", name))
                or name.endswith(".lean") and top.removesuffix(".lean") in libraries
                or top == "paper" and not name.endswith((".md", "/LICENSE")) and name not in written)
    published = repository_files(repo)
    others = [name for name in published if not belongs(name)]
    # Which files the paper needs is for the author to say; this names the ones that nothing in paper/ mentions.
    sources = [name for name in published if name.startswith("paper/") and belongs(name)]
    said = {name: (repo / name).read_text(encoding="utf-8", errors="replace") for name in sources
            if name.endswith((".tex", ".sty", ".cls", ".bst", ".bbx", ".cbx", ".clo", ".def", ".cfg"))}
    # A file is named as an argument, such as {figures/plot} or {one,two}, and not by a word of the text.
    unnamed = [name for name in sources if name not in {*REQUIRED_FILES, *OPTIONAL_FILES, "paper/paper.bbl"}
               and not any(re.search(r"[{,/]\s*" + re.escape(Path(name).stem) + r"(?:\.\w+)?\s*[,}]", text)
                           for text in said.values())]
    # An escaped character first, so that \\% still starts a comment.
    printed = "\n".join(re.sub(r"\\.|%.*", lambda m: "" if m[0].startswith("%") else m[0], text)
                        for name, text in said.items() if name.endswith(".tex"))
    absent = sorted({given for given in re.findall(r"\\(?:input|include)\s*\{\s*([^{}#\\]+?)\s*\}", printed)
                     if not any((repo / "paper" / f"{given}{end}").is_file() for end in ("", ".tex"))})
    remarks = (["nothing in paper/ mentions " + ", ".join(unnamed)] if unnamed else []) + (
        ["paper/ lacks " + ", ".join(absent) + ", which the source reads; only a file of the TeX installation may be missing"]
        if absent else [])
    return [Check("required_files", "fail" if missing else "pass", ", ".join(missing) or "all present"),
            Check("other_files", "fail" if others else "pass",
                  "not in the template, the paper or a Lean library: " + ", ".join(others) if others else "none"),
            Check("paper_files", "warn" if remarks else "pass", "; ".join(remarks) or "the source mentions each of them")]


def spaced(text: str, exact: bool) -> str:
    """The text between two signs that mark its ends, with single spaces unless white space has a meaning."""
    return f"\1\n{text}\n\1" if exact else " ".join(f"\1 {text} \1".split())


def fixed_text(text: str, name: str) -> list[str]:
    """The pieces of the template file ``name`` that every repository has, in order."""
    exact = Path(name).suffix in EXACT_SUFFIXES
    text = GAP.sub("\0", f"\1\n{text}\n\1")
    return [piece if exact else " ".join(piece.split())
            for piece in (ANGLE.sub("\0", text) if name in ANGLE_FILES else text).split("\0")]


def departure(pieces: list[str], text: str) -> str:
    """The words around the first place where ``text`` leaves the fixed text; empty when it has every piece in order."""
    position = 0
    for piece in pieces:
        found = text.find(piece, position)
        if found < 0:
            words = piece.split(" ")
            kept = next(n for n in range(len(words), -1, -1) if text.find(" ".join(words[:n]), position) >= 0)
            place = " ".join(" ".join(words[max(0, kept - 8):kept + 8]).split()).strip("\1 ")
            return place or "text before the first or after the last line"
        position = found + len(piece)
    return ""


def check_template_text(repo: Path) -> Check:
    """Outside its places to fill, its values and its settings, each file has the text of the template."""
    values = {"ARXIV_ID": "pending" if build_site.arxiv_pending(repo) else paper_identity(repo)[1] or "none"}
    changed = []
    for src in template_files():
        rel = src.relative_to(TEMPLATE_DIR).as_posix()
        if rel in OWN_FILES or not (repo / rel).is_file():
            continue
        if rel.startswith("site/"):
            if template_text(src) != (repo / rel).read_text(encoding="utf-8", errors="replace"):
                changed.append(f"{rel}: differs from the site builder in the template")
            continue
        texts = [fill_text(src.read_text(encoding="utf-8"), values, False),
                 (repo / rel).read_text(encoding="utf-8-sig", errors="replace")]
        if rel == "CORRESPONDENCE.md":
            texts = [text.split(GENERATED_INDEX)[0] for text in texts]
        if rel.endswith(".md"):
            # Not compared: the comment above the title, and the numbers of the sections, which an optional one moves.
            texts = [re.sub(r"\A<!--\s*fill:.*?-->\s*|(?<=^## )\d+\. ", "", text, flags=re.S | re.M) for text in texts]
        if place := departure(fixed_text(texts[0], rel), spaced(texts[1], src.suffix in EXACT_SUFFIXES)):
            changed.append(f"{rel}: “{place}”")
    return Check("template_text", "fail" if changed else "pass",
                 "the template's text is changed or missing at " + "; ".join(changed) if changed else
                 "every file has the text of the template")


def check_libraries(repo: Path) -> Check:
    """The axiom audit must import, and the facts step of Verify name, every library that Lake builds by default."""
    try:
        lakefile, audit, verify = ((repo / name).read_text(encoding="utf-8", errors="replace") for name in
                                   ("lakefile.toml", "Meta/AxiomsAudit.lean", ".github/workflows/verify.yml"))
    except OSError as error:
        return Check("libraries", "fail", str(error))
    targets = re.search(r"^defaultTargets\s*=\s*\[([^\]]*)\]", re.sub(r"(?m)#.*$", "", lakefile), re.M)
    step = re.search(r"Meta/SiteFacts\.lean\s(.*?)\s--\s", verify, re.S)
    named = {"Meta/AxiomsAudit.lean": re.findall(r"^import\s+(\S+)", audit, re.M),
             "the facts step of verify.yml": step[1].split() if step else []}
    libraries = [name for _, name in re.findall(r"""(["'])(.+?)\1""", targets[1])] if targets else []
    missing = [f"{place} does not name {library}" for place, modules in named.items() for library in libraries
               if not any(module == library or module.startswith(f"{library}.") for module in modules)]
    if not libraries:
        missing.append("lakefile.toml has no defaultTargets")
    return Check("libraries", "fail" if missing else "pass", "; ".join(missing) or ", ".join(libraries))


def repo_checks(repo: Path) -> list[Check]:
    checks = [*check_files(repo), check_template_text(repo), check_places(repo), check_versions(repo),
              check_main_results(repo), check_links(repo)]
    if (repo / "lakefile.lean").exists():
        checks.append(Check("lakefile_lean", "warn", "lakefile.lean runs code when Lake reads it; the template uses lakefile.toml"))
    lakefile = repo / "lakefile.toml"
    if lakefile.is_file():
        has = re.search(r"^allowNonModules\s*=\s*true\s*$", lakefile.read_text(encoding="utf-8", errors="replace"), re.M)
        checks.append(Check("allow_non_modules", "pass" if has else "warn",
                            "set" if has else "lakefile.toml lacks allowNonModules = true; with Lake 4.37, "
                            "files without a module header that import Mathlib repeat a warning for every job"))
    toolchain = repo / "lean-toolchain"
    if toolchain.is_file():
        spec = toolchain.read_text(encoding="utf-8", errors="replace").strip()
        checks.append(Check("pinned_toolchain", "pass" if TOOLCHAIN.fullmatch(spec) else "fail", spec))
    checks.append(check_libraries(repo))
    checks.append(check_tex(repo / "paper"))
    checks.append(check_marks(repo))
    checks.append(check_results(repo))
    return checks


def cmd_check(args: argparse.Namespace) -> int:
    repo = existing_repo(args.repo)
    if repo is None:
        return usage_error("check", f"{args.repo} is not a directory")
    checks = repo_checks(repo) + script_checks(repo)
    status = overall(checks)
    emit(Report("check", status, checks))
    return 1 if status == "fail" else 0


def cmd_ready(args: argparse.Namespace) -> int:
    repo = existing_repo(args.repo)
    if repo is None:
        return usage_error("ready", f"{args.repo} is not a directory")
    check_status = overall(repo_checks(repo) + script_checks(repo))
    items = [Check("check", {"pass": "pass", "fail": "fail"}.get(check_status, "not_run"),
                   "every check passed" if check_status == "pass" else f"check status: {check_status}")]
    for name, task in BY_HAND.items():
        if name == "arxiv_version" and build_site.arxiv_pending(repo):
            items.append(Check(name, "fail", "Replace the pending arXiv identifier and confirm the version and primary class."))
        else:
            items.append(Check(name, "not_run", f"look by hand: {task}"))
    ready = all(c.status == "pass" for c in items)
    emit(Report("ready", "ready" if ready else "not_ready", items))
    return 0 if ready else 1


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="paper_companion", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init", help="plan, or with --apply add, the template files a paper repository lacks")
    init.add_argument("--repo", required=True)
    for name, (_, meaning) in VALUE_RULES.items():
        init.add_argument("--" + name.lower().replace("_", "-"), default="", help=meaning)
    init.add_argument("--apply", action="store_true", help="write the planned files; existing files are kept")
    sub.add_parser("check", help="the checks of a paper repository that need no Lean").add_argument("--repo", required=True)
    sub.add_parser("ready", help="the checklist before publication").add_argument("--repo", required=True)
    sub.add_parser("zenodo", help="prepare a local public archive package with zenodo-submit")
    sub.add_parser("hexagon", help="prepare a local TeX submission package with the hexagon-submit runtime")
    build_site.site_commands(sub)
    return p


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["zenodo"]:
        helper = load_module(HERE.parent / "zenodo-submit" / "zenodo_submit.py", "_companion_zenodo")
        if helper is None:
            return usage_error("zenodo", "install the zenodo-submit runtime")
        return helper.main(["from-companion", *argv[1:]])
    if argv[:1] == ["hexagon"]:
        # Delegate preparation only. A repository must never select a remote command.
        helper = load_module(HERE.parent / "hexagon-submit" / "hexagon_submit.py", "_companion_hexagon")
        if helper is None:
            return usage_error("hexagon", "install the hexagon-submit runtime")
        return helper.main(["from-companion", *argv[1:]])
    args = parser().parse_args(argv)
    handlers = {"init": cmd_init, "check": cmd_check, "ready": cmd_ready, "preview": cmd_preview,
                "interactions": cmd_interactions}
    return handlers[args.command](args)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # on Windows a pipe has another encoding
    sys.exit(main())
