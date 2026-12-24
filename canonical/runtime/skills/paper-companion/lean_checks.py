"""Lean checks of a paper's library, and comparator runs of its main theorems.

The commands lean-checks, judge and check of paper_companion.py are made of these steps, so the verify-lean and
comparator workflows of the template and the author's check on their own machine run the same code, in the order
of the companion design (Appendix A, items 21 to 26 and 32 to 35).

Nothing of the repository is compiled or run before its scan, and the scan reads everything Lake will compile.
To that end lakefile.toml is read by a narrow grammar: [[lean_lib]] entries with a name and roots, [[require]]
entries pinned to a git commit, [leanOptions], and a few descriptive keys. Any key that makes Lake compile or
run what the scan does not read (srcDir, globs, buildDir, extra Lean or link arguments, executables, path
dependencies, native modules), any other form, a lakefile.lean anywhere, and build outputs committed to the
repository are findings of the scan. Only then may `lake exe cache get` fetch Mathlib's prebuilt files.

The scan is that of the lean-strict-verification-gate: the library's modules (the import closure, inside the
repository, of the roots of its [[lean_lib]] entries) and its Meta/AxiomsAudit.lean as a final candidate, every
file of each Challenge directory audit/<Theorem>/ as a stub. The imports a file may name come from a rule, never
from the files scanned: Lean's own roots, the module roots of the packages lake-manifest.json pins, and the
library's own modules; for a Challenge, Lean's roots, the module roots of Mathlib and of the packages Mathlib
pins (the roots of the trusted store, which the gate's challenge-freeze allows), and the Challenge's own files.
The gate receives exactly the imported names the rule allows. Then the library is built with
`lake build -q --iofail`, which fails on any warning or info message, and fails too when Lake built a module the
scan did not read. The axioms of each main theorem, and of every audited name, are read from the declarations
themselves by site/companion_axioms.lean, which walks them as Lean.CollectAxioms does: never from printed text,
which a library's macros or a `#print "..."` line can imitate, nor from the axioms Lean stores for each
declaration of a built module. The gate's `axiom-audit --strict` audits every theorem and lemma of the library's
built modules, and every other marked declaration of the library, in batches within the gate's cap; a name
passes only when the gate and that walk agree. `kernel-check --strict` replays every built module of the
library, one module per run. A step that could not run says why, and nothing that did not run is reported as
passed.

A comparator run freezes one main theorem's Challenge directory on this machine with the gate's challenge-freeze
and judges the library's proof with the gate's comparator, --paranoid. A theorem without a Challenge is "no frozen
statement"; one the gate did not judge is "not run" with its reason.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
PASSED = {"result": "passed"}


def not_run(reason: str) -> dict:
    return {"result": "not run", "reason": reason}


def failed(reason: str, **extra) -> dict:
    return {"result": "failed", "reason": reason, **extra}


def not_individually(reason: str) -> dict:
    return {"result": "not checked individually", "reason": reason}


def module_file(root: Path, module: str) -> Path:
    parts = module.split(".")
    return root.joinpath(*parts[:-1], parts[-1] + ".lean")


# The keys of lakefile.toml the scan covers, by section ("" is the top level; None allows any option name with a
# plain value). Every other key, table or form is a finding.
LAKEFILE_KEYS = {
    "": {"name", "version", "defaultTargets", "allowNonModules", "description", "keywords", "homepage", "license",
         "licenseFiles", "readmeFile"},
    "leanOptions": None,
    "require": {"name", "scope", "git", "rev", "subDir"},
    "lean_lib": {"name", "roots"},
}
LAKEFILE_SECTIONS = {"[[require]]": "require", "[[lean_lib]]": "lean_lib", "[leanOptions]": "leanOptions"}
_STRING = r'"[^"\\\n]*"'
LAKEFILE_LINE = re.compile(rf'(?P<key>[A-Za-z_][A-Za-z0-9_.]*) *= *(?P<value>{_STRING}|true|false|[0-9]+|'
                           rf'\[ *(?:{_STRING}(?: *, *{_STRING})*)? *\]) *(?:#.*)?')
MODULE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_']*(?:\.[A-Za-z_][A-Za-z0-9_']*)*")


def read_lakefile(text: str) -> tuple[list[str], list[str]]:
    """The roots of the [[lean_lib]] entries of a lakefile.toml (their roots, or else their names), and the
    problems: every line outside the grammar the scan covers, a [[require]] not pinned to a git commit, and a
    default target that is not one of these libraries."""
    section, libs, requires, targets, problems = "", [], [], None, []
    for number, line in enumerate(text.splitlines(), start=1):
        bare = line.rstrip()
        if not bare or bare.startswith("#"):
            continue
        if bare in LAKEFILE_SECTIONS:
            section = LAKEFILE_SECTIONS[bare]
            if section in ("lean_lib", "require"):
                (libs if section == "lean_lib" else requires).append({})
            continue
        match = LAKEFILE_LINE.fullmatch(bare)
        allowed = LAKEFILE_KEYS[section]
        if match is None or (allowed is not None and match["key"] not in allowed):
            problems.append(f"lakefile.toml:{number}: '{bare.strip()[:80]}' is outside what the scan covers")
            continue
        value = json.loads(match["value"])
        if section == "lean_lib":
            libs[-1][match["key"]] = value
        elif section == "require":
            requires[-1][match["key"]] = value
        elif section == "" and match["key"] == "defaultTargets":
            targets = value
    for require in requires:
        if not (isinstance(require.get("git"), str) and re.fullmatch(r"[0-9a-f]{40}", str(require.get("rev", "")))):
            problems.append(f"lakefile.toml: the requirement {require.get('name', '?')} is not a git commit")
    roots, names = [], []
    for lib in libs:
        lib_roots = lib.get("roots", [lib.get("name")] if isinstance(lib.get("name"), str) else [])
        if not isinstance(lib.get("name"), str) or not isinstance(lib_roots, list) or not lib_roots \
                or not all(isinstance(r, str) and MODULE_NAME.fullmatch(r) for r in lib_roots):
            problems.append(f"lakefile.toml: the [[lean_lib]] {lib.get('name', '?')} needs a name and module roots")
            continue
        names.append(lib["name"])
        roots += lib_roots
    for target in targets or []:
        if target not in names:
            problems.append(f"lakefile.toml: the default target {target} is not a [[lean_lib]] of this file")
    return list(dict.fromkeys(roots)), problems


def lakefile(repo: Path) -> tuple[list[str], list[str]]:
    """The library roots of the repository's lakefile.toml, and the problems of the files Lake reads: a missing or
    unreadable lakefile.toml, its lines outside the grammar, and any lakefile.lean, which Lake runs."""
    problems = [f"{p.relative_to(repo).as_posix()}: Lake runs a lakefile.lean, which the scan cannot cover; "
                "use lakefile.toml" for p in sorted(repo.rglob("lakefile.lean"))
                if not {".lake", ".git"} & set(p.relative_to(repo).parts)]
    path = repo / "lakefile.toml"
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        return [], problems + [f"lakefile.toml could not be read: {error}"]
    roots, found = read_lakefile(text)
    return roots, problems + found


def committed_build_outputs(repo: Path) -> list[str]:
    """Build outputs tracked by git: Lake would take a committed trace as up to date and compile nothing."""
    listed = subprocess.run(["git", "-C", str(repo), "ls-files", "-z"], capture_output=True, timeout=120)
    if listed.returncode != 0:
        return []
    paths = [p for p in listed.stdout.decode("utf-8", "replace").split("\0") if p]
    return [p for p in paths if ".lake" in Path(p).parts or p.endswith((".olean", ".ilean", ".trace", ".hash"))]


def own_modules(directory: Path) -> dict[str, Path]:
    """Module name to file for every .lean file below ``directory`` outside .lake and .git; a symlink is kept,
    so that the scan reports it."""
    found = {}
    for path in sorted(directory.rglob("*.lean")):
        relative = path.relative_to(directory)
        if not {".lake", ".git"} & set(relative.parts):
            found[".".join(relative.with_suffix("").parts)] = path
    return found


def imports_of(path: Path, gate) -> list[str]:
    """The modules a file imports; none when it cannot be read, which its scan reports."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    stripped, _ = gate._strip_comments_and_strings(text)
    return gate.imported_modules(stripped)


