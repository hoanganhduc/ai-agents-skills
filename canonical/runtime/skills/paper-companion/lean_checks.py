"""Lean checks of a paper's library, and comparator runs of its main theorems.

The commands lean-checks, judge and check of paper_companion.py are made of these steps, so the verify-lean and
comparator workflows of the template and the author's check on their own machine run the same code, in the order
of the companion design (Appendix A, items 21 to 26 and 32 to 35).

The sources are scanned before anything is compiled, with the scan of the lean-strict-verification-gate: the
library's modules (the import closure, inside the repository, of the roots of its [[lean_lib]] entries) and its
Meta/AxiomsAudit.lean as a final candidate, every file of each Challenge directory audit/<Theorem>/ as a stub. The
imports a file may name come from a rule, never from the files scanned: Lean's own roots, the module roots of the
packages lake-manifest.json pins, and the library's own modules; for a Challenge, Lean's roots, the module roots of
Mathlib and of the packages Mathlib pins (the roots of the trusted store, which the gate's challenge-freeze
allows), and the Challenge's own files. The gate receives exactly the imported names the rule allows. Then the
library is built with `lake build -q --iofail`, which fails on any warning or info message; Meta/AxiomsAudit.lean
prints the axioms of every main theorem; the gate's `axiom-audit --strict` audits every theorem and lemma of the
library's built modules, and every other marked declaration of the library, in batches within the gate's cap, and
`kernel-check --strict` replays every one of those modules, one module per run. A step that could not run says
why, and nothing that did not run is reported as passed.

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


def axioms_file(repo: Path, roots: list[str]) -> tuple[Path | None, str]:
    """The library's Meta/AxiomsAudit.lean, below one of its roots, or None and why."""
    found = [module_file(repo, f"{root}.Meta.AxiomsAudit") for root in roots]
    found = [path for path in found if path.is_file() or path.is_symlink()]
    if len(found) != 1:
        return None, ("no root of the library has Meta/AxiomsAudit.lean" if not found else
                      "several roots have Meta/AxiomsAudit.lean: "
                      + ", ".join(p.relative_to(repo).as_posix() for p in found))
    return found[0], ""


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


def scan(repo: Path, library: dict[str, Path], problems: list[str], audit_file: Path | None,
         gate) -> tuple[dict, list[dict]]:
    """The scan before any build: its result, and one record per scanned file. ``problems`` are those of
    finding the library's modules."""
    packages = manifest_packages(repo / "lake-manifest.json")
    core = set(gate.CORE_IMPORT_ROOTS)
    library_roots = core | package_roots(repo, packages)
    mathlib = [("mathlib", None), *manifest_packages(repo / ".lake" / "packages" / "mathlib" / "lake-manifest.json")]
    challenge_roots = core | package_roots(repo, mathlib)
    findings: list[str] = list(problems)
    unresolved = [name for name, _ in packages if not (repo / ".lake" / "packages" / name).is_dir()]
    if unresolved:
        findings.append("packages of lake-manifest.json not resolved under .lake/packages: " + ", ".join(unresolved))
    if not library:
        findings.append("no module of the library was found")
    files = sorted(set(library.values()) | ({audit_file} if audit_file else set()))
    records = [_scan_file(gate, repo, path, "final_candidate", library_roots, set(library)) for path in files]
    audit = repo / "audit"
    for challenge in sorted(audit.iterdir()) if audit.is_dir() else []:
        if challenge.is_symlink() or not challenge.is_dir():
            findings.append(f"{challenge.relative_to(repo).as_posix()} is not a Challenge directory")
            continue
        own = own_modules(challenge)
        records += [_scan_file(gate, repo, path, "stub", challenge_roots, set(own)) for path in own.values()]
    findings += [f for record in records for f in record["findings"]]
    result = {"result": "failed", "reason": "; ".join(findings)} if findings else dict(PASSED)
    result["files"] = len(records)
    return result, records


def toolchain_env(lean_bin: Path) -> dict[str, str]:
    """The environment of Lake and the gate: the pinned toolchain first on PATH, and named to the gate."""
    return {**os.environ, "PATH": f"{lean_bin}{os.pathsep}{os.environ.get('PATH', '')}",
            "AAS_LEAN": str(lean_bin / "lean"), "AAS_LAKE": str(lean_bin / "lake")}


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


AXIOM_LINE = re.compile(r"'([^\n]+?)' (?:depends on axioms: \[([^\]]*)\]|does not depend on any axioms)")


