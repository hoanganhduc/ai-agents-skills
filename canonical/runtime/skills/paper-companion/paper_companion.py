"""Runtime helper of the paper-companion lane.

The lane builds a companion repository for a mathematics paper: the paper, an
ordinary Lean project, GitHub Actions that check the Lean, and a two-part GitHub
Pages site. This first version has these commands:

- ``init``: plan, then with ``--apply`` add, the template files that a paper
  repository lacks. Existing files are never overwritten.
- ``check``: checks of a paper repository. The TeX check calls the TeX filter of
  the lax-formalization lane unchanged. Given a Lean toolchain, it also runs
  ``lean-checks``, ``judge``, ``verification`` and ``preview`` on this machine,
  in the order of the workflows; a step it was not given what it needs for is
  reported as ``not_run``, never as ``pass``.
- ``lean-checks`` and ``judge``: the Lean checks of the verify-lean workflow and
  the comparator runs of the comparator workflow (lean_checks.py).
- ``ready``: the checklist before publication. It reports ``ready`` only when
  every item passes; items this version cannot check are ``not_run``.
- ``preview``: build the site into a new directory: the paper filtered by the
  lax-formalization TeX filter, compiled with the annotated-review lane's
  compile, the positions of its marked passages (site_lean.py), the facts of
  each marked Lean name read from the built library (site/companion_info.lean),
  Shiki-coloured code (site/highlight.mjs) and the pages (site_build.py).
- ``assemble-input``: the solution directory the comparator gate reads: the
  paper's .lean files with the sources of every pinned dependency that the
  trusted Mathlib store does not hold, each at the commit lake-manifest.json
  pins, under its module path.

Every command prints one JSON object, except when argparse refuses its arguments,
which exits 2 with a message only, and when an error no check foresaw stops it with
a Python traceback and exit 1. Exit codes: 0 when nothing failed (for
``ready``, when every item passed; for ``lean-checks``, ``judge``, ``facts`` and
``interactions``, when every check passed, so a check that did not run also
exits 1), 1 otherwise, 2 for a usage error.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

REPORT_SCHEMA = "paper-companion.report.v1"
CORRESPONDENCE_SCHEMA = "paper-companion.correspondence.v1"
HERE = Path(__file__).resolve().parent
TEMPLATE_DIR = HERE / "companion-template"
LAX_TEX_FILTER = HERE.parent / "lax-formalization" / "tex_sanitize.py"
LEAN_GATE = HERE.parent / "lean-strict-verification-gate" / "lean_strict_verification_gate.py"
CHALLENGE_ROOT_FILE = "AASChallenge.lean"

# Template values. `init` fills `{{NAME}}` in file text and a `__NAME__` path segment.
VALUE_RULES = {
    "PAPER_TITLE": (r"[^\x00-\x1f\x7f]+", "one line of text"),
    "AUTHORS": (r"[^\x00-\x1f\x7f]+", "one line of text"),
    "ARXIV_ID": (r"\d{4}\.\d{4,5}|[a-z-]+(\.[A-Z]{2})?/\d{7}", "an arXiv identifier without version"),
    "REPO_NAME": (r"[A-Za-z0-9._-]+", "a GitHub repository name"),
    "LEAN_PACKAGE": (r"[A-Z][A-Za-z0-9_]*", "a Lean library name such as MyPaper"),
    "LEAN_TOOLCHAIN": (r"leanprover/lean4:v\d+\.\d+\.\d+", "an official Lean release such as leanprover/lean4:v4.37.0"),
    "LEAN_SHA256": (r"[0-9a-f]{64}", "the sha256 of the Lean release archive for Linux x86-64"),
    "MATHLIB_REV": (r"[0-9a-f]{40}", "a full Mathlib commit"),
    "PAPER_LICENSE": (r"[A-Za-z0-9.+-]+", "an SPDX licence identifier such as CC-BY-SA-4.0"),
}
PLACEHOLDER = re.compile(r"(?<!\$)\{\{([A-Z][A-Z0-9_]*)\}\}")
PATH_PLACEHOLDER = re.compile(r"__([A-Z][A-Z0-9_]*)__")
# Values in these files sit inside double-quoted strings and are escaped as JSON strings.
QUOTED_SUFFIXES = {".json", ".cff", ".toml", ".yml", ".yaml"}

REQUIRED_FILES = ("README.md", "LICENSE", "CITATION.cff", "CORRESPONDENCE.md", "lakefile.toml",
                  "lean-toolchain", "lake-manifest.json", "companion/correspondence.json")
TOOLCHAIN = re.compile(r"leanprover/lean4:v\d+\.\d+\.\d+")
STANDARD_AXIOMS = {"propext", "Classical.choice", "Quot.sound"}
REVIEW_STATUSES = {"pending", "accepted", "rejected"}
LEAN_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.']*")
NOT_IMPLEMENTED = "not implemented in this version"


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
    schema_version: str = REPORT_SCHEMA


def emit(report: Report) -> None:
    print(json.dumps(asdict(report), indent=1, ensure_ascii=False))


def usage_error(command: str, detail: str) -> int:
    emit(Report(command, "usage_error", [Check("arguments", "fail", detail)]))
    return 2


def template_files() -> list[Path]:
    return sorted(p for p in TEMPLATE_DIR.rglob("*") if p.is_file())


def fill_text(text: str, values: dict[str, str], quoted: bool) -> str:
    def value(m: re.Match[str]) -> str:
        v = values.get(m.group(1))
        if not v:
            return m.group(0)
        return json.dumps(v, ensure_ascii=False)[1:-1] if quoted else v
    return PLACEHOLDER.sub(value, text)


def fill_path(rel: Path, values: dict[str, str]) -> Path:
    return Path(*(PATH_PLACEHOLDER.sub(lambda m: values.get(m.group(1)) or m.group(0), part) for part in rel.parts))


def placeholders_of(src: Path) -> set[str]:
    names = set(PLACEHOLDER.findall(src.read_text(encoding="utf-8")))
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


def paper_root(paper: Path) -> tuple[str | None, str]:
    """The one top-level .tex file of paper/ (the one with \\documentclass), or None and why."""
    if not paper.is_dir():
        return None, "there is no paper/ directory"
    roots = [p.name for p in sorted(paper.glob("*.tex")) if "\\documentclass" in p.read_text(encoding="utf-8")]
    if len(roots) != 1:
        return None, f"paper/ needs exactly one top-level .tex file with \\documentclass, found {roots}"
    return roots[0], ""


def visual_extract(repo: Path, work: Path):
    """The /visual/ extraction of the filtered paper: (found, records) or (None, reason)."""
    root, why = paper_root(repo / "paper")
    if root is None:
        return None, why
    refused = public_paper(repo / "paper", work)
    if refused:
        return None, "the TeX filter refused: " + "; ".join(refused)
    sys.path.insert(0, str(HERE))
    import site_visual
    try:
        found = site_visual.extract(work, root)
    except (ValueError, OSError, UnicodeDecodeError) as error:
        return None, str(error)
    return found, site_visual.records(found)


VISUAL_REFRESH = ("after reviewing the change, remove the changed files of companion/visual/ and run init --apply "
                  "to write them again")


def cmd_init(args: argparse.Namespace) -> int:
    repo = Path(args.repo).absolute()
    if repo.is_symlink() or (repo.exists() and not repo.is_dir()):
        return usage_error("init", f"{repo} is not a directory")
    values = {"PAPER_TITLE": args.paper_title, "AUTHORS": args.authors, "ARXIV_ID": args.arxiv_id,
              "REPO_NAME": args.repo_name or repo.name, "LEAN_PACKAGE": args.lean_package,
              "LEAN_TOOLCHAIN": args.lean_toolchain, "LEAN_SHA256": args.lean_sha256,
              "MATHLIB_REV": args.mathlib_rev, "PAPER_LICENSE": args.paper_license}
    for name, value in values.items():
        pattern, meaning = VALUE_RULES[name]
        if value and not re.fullmatch(pattern, value):
            return usage_error("init", f"{name} must be {meaning}")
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
    visual_files: dict[Path, str] = {}
    init_checks: list[Check] = []
    wanted = [repo / "companion" / "visual" / f"{kind}.json" for kind in ("items", "steps", "macros")]
    if any(not (t.exists() or t.is_symlink()) for t in wanted):
        with tempfile.TemporaryDirectory(prefix="paper-companion-") as scratch:
            found, made = visual_extract(repo, Path(scratch) / "public")
        if found is None:
            init_checks.append(Check("visual_records", "warn", f"not written: {made}"))
        else:
            for target in wanted:
                kind = target.stem
                visual_files[target] = json.dumps(made[kind], indent=1, ensure_ascii=False) + "\n"
            notes = found["problems"] + found["notes"]
            init_checks.append(Check("visual_records", "fail" if found["problems"] else ("warn" if notes else "pass"),
                                     "; ".join(notes) or f"{len(found['items'])} numbered results"))
    for target in wanted:
        rel = target.relative_to(repo)
        if target.exists() or target.is_symlink():
            actions.append({"path": rel.as_posix(), "action": "keep", "reason": "exists; never overwritten"})
        elif target in visual_files and unsafe_target(repo, target):
            actions.append({"path": rel.as_posix(), "action": "refuse", "reason": "a parent is a symlink or a file"})
        elif target in visual_files:
            actions.append({"path": rel.as_posix(), "action": "add" if args.apply else "would_add",
                            "reason": "written from the filtered paper"})
    missing = sorted({n for src, _ in plan for n in placeholders_of(src) if not values.get(n)})
    refused = [a["path"] for a in actions if a["action"] == "refuse"]
    if args.apply and (missing or refused):
        for a in actions:
            if a["action"] == "add":
                a["action"] = "not_written"
        checks = [Check("values", "fail" if missing else "pass", "no value for " + ", ".join(missing) if missing else "all given"),
                  Check("paths", "fail" if refused else "pass", ", ".join(refused) or "all safe")]
        emit(Report("init", "refused", checks + init_checks, actions, missing))
        return 1
    if args.apply:
        for src, target in plan:
            target.parent.mkdir(parents=True, exist_ok=True)
            text = fill_text(src.read_text(encoding="utf-8"), values, src.suffix in QUOTED_SUFFIXES)
            with open(target, "x", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
        for target, text in visual_files.items():
            if target.exists() or target.is_symlink() or unsafe_target(repo, target):
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "x", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
    emit(Report("init", "applied" if args.apply else "planned", init_checks, actions, missing))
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


def challenge_digest(directory: Path) -> str | None:
    """The gate's files_digest over a Challenge directory's .lean files, or None without the gate.

    The gate computes the same digest as the challenge_sha256 of the record
    challenge-freeze --source-dir writes, so the two can be compared.
    """
    gate = load_module(LEAN_GATE, "_paper_companion_lean_gate")
    if gate is None:
        return None
    files = {
        path.relative_to(directory).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(directory.rglob("*.lean"))
        if path.is_file()
    }
    return gate.files_digest(files)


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
    """Every place where the lax-formalization TeX filter refuses ``text``, as (line, reason), and whether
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


