"""Runtime helper of the paper-companion lane.

The lane builds a companion repository for a mathematics paper: the paper, an
ordinary Lean project, GitHub Actions that check the Lean, and a two-part GitHub
Pages site. This first version has four commands:

- ``init``: plan, then with ``--apply`` add, the template files that a paper
  repository lacks. Existing files are never overwritten.
- ``check``: offline checks of a paper repository. The TeX check calls the TeX
  filter of the lax-formalization lane unchanged. Checks that this version does
  not implement are reported as ``not_run``, never as ``pass``.
- ``ready``: the checklist before publication. It reports ``ready`` only when
  every item passes; items this version cannot check are ``not_run``.
- ``preview``: not implemented in this version; it says so.
- ``assemble-input``: the solution directory the comparator gate reads: the
  paper's .lean files with the sources of every pinned dependency that the
  trusted Mathlib store does not hold, each at the commit lake-manifest.json
  pins, under its module path.

Every command prints one JSON object. Exit codes: 0 when nothing failed (and,
for ``ready``, when every item passed), 1 otherwise, 2 for a usage error, 3 for
a command that this version does not implement.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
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
    missing = sorted({n for src, _ in plan for n in placeholders_of(src) if not values.get(n)})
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
            text = fill_text(src.read_text(encoding="utf-8"), values, src.suffix in QUOTED_SUFFIXES)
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


def check_tex(paper: Path) -> Check:
    sources = sorted(p for p in paper.rglob("*.tex") if p.is_file()) if paper.is_dir() else []
    if not sources:
        return Check("tex_filter", "fail", "no .tex file in paper/")
    tex_filter = load_tex_filter()
    if tex_filter is None:
        return Check("tex_filter", "not_run", "the lax-formalization runtime (tex_sanitize.py) is not installed")
    refused = []
    for tex in sources:
        try:
            tex_filter.sanitize_tex(tex.read_text(encoding="utf-8"))
        except (ValueError, UnicodeDecodeError) as error:
            refused.append(f"{tex.relative_to(paper).as_posix()}: {error}")
    if refused:
        return Check("tex_filter", "fail", "; ".join(refused))
    return Check("tex_filter", "pass", f"{len(sources)} files accepted by the lax-formalization TeX filter")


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
        axioms = theorem.get("allowed_axioms")
        if not isinstance(axioms, list) or not set(axioms) <= STANDARD_AXIOMS:
            problems.append(f"{where}.allowed_axioms must be a subset of {sorted(STANDARD_AXIOMS)}")
        review = theorem.get("review")
        if not isinstance(review, dict) or review.get("status") not in REVIEW_STATUSES:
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
    for name in ("lean_build", "sorry_and_warnings", "axiom_audit", "comparator", "pdf_and_site"):
        checks.append(Check(name, "not_run", NOT_IMPLEMENTED))
    return checks


def overall(checks: list[Check]) -> str:
    if any(c.status == "fail" for c in checks):
        return "fail"
    return "incomplete" if any(c.status == "not_run" for c in checks) else "pass"


def existing_repo(value: str) -> Path | None:
    repo = Path(value).absolute()
    return repo if repo.is_dir() else None


def cmd_check(args: argparse.Namespace) -> int:
    repo = existing_repo(args.repo)
    if repo is None:
        return usage_error("check", f"{args.repo} is not a directory")
    checks = repo_checks(repo)
    status = overall(checks)
    emit(Report("check", status, checks))
    return 1 if status == "fail" else 0


def cmd_ready(args: argparse.Namespace) -> int:
    repo = existing_repo(args.repo)
    if repo is None:
        return usage_error("ready", f"{args.repo} is not a directory")
    check_status = overall(repo_checks(repo))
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
    data = json.loads(path.read_text(encoding="utf-8"))
    packages = data.get("packages")
    if not isinstance(packages, list):
        raise ValueError(f"{path}: no packages list")
    return packages


def package_name(entry: dict) -> str:
    """A manifest name without Lake's «» escape."""
    return str(entry.get("name", "")).strip("«»")