def library_modules(repo: Path, roots: list[str], gate) -> tuple[dict[str, Path], list[str]]:
    """The library's modules, the import closure inside the repository of the roots of its lean_lib entries, as
    module to file; and the problems. An imported module without a file in the repository belongs to a package
    or to Lean, and is left out."""
    found: dict[str, Path] = {}
    problems: list[str] = []
    todo = list(dict.fromkeys(roots))
    while todo:
        module = todo.pop()
        if module in found:
            continue
        path = module_file(repo, module)
        if not (path.is_file() or path.is_symlink()):
            if module in roots:
                problems.append(f"the library root {module} has no file {path.relative_to(repo).as_posix()}")
            continue
        found[module] = path
        todo.extend(imports_of(path, gate))
    return found, problems


def module_name(repo: Path, path: Path) -> str:
    return ".".join(path.relative_to(repo).with_suffix("").parts)


def axioms_files(repo: Path, roots: list[str]) -> list[Path]:
    """The Meta/AxiomsAudit.lean files below the library's roots, which readers run to print the axioms of the
    main theorems. They are scanned with the library; the checks read the axioms from the declarations."""
    found = [module_file(repo, f"{root}.Meta.AxiomsAudit") for root in roots]
    return [path for path in found if path.is_file() or path.is_symlink()]