def usable_axioms(axioms) -> bool:
    return isinstance(axioms, list) and all(isinstance(a, str) for a in axioms) and set(axioms) <= STANDARD_AXIOMS


def theorem_shape_problems(data: dict) -> list[str]:
    """What keeps lean-checks and judge from reading the main theorems: each needs a Lean name, allowed axioms
    among the standard ones, and a Challenge that is null or names its path, sha256 and solution module. A stale
    sha256 or a review status is not such a problem: the comparator reports the one, and the other is not read."""
    problems = []
    for index, theorem in enumerate(data["theorems"]):
        where = f"theorems[{index}]"
        if not isinstance(theorem, dict) or not isinstance(theorem.get("lean_name"), str) \
                or not LEAN_NAME.fullmatch(theorem["lean_name"]):
            problems.append(f"{where} has no Lean name")
        elif not usable_axioms(theorem.get("allowed_axioms")):
            problems.append(f"{where}.allowed_axioms must be a subset of {sorted(STANDARD_AXIOMS)}")
        elif theorem.get("challenge") is not None and not (
                isinstance(theorem["challenge"], dict)
                and all(isinstance(theorem["challenge"].get(k), str) for k in ("path", "sha256", "solution_module"))):
            problems.append(f"{where}.challenge must be null or name its path, sha256 and solution_module")
    return problems


def read_correspondence(repo: Path) -> tuple[dict | None, list[str]]:
    path = repo / "companion" / "correspondence.json"
    if not path.is_file():
        return None, ["companion/correspondence.json is missing"]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeDecodeError) as error:
        return None, [f"companion/correspondence.json is not JSON: {error}"]
    if not isinstance(data, dict) or data.get("schema_version") != CORRESPONDENCE_SCHEMA:
        return None, [f"schema_version is not {CORRESPONDENCE_SCHEMA}"]
    theorems = data.get("theorems")
    if not isinstance(theorems, list):
        return None, ["theorems is not a list"]
    problems = []
    for index, theorem in enumerate(theorems):
        where = f"theorems[{index}]"
        if not isinstance(theorem, dict):
            problems.append(f"{where} is not an object")
            continue
        if not isinstance(theorem.get("paper_label"), str) or not theorem["paper_label"]:
            problems.append(f"{where}.paper_label is missing")
        if not isinstance(theorem.get("lean_name"), str) or not LEAN_NAME.fullmatch(theorem["lean_name"]):
            problems.append(f"{where}.lean_name is not a Lean name")
        if not usable_axioms(theorem.get("allowed_axioms")):
            problems.append(f"{where}.allowed_axioms must be a subset of {sorted(STANDARD_AXIOMS)}")
        review = theorem.get("review")
        if not isinstance(review, dict) or not isinstance(review.get("status"), str) \
                or review["status"] not in REVIEW_STATUSES:
            problems.append(f"{where}.review.status must be one of {sorted(REVIEW_STATUSES)}")
        challenge = theorem.get("challenge")
        if challenge is None:
            continue
        if not isinstance(challenge, dict):
            problems.append(f"{where}.challenge is not an object or null")
            continue
        rel = challenge.get("path")
        directory = repo / rel if isinstance(rel, str) else None
        if (
            directory is None
            or not re.fullmatch(r"audit/[A-Za-z0-9_][A-Za-z0-9_-]*", rel)
            or directory.is_symlink()
            or not (directory / CHALLENGE_ROOT_FILE).is_file()
        ):
            problems.append(
                f"{where}.challenge.path is not a directory audit/<name> with {CHALLENGE_ROOT_FILE}"
            )
            continue
        digest = challenge_digest(directory)
        if digest is None:
            problems.append(f"{where}.challenge: the lean-strict-verification-gate runtime is not installed")
        elif challenge.get("sha256") != digest:
            problems.append(f"{where}.challenge.sha256 does not match {rel}")
        if not isinstance(challenge.get("solution_module"), str) or not LEAN_NAME.fullmatch(
            challenge["solution_module"]
        ):
            problems.append(f"{where}.challenge.solution_module is not a Lean module name")
    return data, problems


def check_correspondence(repo: Path) -> Check:
    data, problems = read_correspondence(repo)
    if problems or data is None:
        return Check("correspondence", "fail", "; ".join(problems))
    return Check("correspondence", "pass", f"{len(data['theorems'])} main theorems")


def check_visual(repo: Path) -> Check:
    if load_tex_filter() is None:
        return Check("visual_records", "not_run", "the lax-formalization runtime (tex_sanitize.py) is not installed")
    with tempfile.TemporaryDirectory(prefix="paper-companion-") as scratch:
        found, made = visual_extract(repo, Path(scratch) / "public")
    if found is None:
        return Check("visual_records", "fail", made)
    import site_visual
    problems = found["problems"] + site_visual.compare_records(repo / "companion" / "visual", made)
    if problems:
        return Check("visual_records", "fail", "; ".join(problems) + f"; {VISUAL_REFRESH}")
    notes = "; notes: " + "; ".join(found["notes"]) if found["notes"] else ""
    return Check("visual_records", "warn" if notes else "pass",
                 f"{len(found['items'])} numbered results match companion/visual/{notes}")


def repo_checks(repo: Path) -> list[Check]:
    checks = []
    missing = [f for f in REQUIRED_FILES if not (repo / f).is_file()]
    checks.append(Check("required_files", "fail" if missing else "pass", ", ".join(missing) or "all present"))
    if (repo / "lakefile.lean").exists():
        checks.append(Check("lakefile_lean", "warn", "lakefile.lean runs code when Lake reads it; the template uses lakefile.toml"))
    lakefile = repo / "lakefile.toml"
    if lakefile.is_file():
        has = re.search(r"^allowNonModules\s*=\s*true\s*$", lakefile.read_text(encoding="utf-8"), re.M)
        checks.append(Check("allow_non_modules", "pass" if has else "warn",
                            "set" if has else "lakefile.toml lacks allowNonModules = true; with Lake 4.37, "
                            "files without a module header that import Mathlib repeat a warning for every job"))
    toolchain = repo / "lean-toolchain"
    if toolchain.is_file():
        spec = toolchain.read_text(encoding="utf-8").strip()
        checks.append(Check("pinned_toolchain", "pass" if TOOLCHAIN.fullmatch(spec) else "fail", spec))
    checks.append(check_tex(repo / "paper"))
    checks.append(check_correspondence(repo))
    checks.append(check_visual(repo))
    return checks


# What each step that `check` runs on this machine needs beyond --lean-bin and --out.
LOCAL_STEPS = {
    "lean-checks": "--lean-bin and --out, to scan, build and audit the library",
    "judge": "--lean-bin, --out, --store, --comparator-timeout, --comparator-memory and "
             "--comparator-min-free-disk, to judge the main theorems",
    "verification": "--lean-bin and --out, to record the results in verification.json",
    "preview": "--lean-bin, --out and --node-modules, to build the PDF and the site",
    "interactions": "--lean-bin, --out, --node-modules and --browser, to try the built site in a browser",
}


def overall(checks: list[Check]) -> str:
    if any(c.status == "fail" for c in checks):
        return "fail"
    return "incomplete" if any(c.status == "not_run" for c in checks) else "pass"


def existing_repo(value: str) -> Path | None:
    repo = Path(value).absolute()
    return repo if repo.is_dir() else None


def lane(*args: str) -> tuple[int, dict | None]:
    """Run another command of this lane, as the workflows do; its exit code and report."""
    proc = subprocess.run([sys.executable, "-I", "-B", str(Path(__file__).resolve()), *args], capture_output=True,
                          text=True, encoding="utf-8", errors="replace")
    try:
        report = json.loads(proc.stdout)
    except ValueError:
        report = None
    return proc.returncode, report if isinstance(report, dict) else None