def git_output(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                          check=True, timeout=600).stdout.strip()


def package_source(repo: Path, entry: dict, fetch_root: Path | None) -> Path:
    """The source tree of a pinned git dependency at its pinned commit; raise ValueError otherwise.

    .lake/packages/<name> is used when it is a clean git work tree at the pinned
    commit. Otherwise, with ``fetch_root``, the commit is fetched there, shallow.
    """
    rev, url, name = entry.get("rev", ""), entry.get("url", ""), package_name(entry)
    if entry.get("type") != "git" or not re.fullmatch(r"[0-9a-f]{40}", str(rev)):
        raise ValueError(f"{name}: only a git dependency pinned to a full commit can be copied")
    local = repo / ".lake" / "packages" / name
    if local.is_dir():
        try:
            if git_output("rev-parse", "HEAD", cwd=local) == rev and not git_output(
                "status", "--porcelain", "--untracked-files=no", cwd=local
            ):
                return local
        except (OSError, subprocess.SubprocessError):
            pass
    if fetch_root is None:
        raise ValueError(f"{name}: .lake/packages/{name} is not a clean checkout of {rev}; use --fetch")
    target = fetch_root / name
    target.mkdir(parents=True)
    git_output("init", "-q", cwd=target)
    git_output("fetch", "-q", "--depth", "1", url, rev, cwd=target)
    git_output("checkout", "-q", "FETCH_HEAD", cwd=target)
    if git_output("rev-parse", "HEAD", cwd=target) != rev:
        raise ValueError(f"{name}: the fetched commit is not {rev}")
    return target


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
            for entry in imported:
                root = package_source(repo, entry, Path(fetched) if args.fetch else None)
                sources.append((package_name(entry), root, {".lake", ".git"}))
                checks.append(Check(f"package {package_name(entry)}", "pass", entry["rev"]))
            closure: dict[str, tuple[str, Path]] = {}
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
                stripped, _ = gate._strip_comments_and_strings(found[0][1].read_text(encoding="utf-8"))
                todo.extend(gate.imported_modules(stripped))
            out.mkdir(parents=True)
            for module, (_, path) in closure.items():
                target = out.joinpath(*module.split(".")[:-1], module.split(".")[-1] + ".lean")
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, target)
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


def cmd_preview(args: argparse.Namespace) -> int:
    emit(Report(args.command, "not_implemented", [Check(args.command, "not_run", NOT_IMPLEMENTED)]))
    return 3


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="paper_companion", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init", help="plan, or with --apply add, the template files a paper repository lacks")
    init.add_argument("--repo", required=True)
    for name, (_, meaning) in VALUE_RULES.items():
        init.add_argument("--" + name.lower().replace("_", "-"), default="", help=meaning)
    init.add_argument("--apply", action="store_true", help="write the planned files; existing files are kept")
    for name, text in (("check", "offline checks of a paper repository"),
                       ("ready", "the checklist before publication"),
                       ("preview", NOT_IMPLEMENTED)):
        sub.add_parser(name, help=text).add_argument("--repo", required=True)
    assemble = sub.add_parser("assemble-input", help="the solution directory the comparator gate reads")
    assemble.add_argument("--repo", required=True)
    assemble.add_argument("--store", required=True, help="the trusted Mathlib store whose packages stay out")
    assemble.add_argument("--out", required=True, help="a directory that does not exist yet")
    assemble.add_argument("--module", action="append", required=True,
                          help="a solution module whose import closure the directory holds; repeatable")
    assemble.add_argument("--fetch", action="store_true",
                          help="fetch a dependency at its pinned commit when .lake/packages has no clean checkout")
    return p


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    handlers = {"init": cmd_init, "check": cmd_check, "ready": cmd_ready, "preview": cmd_preview,
                "assemble-input": cmd_assemble_input}
    return handlers[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