def manifest_packages(manifest: Path) -> list[tuple[str, str | None]]:
    """(name, subDir) of every package a lake-manifest.json pins; none without the file."""
    if not manifest.is_file():
        return []
    data = json.loads(manifest.read_text(encoding="utf-8"))
    return [(str(entry.get("name", "")).strip("«»"), entry.get("subDir"))
            for entry in data.get("packages", []) if isinstance(entry, dict)]


def package_roots(repo: Path, packages: list[tuple[str, str | None]]) -> set[str]:
    """The module roots of these packages, from their checkouts under .lake/packages: each top-level .lean file, and
    each top-level folder that holds .lean files, since a Lake library declared by globs has no root file."""
    roots: set[str] = set()
    for name, sub_dir in packages:
        directory = repo / ".lake" / "packages" / name
        if sub_dir:
            directory = directory / sub_dir
        if not directory.is_dir():
            continue
        for entry in directory.iterdir():
            if entry.name.startswith(".") or entry.is_symlink():
                continue
            if entry.is_file() and entry.suffix == ".lean" and entry.stem.lower() != "lakefile":
                roots.add(entry.stem)
            elif entry.is_dir() and next(entry.rglob("*.lean"), None) is not None:
                roots.add(entry.name)
    return roots


def _scan_file(gate, repo: Path, path: Path, stage: str, roots: set[str], own: set[str]) -> dict:
    imports = imports_of(path, gate)
    outside = [i for i in imports if i not in own and i.split(".")[0] not in roots]
    payload = gate.scan_path(path, stage, {i for i in imports if i not in outside})
    name = path.relative_to(repo).as_posix()
    findings = [f"{name}: import {i} is neither Lean's, a pinned package's nor the library's own" for i in outside]
    # An import the rule refused is reported once, by the rule; the gate lists it again as not allowlisted.
    findings += [f"{name}: {f.get('kind')}" + (f" {f['detail']}" if f.get("detail") else "")
                 for f in payload.get("findings", [])
                 if not (f.get("kind") == "non_allowlisted_import" and f.get("detail") in outside)]
    if not payload.get("ok") and not findings:
        findings.append(f"{name}: the scan did not pass")
    return {"file": name, "stage": stage, "ok": not findings, "findings": findings}


def scan(repo: Path, library: dict[str, Path], problems: list[str], audit_files: list[Path],
         gate) -> tuple[dict, list[dict]]:
    """The scan before any build: its result, and one record per scanned file. ``problems`` are those of the
    lakefile and of finding the library's modules."""
    packages = manifest_packages(repo / "lake-manifest.json")
    core = set(gate.CORE_IMPORT_ROOTS)
    library_roots = core | package_roots(repo, packages)
    mathlib = [("mathlib", None), *manifest_packages(repo / ".lake" / "packages" / "mathlib" / "lake-manifest.json")]
    challenge_roots = core | package_roots(repo, mathlib)
    findings: list[str] = list(problems)
    committed = committed_build_outputs(repo)
    if committed:
        findings.append("build outputs are committed, so Lake would compile nothing: " + ", ".join(committed[:10])
                        + (f", and {len(committed) - 10} more" if len(committed) > 10 else ""))
    unresolved = [name for name, _ in packages if not (repo / ".lake" / "packages" / name).is_dir()]
    if unresolved:
        findings.append("packages of lake-manifest.json not resolved under .lake/packages: " + ", ".join(unresolved))
    if not library:
        findings.append("no module of the library was found")
    files = sorted(set(library.values()) | set(audit_files))
    records = [_scan_file(gate, repo, path, "final_candidate", library_roots, set(library)) for path in files]
    audit = repo / "audit"
    for challenge in sorted(audit.iterdir()) if audit.is_dir() else []:
        # Notes such as a README or .gitkeep beside the Challenge directories hold no Lean code.
        if challenge.is_symlink() or (challenge.is_file() and challenge.suffix == ".lean"):
            findings.append(f"{challenge.relative_to(repo).as_posix()} is not a Challenge directory")
            continue
        if not challenge.is_dir():
            continue
        own = own_modules(challenge)
        records += [_scan_file(gate, repo, path, "stub", challenge_roots, set(own)) for path in own.values()]
    findings += [f for record in records for f in record["findings"]]
    result = {"result": "failed", "reason": "; ".join(findings)} if findings else dict(PASSED)
    result["files"] = len(records)
    return result, records