def step_checks(step: str, code: int, report: dict | None) -> list[Check]:
    """The checks of one step's report, named after the step."""
    if report is None:
        return [Check(step, "fail", f"the step printed no report (exit {code})")]
    return [Check(f"{step}: {c.get('name', '')}", c.get("status", "fail"), c.get("detail", ""))
            for c in report.get("checks", [])] or [Check(step, "fail", f"the step reported no check (exit {code})")]


def local_steps(repo: Path, args: argparse.Namespace, out: Path) -> list[Check]:
    """lean-checks, judge, verification and preview on this machine, in the order of the workflows, with the
    results under ``out``; a step without what it needs is not_run."""
    checks: list[Check] = []
    lean_dir, cmp_dir = out / "verify-lean", out / "comparator"
    code, report = lane("lean-checks", "--repo", str(repo), "--lean-bin", args.lean_bin, "--out", str(lean_dir))
    checks += step_checks("lean-checks", code, report)
    limits = (args.comparator_timeout, args.comparator_memory, args.comparator_min_free_disk)
    data, problems = read_correspondence(repo)
    if args.store and all(limits) and (data is None or problems):
        reason = "companion/correspondence.json has problems: " + "; ".join(problems)
        checks += [Check("assemble-input", "not_run", reason), Check("judge", "not_run", reason)]
    elif args.store and all(limits):
        modules = sorted({t["challenge"]["solution_module"] for t in data["theorems"] if t.get("challenge")})
        if modules:
            code, report = lane("assemble-input", "--repo", str(repo), "--store", args.store, "--out",
                                str(out / "input"), *[a for m in modules for a in ("--module", m)])
            checks += step_checks("assemble-input", code, report)
        code, report = lane("judge", "--repo", str(repo), "--store", args.store, "--input", str(out / "input"),
                            "--out", str(cmp_dir), "--timeout", limits[0], "--memory-limit", limits[1],
                            "--min-free-disk", limits[2], "--lean-threads", args.comparator_lean_threads or "")
        checks += step_checks("judge", code, report)
    else:
        checks.append(Check("judge", "not_run", "needs " + LOCAL_STEPS["judge"]))
    record = out / "verification.json"
    code, report = lane("verification", "--repo", str(repo), "--verify-lean", str(lean_dir),
                        *(["--comparator", str(cmp_dir)] if cmp_dir.is_dir() else []), "--out", str(record))
    if code == 2 and report is not None:
        # A repository without a commit has nothing for the record to describe.
        checks.append(Check("verification", "not_run", "; ".join(c.get("detail", "") for c in report["checks"])))
    else:
        checks += step_checks("verification", code, report)
    facts = lean_dir / "facts.json"
    if args.node_modules and facts.is_file():
        code, report = lane("preview", "--repo", str(repo), "--out", str(out / "site"), "--node-modules",
                            args.node_modules, "--facts", str(facts),
                            *(["--verification", str(record)] if record.is_file() else []))
        checks += step_checks("preview", code, report)
    elif args.node_modules:
        # As in the site workflow, the site takes its Lean facts from lean-checks, which reads them only after
        # the scan and the build passed.
        checks.append(Check("preview", "not_run", "lean-checks saved no Lean facts: its scan or build did not pass"))
    else:
        checks.append(Check("preview", "not_run", "needs " + LOCAL_STEPS["preview"]))
    if args.browser and (out / "site").is_dir():
        code, report = lane("interactions", "--site", str(out / "site"), "--browser", args.browser)
        checks += step_checks("interactions", code, report)
    elif args.browser and args.node_modules:
        checks.append(Check("interactions", "not_run", "preview wrote no site"))
    else:
        checks.append(Check("interactions", "not_run", "needs " + LOCAL_STEPS["interactions"]))
    return checks


def cmd_check(args: argparse.Namespace) -> int:
    repo = existing_repo(args.repo)
    if repo is None:
        return usage_error("check", f"{args.repo} is not a directory")
    checks = repo_checks(repo)
    if not args.lean_bin:
        checks += [Check(step, "not_run", "needs " + needs) for step, needs in LOCAL_STEPS.items()]
    else:
        if not args.out:
            return usage_error("check", "--lean-bin needs --out, a new directory for the results")
        sys.path.insert(0, str(HERE))
        import lean_checks as lc
        if args.comparator_memory and not lc.MEMORY_LIMIT.fullmatch(args.comparator_memory):
            return usage_error("check", "--comparator-memory must be off, or a whole number followed by K, M or G")
        out = Path(args.out).absolute()
        if out.exists() or out.is_symlink():
            return usage_error("check", f"{out} exists; give a new directory")
        out.mkdir(parents=True)
        checks += local_steps(repo, args, out)
    status = overall(checks)
    emit(Report("check", status, checks))
    return 1 if status == "fail" else 0


def cmd_ready(args: argparse.Namespace) -> int:
    repo = existing_repo(args.repo)
    if repo is None:
        return usage_error("ready", f"{args.repo} is not a directory")
    # ready runs no Lean step, so its check item is never more than incomplete; check runs them.
    check_status = overall(repo_checks(repo) + [Check("lean steps", "not_run", "ready runs no Lean step")])
    items = [Check("check", {"pass": "pass", "fail": "fail"}.get(check_status, "not_run"),
                   "every check passed" if check_status == "pass" else f"check status: {check_status}")]
    data, problems = read_correspondence(repo)
    if problems or data is None:
        items.append(Check("challenges", "fail", "; ".join(problems)))
    elif not data["theorems"]:
        items.append(Check("challenges", "fail", "no main theorem is listed"))
    else:
        without = [t["lean_name"] for t in data["theorems"] if t.get("challenge") is None]
        items.append(Check("challenges", "fail" if without else "pass",
                           "no frozen statement: " + ", ".join(without) if without else "every main theorem has a Challenge"))
    for name in ("comparator_results", "credits", "readme_matches_correspondence", "no_private_dependencies",
                 "no_planted_errors", "no_copy_review", "privacy_review_list"):
        items.append(Check(name, "not_run", NOT_IMPLEMENTED))
    ready = all(c.status == "pass" for c in items)
    emit(Report("ready", "ready" if ready else "not_ready", items))
    return 0 if ready else 1


# Directories never copied into a comparator input: build output, git, and the paper's frozen
# statements, whose modules share names with the library they copy.
INPUT_SKIPPED_DIRS = {".lake", ".git", "audit"}


def manifest_packages(path: Path) -> list[dict]:
    """The package entries of a lake-manifest.json; ValueError when it is not an object with a list of them."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except RecursionError as error:
        raise ValueError(f"{path}: nested too deeply") from error
    packages = data.get("packages") if isinstance(data, dict) else None
    if not isinstance(packages, list) or not all(isinstance(entry, dict) for entry in packages):
        raise ValueError(f"{path}: no list of package objects")
    return packages


def package_name(entry: dict) -> str:
    """A manifest name without Lake's «» escape."""
    return str(entry.get("name", "")).strip("«»")


def git_output(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                          check=True, timeout=600).stdout.strip()


def package_source(repo: Path, entry: dict, fetch_root: Path | None) -> Path:
    """The source tree of a pinned git dependency at its pinned commit; raise ValueError otherwise.

    .lake/packages/<name> is used when its HEAD is the pinned commit, and is then
    trusted as Lake's own clone, which it is in a fresh clone of the repository;
    in a folder received with its .lake, its .git is no more trusted than its
    files. Its files are read from the pinned commit's objects, so its work tree
    does not count, and no `git status` runs there, which would run commands a
    checkout's own git configuration names. Otherwise, with ``fetch_root``, the
    commit is fetched there, shallow.
    """
    rev, url, name = entry.get("rev", ""), entry.get("url", ""), package_name(entry)
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", name):
        raise ValueError(f"{name!r}: not a package name")
    if entry.get("type") != "git" or not re.fullmatch(r"[0-9a-f]{40}", str(rev)):
        raise ValueError(f"{name}: only a git dependency pinned to a full commit can be copied")
    local = repo / ".lake" / "packages" / name
    if local.is_dir():
        try:
            if git_output("rev-parse", "HEAD", cwd=local) == rev:
                return local
        except (OSError, subprocess.SubprocessError):
            pass
    if fetch_root is None:
        raise ValueError(f"{name}: .lake/packages/{name} is not a checkout of {rev}; use --fetch")
    if not isinstance(url, str) or not re.fullmatch(r"https://\S+", url):
        raise ValueError(f"{name}: the url must be an https address")
    target = fetch_root / name
    target.mkdir(parents=True)
    git_output("init", "-q", cwd=target)
    git_output("fetch", "-q", "--depth", "1", "--", url, rev, cwd=target)
    git_output("checkout", "-q", "FETCH_HEAD", cwd=target)
    if git_output("rev-parse", "HEAD", cwd=target) != rev:
        raise ValueError(f"{name}: the fetched commit is not {rev}")
    return target


def pinned_blobs(root: Path, rev: str) -> dict[str, str]:
    """Path to git blob id of every file of commit ``rev`` in the checkout ``root``."""
    listing = subprocess.run(["git", "ls-tree", "-r", "-z", "--full-tree", rev], cwd=root, capture_output=True,
                             check=True, timeout=600).stdout.decode("utf-8", "surrogateescape")
    blobs = {}
    for entry in listing.split("\0"):
        if entry:
            meta, path = entry.split("\t", 1)
            blobs[path] = meta.split()[2]
    return blobs