def main_axioms(repo: Path, lean_bin: Path, audit_file: Path, theorems: list[dict], out: Path) -> dict:
    """The axioms of each main theorem, printed by `lake env lean <audit_file>` into ``out``, against the axioms
    companion/correspondence.json allows it."""
    try:
        with open(out, "w", encoding="utf-8") as handle:
            status = subprocess.run([str(lean_bin / "lake"), "env", str(lean_bin / "lean"), str(audit_file)], cwd=repo,
                                    stdout=handle, stderr=subprocess.STDOUT, env=toolchain_env(lean_bin)).returncode
    except OSError as error:
        return {t["lean_name"]: not_run(f"lean could not be started: {error}") for t in theorems}
    if status < 0:
        return {t["lean_name"]: not_run(f"lean was stopped by signal {-status}") for t in theorems}
    found: dict[str, list[set[str]]] = {}
    for m in AXIOM_LINE.finditer(out.read_text(encoding="utf-8", errors="replace")):
        found.setdefault(m.group(1), []).append(
            {a.strip() for a in (m.group(2) or "").replace("\n", " ").split(",") if a.strip()})
    results = {}
    for theorem in theorems:
        name, allowed = theorem["lean_name"], set(theorem["allowed_axioms"])
        seen = found.get(name, [])
        if not seen and status:
            results[name] = failed(f"not printed; lake env lean exited {status}")
        elif len(seen) != 1:
            results[name] = failed(f"printed {len(seen)} times, expected once")
        elif not seen[0] <= allowed:
            results[name] = failed(f"uses {sorted(seen[0] - allowed)} beyond {sorted(allowed)}", axioms=sorted(seen[0]))
        else:
            results[name] = {"result": "passed", "axioms": sorted(seen[0])}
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


def audit_scope(repo: Path, library: dict[str, Path], facts: dict[str, dict], gate) -> Scope:
    """The theorems and lemmas the gate's scan finds in each built module of the library, with the marked
    declarations the facts place in that module. Private declarations, unparsed lines and the declarations of
    unbuilt modules are kept apart: the gate cannot name them."""
    built = gate.built_module_names(repo)
    scope = Scope(sorted(m for m in library if m in built), {})
    for module in sorted(library):
        found = gate.project_declaration_scan(repo, [module])
        if module not in built:
            scope.unbuilt[module] = [*found.names, *found.private]
            continue
        marked = [name for name, fact in sorted(facts.items())
                  if fact.get("module") == module and fact.get("kind") in AUDITED_KINDS]
        scope.names[module] = list(dict.fromkeys([*found.names, *marked]))
        if found.private:
            scope.private[module] = list(found.private)
        scope.unparsed += list(found.unparsed)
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
    """One result from the batches: failed when one failed, not run when one did not run, else passed."""
    bad = [p for v, p in verdicts if v == "failed"]
    if bad:
        return failed(describe(bad) or "the gate reported a failure", **extra)
    idle = [p for v, p in verdicts if v == "not run"]
    if idle:
        return {**not_run(describe(idle) or "the gate gave no verdict"), **extra}
    return {"result": "passed", **extra}


def axiom_audit(repo: Path, lean_bin: Path, gate, gate_path: Path, scope: Scope, out: Path) -> tuple[dict, set[str]]:
    """`axiom-audit --strict` on every name of the scope, in batches of at most AXIOM_AUDIT_MAX_DECLARATIONS
    names, each importing only the modules that hold its names (so at most as many modules); the result, and
    the names the gate audited without a finding."""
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
    (out / "axiom-audit.json").write_text(json.dumps([p for _, p in verdicts], indent=1), encoding="utf-8")
    return combine(verdicts, declarations=len(pairs), batches=len(verdicts)), audited


def kernel_check(repo: Path, lean_bin: Path, gate, gate_path: Path, scope: Scope, out: Path) -> tuple[dict, set[str]]:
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
    """The axiom-audit and kernel-check results of each name: the library's result when it did not pass, else the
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
                     if scope.private.get(module) else dict(PASSED))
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
MEMORY_UNITS = {"K": 1, "M": 1024, "G": 1024 ** 2, "T": 1024 ** 3}


def memory_kib(limit: str) -> int:
    """A memory limit such as 8G, in KiB; a plain number is bytes."""
    return int(limit[:-1]) * MEMORY_UNITS[limit[-1]] if limit[-1:] in MEMORY_UNITS else int(limit) // 1024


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