def toolchain_env(lean_bin: Path) -> dict[str, str]:
    """The environment of Lake and the gate: the pinned toolchain first on PATH, and named to the gate, its kernel
    checker included, so that no other checker on PATH or in the environment is taken."""
    return {**os.environ, "PATH": f"{lean_bin}{os.pathsep}{os.environ.get('PATH', '')}",
            "AAS_LEAN": str(lean_bin / "lean"), "AAS_LAKE": str(lean_bin / "lake"),
            "AAS_LEAN4CHECKER": str(lean_bin / "leanchecker")}


def mathlib_cache(repo: Path, lean_bin: Path, log: Path) -> dict:
    """`lake exe cache get`: Mathlib's prebuilt files, fetched by Mathlib's own cache tool; the lakefile check
    before it rules out an executable of the repository with that name."""
    try:
        with open(log, "w", encoding="utf-8") as handle:
            status = subprocess.run([str(lean_bin / "lake"), "exe", "cache", "get"], cwd=repo, stdout=handle,
                                    stderr=subprocess.STDOUT, env=toolchain_env(lean_bin)).returncode
    except OSError as error:
        return not_run(f"lake could not be started: {error}")
    return dict(PASSED) if status == 0 else failed(f"lake exe cache get exited {status}")


def build(repo: Path, lean_bin: Path, log: Path) -> tuple[dict, dict]:
    """`lake build -q --iofail` (-q alone hides info messages); the build and sorry results. The output goes to
    ``log`` and is read back a line at a time."""
    try:
        with open(log, "w", encoding="utf-8") as handle:
            status = subprocess.run([str(lean_bin / "lake"), "build", "-q", "--iofail"], cwd=repo, stdout=handle,
                                    stderr=subprocess.STDOUT, env=toolchain_env(lean_bin)).returncode
    except OSError as error:
        return not_run(f"lake could not be started: {error}"), not_run("the build did not run")
    errors = noisy = sorry = False
    with open(log, encoding="utf-8", errors="replace") as handle:
        for line in handle:
            # "error: build failed" is Lake's summary; any other error line is an error of the build.
            errors = errors or re.search(r"error: (?!build failed)", line) is not None
            noisy = noisy or re.search(r"warning:|info:", line) is not None
            # Lean 4.37 quotes sorry with backquotes, earlier releases with single quotes.
            sorry = sorry or re.search(r"declaration uses ['`]sorry['`]", line) is not None
    if status < 0:
        result = not_run(f"lake build was stopped by signal {-status}")
    elif errors or (status and not noisy):
        result = failed("lake build failed")
    elif noisy:
        result = failed("the build printed a warning or an info message")
    else:
        result = dict(PASSED)
    if sorry:
        return result, failed("a declaration uses sorry")
    return result, (dict(PASSED) if result["result"] == "passed" else not_run("the build did not pass"))


def lean_axioms(repo: Path, lean_bin: Path, roots: list[str], names: list[str],
                out: Path) -> dict[str, list[str] | None]:
    """The axioms of each name, read from its declaration and those it depends on by site/companion_axioms.lean,
    which imports the library without running its initializers; None for a name the environment does not hold.
    The names go through a file; the program's output is kept in ``out``. Raises ValueError when Lean fails."""
    listing = out.with_suffix(".names")
    listing.write_text("".join(f"{name}\n" for name in names), encoding="utf-8")
    argv = [str(lean_bin / "lake"), "env", str(lean_bin / "lean"), "--run", str(HERE / "site" / "companion_axioms.lean"),
            *roots, "--", f"@{listing}"]
    proc = subprocess.run(argv, cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          env=toolchain_env(lean_bin))
    out.write_text(proc.stdout + proc.stderr, encoding="utf-8")
    if proc.returncode != 0:
        raise ValueError(f"companion_axioms.lean exited {proc.returncode}: {(proc.stderr or proc.stdout)[-800:]}")
    found: dict[str, list[str] | None] = {}
    for line in proc.stdout.splitlines():
        if line.startswith("{"):
            item = json.loads(line)
            found[item["name"]] = None if item.get("missing") else sorted(item.get("axioms", []))
    return found