def blob_bytes(root: Path, oid: str) -> bytes:
    """The bytes of a git blob of the checkout ``root``, as committed: no checkout conversion applies."""
    return subprocess.run(["git", "cat-file", "blob", oid], cwd=root, capture_output=True, check=True,
                          timeout=600).stdout


CORE_ROOTS = ("Init", "Lake", "Lean", "Std")


def store_roots(store: Path) -> set[str]:
    """The module roots the trusted store's packages build, read from their build directories."""
    roots = set()
    for library in (store / ".lake" / "packages").glob("*/.lake/build/lib/lean"):
        roots |= {path.stem for path in library.glob("*.olean")}
    return roots


def module_file(root: Path, module: str, skipped: set[str]) -> Path | None:
    """The source file of ``module`` below ``root``, or None; never through a symlink below root."""
    parts = module.split(".")
    if parts[0] in skipped or parts[0] == "lakefile":
        return None
    path = root.joinpath(*parts[:-1], parts[-1] + ".lean")
    walked = root
    for part in [*parts[:-1], parts[-1] + ".lean"]:
        walked = walked / part
        if walked.is_symlink():
            raise ValueError(f"{module}: {walked} is a symlink")
    return path if path.is_file() else None


def cmd_assemble_input(args: argparse.Namespace) -> int:
    repo = existing_repo(args.repo)
    store = existing_repo(args.store)
    out = Path(args.out).absolute()
    if repo is None or store is None:
        return usage_error("assemble-input", "--repo and --store must be directories")
    if out.exists() or out.is_symlink():
        return usage_error("assemble-input", f"{out} must not exist")
    gate = load_module(LEAN_GATE, "_paper_companion_lean_gate")
    if gate is None:
        return usage_error("assemble-input", "the lean-strict-verification-gate runtime is not installed")
    checks: list[Check] = []
    try:
        stored = {package_name(entry) for entry in manifest_packages(store / "lake-manifest.json")}
        imported = [entry for entry in manifest_packages(repo / "lake-manifest.json")
                    if package_name(entry) not in stored]
        external = set(CORE_ROOTS) | store_roots(store)
        with tempfile.TemporaryDirectory(prefix="paper-companion-fetch-") as fetched:
            sources: list[tuple[str, Path, set[str]]] = [("paper", repo, INPUT_SKIPPED_DIRS)]
            pinned: dict[str, tuple[Path, dict[str, str]]] = {}
            for entry in imported:
                root = package_source(repo, entry, Path(fetched) if args.fetch else None)
                sources.append((package_name(entry), root, {".lake", ".git"}))
                pinned[package_name(entry)] = (root, pinned_blobs(root, entry["rev"]))
                checks.append(Check(f"package {package_name(entry)}", "pass", entry["rev"]))

            def source_bytes(module: str, origin: str, path: Path) -> bytes:
                # A file of a dependency is read from its pinned commit, never from the working tree: an
                # untracked file of a local checkout is refused, and Git's line-ending conversion on checkout
                # (core.autocrlf) does not change what the comparator reads.
                if origin not in pinned:
                    return path.read_bytes()
                root, blobs = pinned[origin]
                relative = path.relative_to(root).as_posix()
                if relative not in blobs:
                    raise ValueError(f"{module}: {origin}/{relative} is not the file of the pinned commit")
                return blob_bytes(root, blobs[relative])

            closure: dict[str, tuple[str, Path]] = {}
            contents: dict[str, bytes] = {}
            todo = list(dict.fromkeys(args.module))
            while todo:
                module = todo.pop()
                if module in closure or module.split(".")[0] in external:
                    continue
                found = [(origin, path) for origin, root, skipped in sources
                         if (path := module_file(root, module, skipped)) is not None]
                if not found:
                    raise ValueError(f"{module} is neither in the paper, nor in a pinned dependency, "
                                     "nor under a root of the trusted store")
                if len(found) > 1:
                    raise ValueError(f"{module} is in both {found[0][0]} and {found[1][0]}")
                closure[module] = found[0]
                contents[module] = source_bytes(module, *found[0])
                stripped, _ = gate._strip_comments_and_strings(contents[module].decode("utf-8"))
                todo.extend(gate.imported_modules(stripped))
            out.mkdir(parents=True)
            for module in closure:
                target = out.joinpath(*module.split(".")[:-1], module.split(".")[-1] + ".lean")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(contents[module])
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        if out.exists():
            shutil.rmtree(out)
        checks.append(Check("assemble", "fail", str(error)))
        emit(Report("assemble-input", "fail", checks))
        return 1
    counts: dict[str, int] = {}
    for origin, _ in closure.values():
        counts[origin] = counts.get(origin, 0) + 1
    checks.insert(0, Check("closure", "pass", ", ".join(f"{origin}: {n}" for origin, n in sorted(counts.items()))))
    emit(Report("assemble-input", "pass", checks))
    return 0


def lean_libraries(repo: Path) -> list[str]:
    """Root modules of the [[lean_lib]] entries of lakefile.toml, read as lean-checks reads them."""
    sys.path.insert(0, str(HERE))
    import lean_checks
    return lean_checks.lakefile(repo)[0]


def scan_problem(repo: Path) -> str:
    """Why the library may not be loaded, or "" when the scan of lean-checks passes. Reading Lean facts imports
    the library with the initializers of its packages, which only a library whose scan passed may be."""
    gate = load_module(LEAN_GATE, "_paper_companion_lean_gate")
    if gate is None:
        return "the lean-strict-verification-gate runtime is not installed, so the library cannot be scanned"
    sys.path.insert(0, str(HERE))
    import lean_checks as lc
    roots, problems = lc.lakefile(repo)
    library, found = lc.library_modules(repo, roots, gate)
    result, _ = lc.scan(repo, library, problems + found + lc.shadowed_roots(repo, roots), gate)
    return "" if result["result"] == "passed" else f"the scan did not pass: {result['reason']}"