def main_axioms(theorems: list[dict], axioms: dict[str, list[str] | None]) -> dict:
    """The axioms of each main theorem against the axioms companion/correspondence.json allows it."""
    results = {}
    for theorem in theorems:
        name, allowed = theorem["lean_name"], set(theorem["allowed_axioms"])
        used = axioms.get(name)
        if used is None:
            results[name] = failed("not found in the built library")
        elif not set(used) <= allowed:
            results[name] = failed(f"uses {sorted(set(used) - allowed)} beyond {sorted(allowed)}", axioms=used)
        else:
            results[name] = {"result": "passed", "axioms": used}
    return results


# Kinds of a marked declaration that the axiom audit can name; constructors, recursors and module names are not.
AUDITED_KINDS = {"theorem", "def", "axiom", "opaque", "inductive"}


@dataclass
class Scope:
    """What the gate audits: the library's built modules and the names in each; what it cannot name."""
    modules: list[str]
    names: dict[str, list[str]]
    private: dict[str, list[str]] = field(default_factory=dict)
    unparsed: list[str] = field(default_factory=list)
    unbuilt: dict[str, list[str]] = field(default_factory=dict)
    unparsed_in: dict[str, list[str]] = field(default_factory=dict)


def audit_name(raw: str, gate) -> str | None:
    """A name of the gate's line walk as Lean knows it, or None: `P._root_.N.x` is `N.x`, and `P.comp.` (from
    `comp.{u}`) is `P.comp`."""
    name = raw.rstrip(".")
    if "._root_." in name:
        name = name.rsplit("._root_.", 1)[1]
    elif name.startswith("_root_."):
        name = name[len("_root_."):]
    return name if gate.valid_lean_name(name) else None


def audit_scope(repo: Path, library: dict[str, Path], facts: dict[str, dict], gate) -> Scope:
    """The theorems and lemmas the gate's line walk finds in each built module of the library, read from that
    module's own file, with the marked declarations the facts place in that module. Private declarations, lines
    the walk cannot read and the declarations of unbuilt modules are kept apart: the gate cannot name them."""
    built = gate.built_module_names(repo)
    scope = Scope(sorted(m for m in library if m in built), {})
    for module in sorted(library):
        names: list[str] = []
        try:
            text = gate.stable_regular_file_bytes(library[module]).decode("utf-8")
        except (gate.StableReadError, UnicodeDecodeError) as error:
            private, unparsed = [], [f"{module}: the source could not be read ({error})"]
        else:
            found = gate.scan_declarations(text)
            _, lexical = gate._strip_comments_and_strings(text)
            private = list(found.private)
            unparsed = [f"{module}: {detail}" for detail in lexical] + [f"{module}: {line}" for line in found.unparsed]
            for raw in found.names:
                name = audit_name(raw, gate)
                if name is None:
                    unparsed.append(f"{module}: {raw} is not a name the audit can use")
                else:
                    names.append(name)
        if module not in built:
            scope.unbuilt[module] = [*names, *private]
            continue
        marked = [name for name, fact in sorted(facts.items())
                  if fact.get("module") == module and fact.get("kind") in AUDITED_KINDS]
        scope.names[module] = list(dict.fromkeys([*names, *marked]))
        if private:
            scope.private[module] = private
        if unparsed:
            scope.unparsed_in[module] = unparsed
            scope.unparsed += unparsed
    return scope


def gate_run(gate_path: Path, args: list[str], repo: Path, lean_bin: Path) -> dict:
    """One run of the gate with --strict and its own time budget, as its JSON report, or a report that says why
    there is none."""
    try:
        proc = subprocess.run([sys.executable, "-I", "-B", str(gate_path), *args, "--input", str(repo), "--strict"],
                              cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              env=toolchain_env(lean_bin))
    except OSError as error:
        return {"ok": False, "findings": [{"kind": "gate_not_started", "detail": str(error)}]}
    try:
        payload = json.loads(proc.stdout)
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        return {"ok": False, "findings": [{"kind": "no_report", "detail": (proc.stderr or proc.stdout).strip()}]}
    return payload


def describe(payloads: list[dict]) -> str:
    return "; ".join(f"{f.get('kind')}" + (f" {f['detail']}" if f.get("detail") else "")
                     + (f" ({f['declaration']})" if f.get("declaration") else "")
                     for p in payloads for f in p.get("findings", []) if isinstance(f, dict))


def combine(verdicts: list[tuple[str, dict]], **extra) -> dict:
    """One result from the runs: failed when one failed, not run when one did not run, else passed. A failure is
    reported with the findings of every run that gave no verdict too."""
    bad = [p for v, p in verdicts if v == "failed"]
    idle = [p for v, p in verdicts if v == "not run"]
    if bad:
        return failed("; ".join(part for part in (describe(bad) or "the gate reported a failure",
                                                  describe(idle) and f"and no verdict: {describe(idle)}") if part),
                      **extra)
    if idle:
        return {**not_run(describe(idle) or "the gate gave no verdict"), **extra}
    return {"result": "passed", **extra}


def axiom_audit(repo: Path, lean_bin: Path, gate, gate_path: Path, scope: Scope, own: dict[str, list[str] | None],
                out: Path) -> tuple[dict, set[str]]:
    """`axiom-audit --strict` on every name of the scope, in batches of at most AXIOM_AUDIT_MAX_DECLARATIONS
    names, each importing only the modules that hold its names (so at most as many modules); the result, and the
    names that passed. A name passes only when the gate audited it without a finding and the axioms
    site/companion_axioms.lean finds for it (``own``) are among the gate's sanctioned ones: the gate reads `#print
    axioms`, which a library's macros could imitate."""
    pairs = [(module, name) for module in scope.modules for name in scope.names[module]]
    if not scope.modules:
        return not_run("no module of the library is built"), set()
    if not pairs:
        return not_run("the built modules hold no theorem, lemma or marked declaration"), set()
    cap = gate.AXIOM_AUDIT_MAX_DECLARATIONS
    verdicts: list[tuple[str, dict]] = []
    audited: set[str] = set()
    for start in range(0, len(pairs), cap):
        batch = pairs[start:start + cap]
        args = ["axiom-audit", *[a for m in dict.fromkeys(m for m, _ in batch) for a in ("--import", m)],
                *[a for _, n in batch for a in ("--declaration", n)]]
        payload = gate_run(gate_path, args, repo, lean_bin)
        status = payload.get("axiom_audit_status")
        verdicts.append(("not run" if status != "audited" else "passed" if payload.get("ok") else "failed", payload))
        audited |= {d["declaration"] for d in payload.get("declarations", [])
                    if isinstance(d, dict) and d.get("status") == "sanctioned"}
    disagree = [{"kind": "collect_axioms_disagrees", "declaration": name,
                 "detail": f"companion_axioms.lean finds {own.get(name)}"}
                for name in sorted(audited) if own.get(name) is None
                or not set(own[name]) <= set(gate.SANCTIONED_AXIOMS)]
    if disagree:
        verdicts.append(("failed", {"findings": disagree}))
    (out / "axiom-audit.json").write_text(json.dumps([p for _, p in verdicts], indent=1), encoding="utf-8")
    passed_names = audited - {f["declaration"] for f in disagree}
    return combine(verdicts, declarations=len(pairs), batches=len(verdicts) - bool(disagree)), passed_names


def kernel_check(repo: Path, lean_bin: Path, gate_path: Path, scope: Scope, out: Path) -> tuple[dict, set[str]]:
    """`kernel-check --strict` on every built module of the library, one module per run, so that each module has the
    gate's whole time budget: a replay first loads the module's imports, and fifty modules of the first paper's
    library, about 12 seconds each, needed more than the gate's default budget of one run. The result, and the
    modules the kernel replayed."""
    if not scope.modules:
        return not_run("no module of the library is built"), set()
    verdicts: list[tuple[str, dict]] = []
    replayed: set[str] = set()
    for module in scope.modules:
        payload = gate_run(gate_path, ["kernel-check", "--module", module], repo, lean_bin)
        status = payload.get("kernel_check_status")
        verdicts.append(("passed" if status == "kernel_checked" and payload.get("ok")
                         else "failed" if status == "kernel_check_failed" else "not run", payload))
        replayed |= {m["module"] for m in payload.get("modules", [])
                     if isinstance(m, dict) and m.get("status") == "kernel_checked"}
    (out / "kernel-check.json").write_text(json.dumps([p for _, p in verdicts], indent=1), encoding="utf-8")
    return combine(verdicts, modules=len(scope.modules)), replayed


def unchecked(scope: Scope) -> list[str]:
    """The declarations of the library the gate could not name: private ones, those of unbuilt modules, and
    declaration lines it could not read."""
    return ([name for module in sorted(scope.private) for name in scope.private[module]]
            + [name for module in sorted(scope.unbuilt) for name in scope.unbuilt[module]]
            + list(scope.unparsed))