def lean_facts(repo: Path, lean_bin: Path, modules: list[str], names: list[str],
               timeout: int | None) -> dict[str, dict]:
    """Run site/companion_info.lean in the repository with that toolchain; facts by name."""
    argv = [str(lean_bin / "lake"), "env", str(lean_bin / "lean"), "--run",
            str(HERE / "site" / "companion_info.lean"), *modules, "--", *names]
    result = subprocess.run(argv, cwd=repo, capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    if result.returncode != 0:
        raise ValueError(f"companion_info.lean failed: {(result.stderr or result.stdout)[-1500:]}")
    facts = {}
    for line in result.stdout.splitlines():
        if line.startswith("{"):
            item = json.loads(line)
            facts[item["name"]] = item
    dependency_sources(repo, facts)
    return facts


def dependency_sources(repo: Path, facts: dict[str, dict]) -> None:
    """Add to each declaration of a pinned dependency on GitHub where its source is: the package, its repository,
    the commit lake-manifest.json pins and the file in that repository. The site links there."""
    manifest = repo / "lake-manifest.json"
    entries = json.loads(manifest.read_text(encoding="utf-8")).get("packages", []) if manifest.is_file() else []
    packages = [(package_name(e), str(e.get("url", "")).removesuffix(".git"), str(e.get("rev", "")), e.get("subDir") or "")
                for e in entries if isinstance(e, dict) and e.get("type") == "git"]
    packages = [p for p in packages if p[1].startswith("https://github.com/") and re.fullmatch(r"[0-9a-f]{40}", p[2])]

    def visit(item: dict) -> None:
        for declaration in item.get("declarations", []) if item.get("kind") == "module" else []:
            visit(declaration)
        module = item.get("module")
        if item.get("kind") == "module" or not module:
            return
        relative = module.replace(".", "/") + ".lean"
        if (repo / relative).is_file():
            return
        for name, url, rev, sub in packages:
            if (repo / ".lake" / "packages" / name / sub / relative).is_file():
                item["source"] = {"package": name, "repository": url, "commit": rev,
                                  "path": f"{sub.strip('/')}/{relative}" if sub else relative}
                return

    for item in facts.values():
        visit(item)


def unresolved(names: list[str], facts: dict[str, dict]) -> str:
    """Why some marked names have no single declaration or module in the built library; empty when all do."""
    missing = [n for n in names if facts.get(n, {}).get("kind", "missing") == "missing"]
    ambiguous = [n for n in names if facts.get(n, {}).get("kind") == "ambiguous"]
    return "; ".join(part for part in (missing and f"names not found in the built library: {missing}",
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

    for item in facts.values():
        visit(item)
    return code


def highlight(code: dict[str, str], node_modules: Path, work: Path, timeout: int) -> dict[str, str]:
    node = shutil.which("node")
    if node is None:
        raise ValueError("node is not on PATH; Shiki needs Node.js")
    source, target = work / "code-in.json", work / "code-out.json"
    source.write_text(json.dumps(code), encoding="utf-8")
    result = subprocess.run([node, str(HERE / "site" / "highlight.mjs"), str(node_modules), str(source), str(target)],
                            capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    if result.returncode != 0:
        raise ValueError(f"highlight.mjs failed: {result.stderr[-1500:]}")
    return json.loads(target.read_text(encoding="utf-8"))


# What LaTeX and its tools write next to the source. A copy of paper/ for a build leaves these out, and the
# PDF of the top-level file, so that a build never reads an old .aux or ends with an old PDF; compile_tree asks
# its caller for this. A .bbl stays, since a paper may ship it instead of its .bib.
BUILD_OUTPUTS = (".aux", ".log", ".out", ".toc", ".lof", ".lot", ".fls", ".fdb_latexmk", ".synctex.gz",
                 ".blg", ".bcf", ".run.xml", ".xdv", ".dvi", ".idx", ".ilg")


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
    tex_filter = load_tex_filter()
    if tex_filter is None:
        return ["the lax-formalization runtime (tex_sanitize.py) is not installed"]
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
            tex.write_text(tex_filter.sanitize_tex(text)["text"], encoding="utf-8")
        except ValueError:
            refused += tex_refusal_lines(tex_filter, name, text)
    return refused


def citation_authors(repo: Path) -> str:
    """Authors from CITATION.cff, in order, as "Given Family" joined by commas; empty without one."""
    path = repo / "CITATION.cff"
    if not path.is_file():
        return ""
    text = path.read_text(encoding="utf-8")
    top = re.search(r"(?m)^authors:", text)
    if top is None:
        return ""
    # Only the top-level list: preferred-citation has its own authors, which would repeat the names.
    rest = text[top.end():]
    end = re.search(r"(?m)^[^\s#-]", rest)
    names = []
    for entry in re.split(r'(?m)^\s*-\s|\{', rest[:end.start()] if end else rest)[1:]:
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


# The Lean content a check result belongs to: the .lean files and the version pins, each with its sha256,
# as `sha256sum` prints them, hashed once more. Results are tied to this content, not to a commit, so a
# commit that changes only the paper or the README keeps the results of the Lean it did not change.
FINGERPRINT_PINS = ("lakefile.toml", "lean-toolchain", "lake-manifest.json")
FACTS_SCHEMA = "paper-companion.facts.v1"
VERIFICATION_SCHEMA = "paper-companion.verification.v1"


def content_files(repo: Path) -> list[str]:
    """The tracked .lean files and pins; in a repository without commits, the same files on disk."""
    listed = subprocess.run(["git", "-C", str(repo), "ls-files", "-z", "--", "*.lean", *FINGERPRINT_PINS],
                            capture_output=True, timeout=120)
    files = [p for p in listed.stdout.decode("utf-8").split("\0") if p] if listed.returncode == 0 else []
    if not files:
        files = [p.relative_to(repo).as_posix() for p in repo.rglob("*.lean")
                 if not {".lake", ".git"} & set(p.relative_to(repo).parts)]
        files += [name for name in FINGERPRINT_PINS if (repo / name).is_file()]
    return sorted(set(files))


def content_fingerprint(repo: Path) -> str:
    """The fingerprint of the Lean content and of what each main theorem is checked with: its name, allowed
    axioms and Challenge in companion/correspondence.json. Its review status is not part of it. A tracked file
    that cannot be read (missing from the work tree, a link that leads nowhere, a submodule folder) counts as
    "unreadable" with its path. So a file missing from the work tree changes the fingerprint, but a link that also
    leads nowhere in a clean checkout, or a submodule entry, gives the same fingerprint as a clean checkout,
    whatever the submodule holds."""
    def digest(rel: str) -> str:
        try:
            return hashlib.sha256((repo / rel).read_bytes()).hexdigest()
        except OSError:
            return "unreadable"

    lines = "".join(f"{digest(rel)}  {rel}\n" for rel in content_files(repo))
    data, _ = read_correspondence(repo)
    settings = [[t.get("lean_name"), t.get("allowed_axioms"), t.get("challenge")]
                for t in (data or {}).get("theorems", []) if isinstance(t, dict)]
    lines += json.dumps(settings, sort_keys=True, ensure_ascii=False) + "  companion/correspondence.json\n"
    return hashlib.sha256(lines.encode("utf-8")).hexdigest()


def marked_names(paper: Path) -> list[str]:
    """The Lean names of every `% lax begin <name>` marker in paper/."""
    sys.path.insert(0, str(HERE))
    import site_lean
    names = set()
    for tex in sorted(paper.rglob("*.tex")):
        try:
            text = tex.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue  # check_tex reports the file
        for line in text.split("\n"):
            match = site_lean.MARKER.match(line)
            if match and match.group("name"):
                names.add(match.group("name"))
    return sorted(names)


def cmd_fingerprint(args: argparse.Namespace) -> int:
    repo = existing_repo(args.repo)
    if repo is None:
        return usage_error("fingerprint", f"{args.repo} is not a directory")
    emit(Report("fingerprint", "pass", [Check("fingerprint", "pass", content_fingerprint(repo))]))
    return 0


def cmd_facts(args: argparse.Namespace) -> int:
    repo = existing_repo(args.repo)
    if repo is None:
        return usage_error("facts", f"{args.repo} is not a directory")
    out, lean_bin = Path(args.out).absolute(), Path(args.lean_bin)
    if out.exists() or out.is_symlink():
        return usage_error("facts", f"{out} exists; give a new file")
    if not (lean_bin / "lake").is_file() or not (lean_bin / "lean").is_file():
        return usage_error("facts", f"{lean_bin} has no lake and lean")
    data, problems = read_correspondence(repo)
    shape = problems if data is None else theorem_shape_problems(data)
    if shape:
        return usage_error("facts", "; ".join(shape))
    problem = scan_problem(repo)
    if problem:
        emit(Report("facts", "fail", [Check("lean_facts", "fail", problem)]))
        return 1
    names = sorted(set(marked_names(repo / "paper")) | {t["lean_name"] for t in data["theorems"]})
    out.parent.mkdir(parents=True, exist_ok=True)
    check, _ = save_facts(repo, lean_bin, names, out, args.timeout)
    emit(Report("facts", check.status, [check]))
    return 0 if check.status == "pass" else 1


def save_facts(repo: Path, lean_bin: Path, names: list[str], out: Path, timeout: int | None) -> tuple[Check, dict]:
    """Read the facts of these Lean names from the built library into the new file ``out``; the check and the
    facts, none when Lean failed."""
    try:
        facts = lean_facts(repo, lean_bin, lean_libraries(repo), names, timeout)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        return Check("lean_facts", "fail", str(error)), {}
    problem = unresolved(names, facts)
    with open(out, "x", encoding="utf-8") as handle:
        json.dump({"schema_version": FACTS_SCHEMA, "fingerprint": content_fingerprint(repo), "names": names,
                   "facts": facts}, handle, ensure_ascii=False)
    return Check("lean_facts", "fail" if problem else "pass", problem or f"{len(names)} names found"), facts


RESULT_STATUS = {"passed": "pass", "accepted": "pass", "failed": "fail", "rejected": "fail"}


def result_check(name: str, result: dict) -> Check:
    """A step result as a check: passed is pass, failed is fail, anything else (not run) is not_run."""
    return Check(name, RESULT_STATUS.get(result.get("result", ""), "not_run"), str(result.get("reason", "")))


def git_head(repo: Path) -> str:
    """The commit checked out in ``repo``, or "" in a repository without commits."""
    proc = subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", "-q", "HEAD"], capture_output=True,
                          text=True, encoding="utf-8", timeout=60)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def cmd_lean_checks(args: argparse.Namespace) -> int:
    repo = existing_repo(args.repo)
    if repo is None:
        return usage_error("lean-checks", f"{args.repo} is not a directory")
    out, lean_bin = Path(args.out).absolute(), Path(args.lean_bin)
    if out.exists() or out.is_symlink():
        return usage_error("lean-checks", f"{out} exists; give a new directory")
    if not (lean_bin / "lake").is_file() or not (lean_bin / "lean").is_file():
        return usage_error("lean-checks", f"{lean_bin} has no lake and lean")
    data, problems = read_correspondence(repo)
    shape = problems if data is None else theorem_shape_problems(data)
    if shape:
        return usage_error("lean-checks", "; ".join(shape))
    gate = load_module(LEAN_GATE, "_paper_companion_lean_gate")
    if gate is None:
        return usage_error("lean-checks", "the lean-strict-verification-gate runtime is not installed")
    sys.path.insert(0, str(HERE))
    import lean_checks as lc
    out.mkdir(parents=True)
    roots, lake_problems = lc.lakefile(repo)
    cache = None
    if args.mathlib_cache:
        # The workflow runs on a fresh clone; elsewhere .lake content that came with the folder looks like Lake's.
        lake_problems += [problem for problem in [lc.checkout_problem(repo)] if problem]
        if lake_problems:
            cache = lc.not_run("the lakefile check did not pass, so Lake was not run")
        else:
            # The checks are of the commit checked out: Lake must not change it, or its Lean files.
            before = (git_head(repo), content_fingerprint(repo))
            cache = lc.mathlib_cache(repo, lean_bin, out / "cache.log")
            if (git_head(repo), content_fingerprint(repo)) != before:
                cache = lc.failed("lake exe cache get changed the commit checked out or its Lean files")
    library, library_problems = lc.library_modules(repo, roots, gate)
    theorems = data["theorems"]
    main = [t["lean_name"] for t in theorems]
    names = sorted(set(marked_names(repo / "paper")) | set(main))
    scan, records = lc.scan(repo, library, lake_problems + library_problems + lc.shadowed_roots(repo, roots), gate)
    (out / "scan.json").write_text(json.dumps(records, indent=1), encoding="utf-8")
    if scan["result"] != "passed":
        build = sorry = lc.not_run("the scan did not pass, so nothing was compiled")
    elif cache is not None and cache["result"] != "passed":
        build = sorry = lc.not_run("lake exe cache get did not pass, so nothing was compiled")
    else:
        build, sorry = lc.build(repo, lean_bin, out / "build.log")
        try:
            extra = sorted(gate.built_module_names(repo) - set(lc.repo_modules(repo)))
        except gate.StableReadError as error:
            # The gate reads build outputs only below a .lake that is no link.
            extra = []
            if build["result"] == "passed":
                build = lc.failed(f"the build outputs could not be read: {error}")
                if sorry["result"] == "passed":
                    sorry = lc.not_run("the build did not pass")
        if build["result"] == "passed" and extra:
            build = lc.failed("Lake built modules the scan did not read, or .lake/build holds old ones: "
                              + ", ".join(extra[:10]) + (f", and {len(extra) - 10} more" if len(extra) > 10 else ""))
            if sorry["result"] == "passed":
                sorry = lc.not_run("the build did not pass")
    if build["result"] == "passed":
        facts_check, facts = save_facts(repo, lean_bin, names, out / "facts.json", None)
        # The declarations of a marked module have results of their own, which its declaration pages show.
        members = lc.module_members(facts)
        known = {**members, **facts}
        scope = lc.audit_scope(repo, library, known, gate)
        try:
            own = lc.lean_axioms(repo, lean_bin, roots, sorted(set(main) | {n for m in scope.modules
                                                                             for n in scope.names[m]}),
                                 out / "axioms.txt")
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            reason = f"the axioms could not be read from the declarations: {error}"
            axioms = {name: lc.not_run(reason) for name in main}
            audit, audited = lc.not_run(reason), set()
        else:
            axioms = lc.main_axioms(theorems, own)
            audit, audited = lc.axiom_audit(repo, lean_bin, gate, LEAN_GATE, scope, own, out)
        kernel, replayed = lc.kernel_check(repo, lean_bin, LEAN_GATE, scope, out)
        per_name = lc.name_results(sorted(set(names) | set(members)), known, scope, audit, audited, kernel, replayed)
        unchecked = lc.unchecked(scope)
    else:
        skipped = lc.not_run("the build did not pass")
        facts_check = Check("lean_facts", "not_run", "the build did not pass")
        axioms = {name: dict(skipped) for name in main}
        audit = kernel = skipped
        per_name = {name: {"axiom-audit": dict(skipped), "kernel-check": dict(skipped)} for name in names}
        unchecked = []
    record = {"scan": scan, "build": build, "sorry": sorry, "axioms": axioms, "axiom-audit": audit,
              "kernel-check": kernel, "names": per_name, "not_checked_individually": unchecked}
    (out / "verify-lean.json").write_text(json.dumps(record, indent=1, ensure_ascii=False), encoding="utf-8")
    (out / "run.json").write_text(json.dumps(lc.run_record(content_fingerprint(repo), git_head(repo), "lean-checks"),
                                             indent=1), encoding="utf-8")
    if not theorems:
        axioms_check = Check("axioms", "fail", "companion/correspondence.json lists no main theorem")
    else:
        parts = [(name, result_check(name, r)) for name, r in axioms.items()]
        worst = overall([c for _, c in parts])
        axioms_check = Check("axioms", {"incomplete": "not_run"}.get(worst, worst), "; ".join(
            f"{name}: {c.detail or ', '.join(axioms[name].get('axioms', [])) or 'no axiom'}" for name, c in parts))
    checks = ([result_check("mathlib_cache", cache)] if cache is not None else []) + [
        result_check("scan", scan), result_check("build", build), result_check("sorry", sorry), facts_check,
        axioms_check, result_check("axiom_audit", audit), result_check("kernel_check", kernel)]
    status = overall(checks)
    emit(Report("lean-checks", status, checks))
    return 0 if status == "pass" else 1


def cmd_judge(args: argparse.Namespace) -> int:
    repo = existing_repo(args.repo)
    if repo is None:
        return usage_error("judge", f"{args.repo} is not a directory")
    data, problems = read_correspondence(repo)
    shape = problems if data is None else theorem_shape_problems(data)
    if shape:
        return usage_error("judge", "; ".join(shape))
    if not LEAN_GATE.is_file():
        return usage_error("judge", "the lean-strict-verification-gate runtime is not installed")
    sys.path.insert(0, str(HERE))
    import lean_checks as lc
    if args.memory_limit and not lc.MEMORY_LIMIT.fullmatch(args.memory_limit):
        return usage_error("judge", "--memory-limit must be off, or a whole number followed by K, M or G")
    out = Path(args.out).absolute()
    out.mkdir(parents=True, exist_ok=True)
    store = Path(args.store).absolute() if args.store else None
    input_dir = Path(args.input).absolute() if args.input else None
    toolchain = (repo / "lean-toolchain").read_text(encoding="utf-8").strip() if (repo / "lean-toolchain").is_file() else ""
    limits = ["--timeout", args.timeout, "--memory-limit", args.memory_limit, "--min-free-disk", args.min_free_disk]
    if args.lean_threads:
        limits += ["--lean-threads", args.lean_threads]
    rows, checks = [], []
    with tempfile.TemporaryDirectory(prefix="paper-companion-judge-") as work:
        for index, theorem in enumerate(data["theorems"], start=1):
            name, challenge = theorem["lean_name"], theorem.get("challenge") or {}
            rows.append([name, challenge.get("path", ""), challenge.get("sha256", ""),
                         challenge.get("solution_module", ""), " ".join(theorem["allowed_axioms"])])
            if challenge and not (args.timeout and args.memory_limit and args.min_free_disk):
                result = lc.verdict(name, "not run", "the comparator limits are not set")
                (out / f"{index}-comparator.json").write_text(json.dumps(result) + "\n", encoding="utf-8")
            else:
                try:
                    result = lc.judge_theorem(LEAN_GATE, repo, theorem, store=store, input_dir=input_dir,
                                              toolchain=toolchain, limits=limits, memory_limit=args.memory_limit,
                                              work=Path(work), index=index, out=out)
                except (OSError, ValueError, subprocess.SubprocessError) as error:
                    result = lc.verdict(name, "not run", f"the judge stopped: {error}")
                    (out / f"{index}-comparator.json").write_text(json.dumps(result) + "\n", encoding="utf-8")
            status = str(result.get("comparator_status"))
            why = ": ".join(str(x) for x in (result.get("comparator_rejection_kind"),
                                             result.get("reason") or result.get("comparator_detail")) if x)
            checks.append(Check(name, {"accepted": "pass", "rejected": "fail"}.get(status, "not_run"),
                                f"{status} ({why})" if why else status))
    # bash's read joins empty tab-separated fields, so an empty field is written as "-".
    (out / "theorems.tsv").write_text("".join("\t".join(f or "-" for f in row) + "\n" for row in rows), encoding="utf-8")
    (out / "run.json").write_text(json.dumps(lc.run_record(content_fingerprint(repo), git_head(repo), "judge"),
                                             indent=1), encoding="utf-8")
    ok = bool(checks) and all(c.status == "pass" for c in checks)
    emit(Report("judge", "pass" if ok else overall(checks) if checks else "fail",
                checks or [Check("theorems", "fail", "companion/correspondence.json lists no main theorem")]))
    return 0 if ok else 1


def _run_record(directory: Path | None, fingerprint: str, workflow: str) -> tuple[dict | None, str]:
    """The run.json of a workflow's results when it belongs to this Lean content, or None and why."""
    if directory is None:
        return None, f"no {workflow} result was given"
    try:
        run = json.loads((directory / "run.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError) as error:
        return None, f"{workflow}: no readable run.json ({error})"
    if run.get("content_fingerprint") != fingerprint:
        return None, f"{workflow}: the results belong to other Lean content"
    # A pull request can change the workflow it runs, so its results are never used, even from a fork
    # whose branch is named main. Only people with write access start push and workflow_dispatch runs.
    if run.get("where") == "github-actions" and run.get("event") not in ("push", "workflow_dispatch"):
        return None, f"{workflow}: the results come from a {run.get('event') or 'unnamed'} run, which is never used"
    return run, ""


def _comparator_check(directory: Path, name: str) -> dict:
    """The bounded comparator result of one theorem from the comparator workflow's files."""
    rows = (directory / "theorems.tsv").read_text(encoding="utf-8").splitlines() if (directory / "theorems.tsv").is_file() else []
    index = next((i for i, row in enumerate(rows, start=1) if row.split("\t")[0] == name), None)
    path = directory / f"{index}-comparator.json" if index else None
    text = path.read_text(encoding="utf-8").strip() if path and path.is_file() else ""
    try:
        record = json.loads(text) if text else {}
    except ValueError:
        record = {}
    status = record.get("comparator_status")
    if status in ("accepted", "rejected"):
        check = {"check": "comparator", "result": status}
        receipt = record.get("receipt") if isinstance(record.get("receipt"), dict) else {}
        if re.fullmatch(r"[0-9a-f]{64}", str(receipt.get("sha256", ""))):
            check["receipt_sha256"] = receipt["sha256"]
        if status == "rejected":
            check["reason"] = str(record.get("comparator_detail") or "")[:300]
            if record.get("comparator_rejection_kind"):
                check["rejection_kind"] = str(record["comparator_rejection_kind"])
        return check
    if not record:
        return {"check": "comparator", "result": "missing", "reason": "the comparator run has no result for it"}
    reason = record.get("reason") or record.get("comparator_detail") or f"comparator status {status}"
    return {"check": "comparator", "result": "not run", "reason": str(reason)[:300]}


def cmd_verification(args: argparse.Namespace) -> int:
    repo = existing_repo(args.repo)
    if repo is None:
        return usage_error("verification", f"{args.repo} is not a directory")
    out = Path(args.out).absolute()
    if out.exists() or out.is_symlink():
        return usage_error("verification", f"{out} exists; give a new file")
    data, problems = read_correspondence(repo)
    if data is None or problems:
        return usage_error("verification", "; ".join(problems))
    fingerprint = content_fingerprint(repo)
    lean_dir = Path(args.verify_lean) if args.verify_lean else None
    cmp_dir = Path(args.comparator) if args.comparator else None
    lean_run, lean_why = _run_record(lean_dir, fingerprint, "verify-lean")
    cmp_run, cmp_why = _run_record(cmp_dir, fingerprint, "comparator")
    lean = {}
    if lean_run is not None:
        try:
            lean = json.loads((lean_dir / "verify-lean.json").read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError) as error:
            lean_run, lean_why = None, f"verify-lean: no readable verify-lean.json ({error})"
    def lean_results(name: str, main: bool) -> list[dict]:
        # The scan, the build and sorry are results of the whole library; the axioms are those of a main
        # theorem; the gate's axiom audit and kernel replay are the name's own results when they passed for
        # the library, and otherwise the library's.
        names = ["scan", "build", "sorry", *(["axioms"] if main else []), "axiom-audit", "kernel-check"]
        if lean_run is None:
            return [{"check": c, "result": "missing", "reason": lean_why} for c in names]
        own = {**((lean.get("names") or {}).get(name) or {}), "axioms": (lean.get("axioms") or {}).get(name)}
        found = [(c, lean.get(c) if c in ("scan", "build", "sorry") else own.get(c)) for c in names]
        return [{"check": c, **{k: v for k, v in (entry or {"result": "missing", "reason": "not recorded"}).items()
                                if k in ("result", "reason")}} for c, entry in found]

    theorems = []
    for theorem in data["theorems"]:
        name = theorem["lean_name"]
        checks = lean_results(name, True)
        if theorem.get("challenge") is None:
            checks.append({"check": "comparator", "result": "no frozen statement"})
        elif cmp_run is None:
            checks.append({"check": "comparator", "result": "missing", "reason": cmp_why})
        else:
            checks.append(_comparator_check(cmp_dir, name))
        record = {"lean_name": name, "checks": checks, "review_status": theorem["review"]["status"]}
        axioms = ((lean.get("axioms") or {}).get(name) or {}).get("axioms")
        if isinstance(axioms, list):
            record["axioms"] = axioms
        theorems.append(record)
    git = lambda *a: subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True, encoding="utf-8",
                                    timeout=60).stdout.strip()
    env = os.environ
    if env.get("GITHUB_ACTIONS") == "true":
        run = {"where": "github-actions", "repository": env.get("GITHUB_REPOSITORY", ""), "commit": env.get("GITHUB_SHA", ""),
               "event": env.get("GITHUB_EVENT_NAME", ""), "workflow": env.get("GITHUB_WORKFLOW_REF", ""),
               "run_id": env.get("GITHUB_RUN_ID", ""), "run_attempt": env.get("GITHUB_RUN_ATTEMPT", "")}
    else:
        run = {"where": "author-machine", "repository": git("remote", "get-url", "origin"),
               "commit": git("rev-parse", "--verify", "-q", "HEAD")}
    if not re.fullmatch(r"[0-9a-f]{40}", run["commit"]):
        return usage_error("verification", "the repository has no commit to describe")
    try:
        toolchain = (repo / "lean-toolchain").read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as error:
        return usage_error("verification", f"lean-toolchain could not be read: {error}")
    try:
        packages = manifest_packages(repo / "lake-manifest.json")
    except (OSError, ValueError):
        packages = []  # lean-checks reports the manifest
    mathlib = next((str(p.get("rev", "")) for p in packages if p.get("name") == "mathlib"), "")
    content = {"fingerprint": fingerprint,
               "challenges": {t["challenge"]["path"]: t["challenge"]["sha256"] for t in data["theorems"] if t.get("challenge")},
               "lean_toolchain": toolchain,
               "mathlib_commit": mathlib, "aas_commit": (lean_run or cmp_run or {}).get("aas_commit", "")}
    sources = [{k: str(r.get(k, "")) for k in ("workflow", "run_id", "run_attempt", "commit", "event", "runner")}
               for r in (lean_run, cmp_run) if r is not None]
    main = {t["lean_name"] for t in data["theorems"]}
    # Every name lean-checks recorded (the marked ones and the declarations of marked modules), and the marked
    # names it has no result for.
    listed = set(marked_names(repo / "paper")) | set(lean.get("names") or {})
    declarations = [{"lean_name": n, "checks": lean_results(n, False)} for n in sorted(listed) if n not in main]
    unchecked = [str(n) for n in lean.get("not_checked_individually", [])] if lean_run is not None else []
    record = {"schema_version": VERIFICATION_SCHEMA, "run": run, "content": content, "sources": sources,
              "theorems": theorems, "declarations": declarations, "unchecked_declarations": unchecked}
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "x", encoding="utf-8") as handle:
        json.dump(record, handle, indent=1, ensure_ascii=False)
    def where(found: dict) -> str:
        return f"run {found['run_id']}" if found.get("run_id") else f"{found.get('workflow', '')} on the author's machine"

    checks = [Check("verify_lean_results", "pass" if lean_run else "warn", lean_why or where(lean_run)),
              Check("comparator_results", "pass" if cmp_run else "warn", cmp_why or where(cmp_run))]
    emit(Report("verification", overall(checks), checks))
    return 0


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
    lean_bin, node_modules = (Path(args.lean_bin) if args.lean_bin else None), Path(args.node_modules)
    facts_file = None
    if args.facts:
        try:
            facts_file = json.loads(Path(args.facts).read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError) as error:
            return usage_error("preview", f"the facts file cannot be read: {error}")
        if not isinstance(facts_file, dict) or facts_file.get("schema_version") != FACTS_SCHEMA:
            return usage_error("preview", f"the facts file is not {FACTS_SCHEMA}")
    elif lean_bin is None:
        return usage_error("preview", "give --lean-bin, or --facts with the file the verify-lean workflow saved")
    if lean_bin is not None and (not (lean_bin / "lake").is_file() or not (lean_bin / "lean").is_file()):
        return usage_error("preview", f"{lean_bin} has no lake and lean")
    if facts_file is None:
        problem = scan_problem(repo)
        if problem:
            emit(Report("preview", "fail", [Check("lean_facts", "fail", problem)]))
            return 1
    if not all((node_modules / name).is_dir() for name in ("shiki", "pdfjs-dist", "katex")):
        return usage_error("preview", f"{node_modules} lacks shiki, pdfjs-dist or katex")
    pandoc, dot = shutil.which("pandoc"), shutil.which("dot")
    if pandoc is None:
        return usage_error("preview", "pandoc is not on PATH; the visual view converts LaTeX with it")
    if dot is None:
        return usage_error("preview", "Graphviz (dot) is not on PATH; the visual view draws its map with it")
    verification = None
    if args.verification:
        try:
            verification = json.loads(Path(args.verification).read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError) as error:
            return usage_error("preview", f"the verification record cannot be read: {error}")
        if not isinstance(verification, dict) or verification.get("schema_version") != VERIFICATION_SCHEMA:
            return usage_error("preview", f"the verification record is not {VERIFICATION_SCHEMA}")
        if verification.get("content", {}).get("fingerprint") != content_fingerprint(repo):
            return usage_error("preview", "the verification record belongs to other Lean content")
    data, problems = read_correspondence(repo)
    if data is None:
        return usage_error("preview", "; ".join(problems))
    sys.path.insert(0, str(HERE))
    import site_build
    import site_lean
    import site_visual
    compile_tree = site_lean.load_compile_tree()
    if compile_tree is None:
        return usage_error("preview", "the annotated-review runtime (latex_annotator.py) is not installed")
    paper = repo / "paper"
    root, why = paper_root(paper)
    if root is None:
        return usage_error("preview", why)
    roots = [root]
    checks: list[Check] = []
    with tempfile.TemporaryDirectory(prefix="paper-companion-") as scratch, source_date(repo) as epoch:
        work = work_dir or Path(scratch)
        work.mkdir(parents=True, exist_ok=True)
        checks.append(Check("build_date", "pass" if epoch else "warn",
                            f"SOURCE_DATE_EPOCH={epoch}" if epoch else "no commit: the PDF carries the time of the build"))
        left_out = build_outputs(paper)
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
            found = site_visual.extract(work / "public", roots[0])
        except (ValueError, OSError, UnicodeDecodeError) as error:
            checks.append(Check("visual_records", "fail", str(error)))
            emit(Report("preview", "fail", checks))
            return 1
        visual_dir = repo / "companion" / "visual"
        problems = found["problems"] + site_visual.compare_records(visual_dir, site_visual.records(found))
        if problems:
            checks.append(Check("visual_records", "fail", "; ".join(problems) + f"; {VISUAL_REFRESH}"))
            emit(Report("preview", "fail", checks))
            return 1
        checks.append(Check("visual_records", "warn" if found["notes"] else "pass",
                            "; ".join(found["notes"]) or f"{len(found['items'])} numbered results match companion/visual/"))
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
            done, failed = site_visual.convert(found, aux, site_visual.stored_macros(visual_dir), pandoc,
                                               node_modules, work, args.timeout)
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
        names = sorted({m["name"] for m in positions["marks"]} | {t["lean_name"] for t in data["theorems"]})
        try:
            if facts_file is not None:
                if facts_file.get("fingerprint") != content_fingerprint(repo):
                    raise ValueError("the facts file belongs to other Lean content")
                facts = facts_file.get("facts") or {}
            else:
                facts = lean_facts(repo, lean_bin, lean_libraries(repo), names, args.timeout)
            code = highlight(attach_sources(repo, facts), node_modules, work, args.timeout)
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            checks.append(Check("lean_facts", "fail", str(error)))
            emit(Report("preview", "fail", checks))
            return 1
        problem = unresolved(names, facts)
        checks.append(Check("lean_facts", "fail" if problem else "pass", problem or f"{len(names)} names found"))
        url, commit = git_source(repo)
        meta = {"title": data["paper"]["title"], "arxiv_id": data["paper"].get("arxiv_id", ""),
                "authors": citation_authors(repo),
                "repository_url": args.repository_url or url, "commit": args.commit or commit,
                "built": site_build.built_now()}
        review = {t["lean_name"]: t["review"]["status"] for t in data["theorems"]}
        written = site_build.write_site(out, positions=positions, pdf=Path(positions["pdf"]), infos=facts, code=code,
                                        meta=meta, verification=verification, review=review,
                                        pdfjs=node_modules / "pdfjs-dist", results=len(found["items"]))
        written += site_visual.write_pages(out, found=found, aux=aux, done=done, failed=failed,
                                           marks=positions["marks"], meta=meta, verification=verification,
                                           review=review, svg=svg, arrows=arrows)
        checks.append(Check("site", "pass", f"{len(written)} files in {out}"))
        changed = site_visual.fragments_on_pages(out, found, done)
        checks.append(Check("visual_fragments", "fail" if changed else "pass", "; ".join(changed) if changed else
                            "every converted statement, proof and title is on its page as converted"))
        mismatches = site_visual.pages_against_records(out, repo / "companion" / "visual", work / "public", roots[0],
                                                       facts, verification, review)
        more = f"; and {len(mismatches) - 20} more" if len(mismatches) > 20 else ""
        checks.append(Check("pages_match_records", "fail" if mismatches else "pass",
                            "; ".join(mismatches[:20]) + more if mismatches else
                            "badges, check results, quoted TeX and Lean statements agree with the records"))
        notice = repo / "THIRD_PARTY_LICENSES.txt"
        listing = (site_build.third_party_problems(out, notice.read_text(encoding="utf-8"), node_modules)
                   if notice.is_file() else ["THIRD_PARTY_LICENSES.txt is missing"])
        checks.append(Check("third_party", "fail" if listing else "pass", "; ".join(listing) if listing else
                            "THIRD_PARTY_LICENSES.txt lists every published third-party file and the locked pdf.js"))
        broken = site_build.link_problems(out, meta["repository_url"])
        more = f"; and {len(broken) - 20} more" if len(broken) > 20 else ""
        checks.append(Check("links", "fail" if broken else "pass", "; ".join(broken[:20]) + more if broken else
                            "every link inside the site resolves, and every link to the source names a full commit"))
        checks.append(Check("verification", "pass" if verification else "warn",
                            "record given" if verification else "no verification record: cards say the checks did not run"))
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
    sys.path.insert(0, str(HERE))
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


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="paper_companion", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init", help="plan, or with --apply add, the template files a paper repository lacks")
    init.add_argument("--repo", required=True)
    for name, (_, meaning) in VALUE_RULES.items():
        init.add_argument("--" + name.lower().replace("_", "-"), default="", help=meaning)
    init.add_argument("--apply", action="store_true", help="write the planned files; existing files are kept")
    check = sub.add_parser("check", help="checks of a paper repository; with --lean-bin, the workflows' steps too")
    check.add_argument("--repo", required=True)
    check.add_argument("--lean-bin", help="the bin directory of the pinned Lean toolchain: run lean-checks, judge, "
                                          "verification and preview on this machine")
    check.add_argument("--out", help="with --lean-bin: a new directory for their results")
    check.add_argument("--store", help="the trusted Mathlib store of the comparator gate; needed by judge")
    check.add_argument("--comparator-timeout", help="seconds of each freeze and judge run; needed by judge")
    check.add_argument("--comparator-memory", help="memory limit of each run, such as 8G; needed by judge")
    check.add_argument("--comparator-min-free-disk", help="free disk each run needs, such as 2G; needed by judge")
    check.add_argument("--comparator-lean-threads", help="threads of Lean in each judge run; default: the gate's")
    check.add_argument("--node-modules", help="the node_modules of tools/paper-companion; needed by preview")
    check.add_argument("--browser", help="a Chromium to try the built site in; needed by interactions")
    sub.add_parser("ready", help="the checklist before publication").add_argument("--repo", required=True)
    preview = sub.add_parser("preview", help="build the site into a new directory")
    preview.add_argument("--repo", required=True)
    preview.add_argument("--out", required=True, help="a directory that does not exist yet")
    preview.add_argument("--lean-bin", help="the bin directory of the pinned Lean toolchain; not needed with --facts")
    preview.add_argument("--facts", help="the facts of the marked Lean names, saved by the facts command")
    preview.add_argument("--node-modules", required=True,
                         help="node_modules installed from tools/paper-companion/package-lock.json")
    preview.add_argument("--verification", help="a verification.json from the workflows; without it no check is shown")
    preview.add_argument("--repository-url", default="", help="https address of the repository; default: git origin")
    preview.add_argument("--commit", default="", help="the commit the pages describe; default: git HEAD")
    preview.add_argument("--work", help="keep the intermediate files in this directory")
    preview.add_argument("--reference-pdf", help="the author's PDF of the paper, built from the same source with the "
                                                 "same TeX installation, to compare the public build with, page by "
                                                 "page; a PDF built elsewhere, such as arXiv's, which also stamps "
                                                 "page 1, differs at least on page 1")
    preview.add_argument("--timeout", type=int, default=1800, help="seconds for each Lean or Node step")
    sub.add_parser("fingerprint", help="the fingerprint of the Lean content that check results belong to"
                   ).add_argument("--repo", required=True)
    facts = sub.add_parser("facts", help="save the facts of the marked Lean names for a later preview")
    facts.add_argument("--repo", required=True)
    facts.add_argument("--lean-bin", required=True, help="the bin directory of the pinned Lean toolchain")
    facts.add_argument("--out", required=True, help="a file that does not exist yet")
    facts.add_argument("--timeout", type=int, default=1800, help="seconds for the Lean step")
    verification = sub.add_parser("verification", help="gather the workflows' results into verification.json")
    verification.add_argument("--repo", required=True)
    verification.add_argument("--verify-lean", help="the files the verify-lean workflow saved")
    verification.add_argument("--comparator", help="the files the comparator workflow saved")
    verification.add_argument("--out", required=True, help="a file that does not exist yet")
    checks = sub.add_parser("lean-checks", help="scan, build and audit the library, as the verify-lean workflow does")
    checks.add_argument("--repo", required=True)
    checks.add_argument("--lean-bin", required=True, help="the bin directory of the pinned Lean toolchain")
    checks.add_argument("--out", required=True, help="a directory that does not exist yet")
    checks.add_argument("--mathlib-cache", action="store_true",
                        help="run `lake exe cache get` after the lakefile check and before the scan, as the "
                             "verify-lean workflow does")
    interactions = sub.add_parser("interactions", help="try a built site in a headless Chromium")
    interactions.add_argument("--site", required=True, help="the directory preview wrote")
    interactions.add_argument("--browser", required=True, help="Chromium or Chrome: a path or a name on PATH")
    judge = sub.add_parser("judge", help="freeze and judge each main theorem, as the comparator workflow does")
    judge.add_argument("--repo", required=True)
    judge.add_argument("--store", default="", help="the trusted Mathlib store; without it, no theorem is judged")
    judge.add_argument("--input", default="", help="the solution directory that assemble-input wrote")
    judge.add_argument("--out", required=True, help="the directory of the results")
    judge.add_argument("--timeout", default="", help="seconds of each freeze and judge run")
    judge.add_argument("--memory-limit", default="", help="memory limit of each run, such as 8G")
    judge.add_argument("--min-free-disk", default="", help="free disk each run needs, such as 2G")
    judge.add_argument("--lean-threads", default="", help="threads of Lean in each run; default: the gate's")
    assemble = sub.add_parser("assemble-input", help="the solution directory the comparator gate reads")
    assemble.add_argument("--repo", required=True)
    assemble.add_argument("--store", required=True, help="the trusted Mathlib store whose packages stay out")
    assemble.add_argument("--out", required=True, help="a directory that does not exist yet")
    assemble.add_argument("--module", action="append", required=True,
                          help="a solution module whose import closure the directory holds; repeatable")
    assemble.add_argument("--fetch", action="store_true",
                          help="fetch a dependency at its pinned commit when .lake/packages has no checkout of it")
    return p


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    handlers = {"init": cmd_init, "check": cmd_check, "ready": cmd_ready, "preview": cmd_preview,
                "fingerprint": cmd_fingerprint, "facts": cmd_facts, "verification": cmd_verification,
                "assemble-input": cmd_assemble_input, "lean-checks": cmd_lean_checks, "judge": cmd_judge,
                "interactions": cmd_interactions}
    return handlers[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