def name_results(names: list[str], facts: dict[str, dict], scope: Scope, audit: dict, audited: set[str],
                 kernel: dict, replayed: set[str]) -> dict[str, dict]:
    """The axiom-audit and kernel-check results of each name. When the library's audit or replay did not pass,
    every name has the library's result, since a name's proof rests on the rest of the library; otherwise the
    name's own result, or "not checked individually" with the reason."""
    module_of = {name: module for module, listed in scope.names.items() for name in listed}
    private = {name for listed in scope.private.values() for name in listed}
    results = {}
    for name in names:
        fact = facts.get(name, {})
        kind = fact.get("kind")
        module = name if kind == "module" else (fact.get("module") or module_of.get(name))
        if audit["result"] != "passed":
            first = {k: v for k, v in audit.items() if k in ("result", "reason")}
        elif name in audited:
            first = dict(PASSED)
        elif kind == "module" and module in scope.modules:
            first = (not_individually("the module holds private declarations, which the audit cannot name")
                     if scope.private.get(module) else
                     not_individually("the module has declaration lines the audit cannot read")
                     if scope.unparsed_in.get(module) else dict(PASSED))
        elif name in private:
            first = not_individually("a private declaration, which the audit cannot name")
        elif module is None:
            first = not_individually("not found in the built library")
        elif module not in scope.modules:
            first = not_individually(f"declared in {module}, which is not a built module of this library")
        else:
            first = not_individually(f"a {kind or 'declaration'} the audit cannot name")
        if kernel["result"] != "passed":
            second = {k: v for k, v in kernel.items() if k in ("result", "reason")}
        elif module in replayed:
            second = dict(PASSED)
        elif module is None:
            second = not_individually("not found in the built library")
        else:
            second = not_individually(f"declared in {module}, which is not a built module of this library")
        results[name] = {"axiom-audit": first, "kernel-check": second}
    return results


def run_record(fingerprint: str, git_head: str, command: str) -> dict:
    """Where the checks ran: the GitHub run that ran them, or ``command`` on the author's machine at
    ``git_head``."""
    env = os.environ
    if env.get("GITHUB_ACTIONS") == "true":
        return {"where": "github-actions", "repository": env.get("GITHUB_REPOSITORY", ""),
                "commit": env.get("GITHUB_SHA", ""), "event": env.get("GITHUB_EVENT_NAME", ""),
                "workflow": env.get("GITHUB_WORKFLOW_REF", ""), "run_id": env.get("GITHUB_RUN_ID", ""),
                "run_attempt": env.get("GITHUB_RUN_ATTEMPT", ""),
                "runner": f'{env.get("ImageOS", "")} {env.get("ImageVersion", "")} {env.get("RUNNER_ARCH", "")}'.strip(),
                "content_fingerprint": fingerprint, "aas_commit": env.get("AAS_COMMIT", "")}
    return {"where": "author-machine", "workflow": command, "commit": git_head, "content_fingerprint": fingerprint,
            "aas_commit": env.get("AAS_COMMIT", "")}


# A judge starts only when the 1-minute load is at most the number of cores minus 1 and MemAvailable is at least
# the memory limit (design, Appendix A, item 33). The freeze before it has just run Lean, so the check is repeated
# up to HOST_READY_ATTEMPTS times, HOST_READY_PAUSE seconds apart: numbers the agent chose in the first GitHub
# trial, a template choice.
HOST_READY_ATTEMPTS = 10
HOST_READY_PAUSE = 30
MEMORY_UNITS = {"K": 1, "M": 1024, "G": 1024 ** 2}
# The forms the gate's --memory-limit accepts.
MEMORY_LIMIT = re.compile(r"off|[1-9][0-9]*[KMG]")


def memory_kib(limit: str) -> int:
    """A memory limit of the gate, such as 8G, in KiB; `off` needs none."""
    return 0 if limit == "off" else int(limit[:-1]) * MEMORY_UNITS[limit[-1]]


def host_ready(memory_limit: str) -> bool:
    need = memory_kib(memory_limit)
    for attempt in range(HOST_READY_ATTEMPTS):
        if attempt:
            time.sleep(HOST_READY_PAUSE)
        try:
            with open("/proc/meminfo", encoding="ascii") as handle:
                available = int(next(line.split()[1] for line in handle if line.startswith("MemAvailable:")))
        except (OSError, StopIteration, ValueError):
            return False
        if os.getloadavg()[0] <= (os.cpu_count() or 1) - 1 and available >= need:
            return True
    return False


CHALLENGE_PATH = re.compile(r"audit/[A-Za-z0-9_][A-Za-z0-9_-]*")


def verdict(name: str, status: str, reason: str) -> dict:
    """The record of a theorem the gate did not judge: it has no receipt, and its reason says so."""
    return {"theorem": name, "comparator_status": status, "reason": (f"{reason}; " if reason else "") + "no receipt"}


def judge_theorem(gate_path: Path, repo: Path, theorem: dict, *, store: Path | None, input_dir: Path | None,
                  toolchain: str, limits: list[str], memory_limit: str, work: Path, index: int, out: Path) -> dict:
    """Freeze one main theorem's Challenge on this machine and judge the library's proof with the gate's
    comparator, --paranoid; the record of its result, which is also ``out/<index>-comparator.json``."""
    name = theorem["lean_name"]
    challenge = theorem.get("challenge") or {}

    def keep(record: dict) -> dict:
        (out / f"{index}-comparator.json").write_text(json.dumps(record) + "\n", encoding="utf-8")
        return record

    if not challenge:
        return keep(verdict(name, "no frozen statement", ""))
    path = challenge.get("path", "")
    if not CHALLENGE_PATH.fullmatch(path) or not (repo / path / "AASChallenge.lean").is_file():
        return keep(verdict(name, "not run", "the Challenge is not a directory audit/<name> with AASChallenge.lean"))
    if not theorem["allowed_axioms"]:
        return keep(verdict(name, "not run", "the gate's challenge-freeze cannot permit no axiom: without "
                                             "--permitted-axiom it permits propext, Classical.choice and Quot.sound"))
    if store is None or not store.is_dir():
        return keep(verdict(name, "not run", "no trusted Mathlib store: a step before the judge failed"))
    frozen = work / f"theorem-{index}"
    frozen.mkdir(mode=0o700)
    args = ["challenge-freeze", "--source-dir", str(repo / path), "--theorem", name, "--toolchain", toolchain,
            "--workspace", str(store), "--paranoid", "--out", str(frozen / "frozen"), *limits]
    for axiom in theorem["allowed_axioms"]:
        args += ["--permitted-axiom", axiom]
    proc = subprocess.run([sys.executable, "-I", "-B", str(gate_path), *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    (out / f"{index}-freeze.json").write_text(proc.stdout, encoding="utf-8")
    try:
        freeze = json.loads(proc.stdout)
        record = json.loads((frozen / "frozen" / "challenge.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        freeze, record = {}, {}
    if not (isinstance(freeze, dict) and isinstance(record, dict)
            and record.get("schema_version") == "aas_lean_challenge_files.v1"
            and record.get("theorem_names") == [name] and record.get("challenge_sha256") == challenge.get("sha256")
            and sorted(record.get("permitted_axioms") or []) == sorted(theorem["allowed_axioms"])
            and record.get("paranoid") is True and freeze.get("record_sha256")):
        return keep(verdict(name, "not run",
                            "the freeze was refused or its record differs from companion/correspondence.json"))
    if not host_ready(memory_limit):
        return keep(verdict(name, "not run", "the machine stayed busy or short of memory"))
    if input_dir is None or not input_dir.is_dir():
        return keep(verdict(name, "not run", "the solution's files could not be assembled"))
    proc = subprocess.run([sys.executable, "-I", "-B", str(gate_path), "comparator", "--input", str(input_dir),
                           "--challenge-record", str(frozen / "frozen" / "challenge.json"),
                           "--challenge-record-sha256", freeze["record_sha256"],
                           "--solution-module", challenge.get("solution_module", ""), "--paranoid", *limits],
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    (out / f"{index}-comparator.err").write_text(proc.stderr, encoding="utf-8")
    try:
        result = json.loads(proc.stdout)
    except ValueError:
        result = None
    if not isinstance(result, dict) or not result.get("comparator_status"):
        return keep(verdict(name, "not run", "the gate printed no result"))
    (out / f"{index}-comparator.json").write_text(proc.stdout, encoding="utf-8")
    # The receipt names paths and files of this machine: it stays with the results (on GitHub, an artifact that
    # expires), and only its sha256 is published.
    receipt = result.get("receipt") if isinstance(result.get("receipt"), dict) else {}
    source = Path(str(receipt.get("path") or ""))
    if receipt.get("path") and source.is_file():
        data = source.read_bytes()
        if hashlib.sha256(data).hexdigest() == receipt.get("sha256"):
            (out / f"{index}-receipt.json").write_bytes(data)
    return result
