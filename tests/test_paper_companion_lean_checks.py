"""paper-companion lean_checks.py and the commands lean-checks, judge and check built on it: the scan rules, the
build and axiom readers, the gate's batches, the result of each name and the comparator runs, with fake tools."""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
sys.dont_write_bytecode = True
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "canonical/runtime/skills/paper-companion"
SCRIPT = RUNTIME / "paper_companion.py"


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


pc = load("paper_companion", SCRIPT)
lc = load("lean_checks", RUNTIME / "lean_checks.py")
GATE = pc.load_module(pc.LEAN_GATE, "_paper_companion_lean_gate")
POSIX = os.name == "posix"


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def run(*args: str, env: dict[str, str] | None = None) -> tuple[int, dict]:
    proc = subprocess.run([sys.executable, "-I", "-B", str(SCRIPT), *args], capture_output=True, text=True,
                          encoding="utf-8", timeout=120, env=env)
    return proc.returncode, json.loads(proc.stdout)


def plain_env() -> dict[str, str]:
    """This environment without GitHub's, so that a run record says the author's machine."""
    return {k: v for k, v in os.environ.items() if not k.startswith("GITHUB_")}


@unittest.skipIf(GATE is None, "the lean-strict-verification-gate runtime is not in this checkout")
class ScanTests(unittest.TestCase):
    """The scan before any build: the gate's scan, with imports allowed by rule."""

    def repo(self, base: Path) -> Path:
        repo = base / "repo"
        write(repo / "lakefile.toml", 'name = "P"\n\n[[lean_lib]]\nname = "Paper"\n')
        write(repo / "lake-manifest.json", json.dumps({"packages": [{"name": "mathlib"}, {"name": "«dep»"},
                                                                   {"name": "batteries"}, {"name": "frontier"}]}))
        write(repo / ".lake/packages/mathlib/Mathlib.lean", "")
        write(repo / ".lake/packages/mathlib/lake-manifest.json", json.dumps({"packages": [{"name": "batteries"}]}))
        write(repo / ".lake/packages/batteries/Batteries.lean", "")
        write(repo / ".lake/packages/dep/Dep.lean", "")
        # A library declared by globs, as cslib-frontier declares CslibFrontier: a folder and no root file.
        write(repo / ".lake/packages/frontier/Frontier/Graphs/Basic.lean", "")
        write(repo / ".lake/packages/frontier/scripts/notes.txt", "")
        write(repo / "Paper.lean", "import Paper.A\n")
        write(repo / "Paper/A.lean", "import Mathlib.Data.Nat\nimport Dep.Core\nimport Frontier.Graphs.Basic\n"
                                     "import Init\ntheorem a : True := trivial\n")
        write(repo / "Paper/Meta/AxiomsAudit.lean", "import Paper\n#print axioms a\n")
        # Outside the library's import closure, so neither compiled nor scanned.
        write(repo / "scripts/Tool.lean", "#eval 1\n")
        write(repo / "audit/Main/AASChallenge.lean", "import Mathlib.Data.Nat\nimport Batteries.Data\n"
                                                     "import Paper.A\ntheorem a : True := sorry\n")
        write(repo / "audit/Main/Paper/A.lean", "import Mathlib.Data.Nat\ndef x := 1\n")
        return repo

    def scan(self, repo: Path, roots: tuple[str, ...] = ("Paper",)) -> tuple[dict, list[dict]]:
        library, problems = lc.library_modules(repo, list(roots), GATE)
        audit_file, _ = lc.axioms_file(repo, list(roots))
        return lc.scan(repo, library, problems, audit_file, GATE)

    def test_the_library_and_the_challenges_pass_with_imports_allowed_by_rule(self):
        with tempfile.TemporaryDirectory() as tmp:
            result, records = self.scan(self.repo(Path(tmp)))
            self.assertEqual(result, {"result": "passed", "files": 5}, records)
            self.assertEqual([(r["file"], r["stage"]) for r in records],
                             [("Paper/A.lean", "final_candidate"), ("Paper/Meta/AxiomsAudit.lean", "final_candidate"),
                              ("Paper.lean", "final_candidate"), ("audit/Main/AASChallenge.lean", "stub"),
                              ("audit/Main/Paper/A.lean", "stub")])

    def test_what_the_scan_refuses(self):
        cases = [
            ("Paper/A.lean", "import Mathlib.Data.Nat\n#eval 1\n", "Paper/A.lean: unsafe_construct #eval"),
            ("Paper/A.lean", "theorem a : True := sorry\n", "Paper/A.lean: active_placeholder sorry"),
            ("Paper/A.lean", "axiom ax : False\n", "Paper/A.lean: trust_base_blocker axiom"),
            ("Paper/A.lean", "import Other.Thing\n",
             "Paper/A.lean: import Other.Thing is neither Lean's, a pinned package's nor the library's own"),
            ("Paper/Meta/AxiomsAudit.lean", "import Paper\n#eval 2\n",
             "Paper/Meta/AxiomsAudit.lean: unsafe_construct #eval"),
            # A Challenge may import Mathlib and what Mathlib pins, not the paper's other dependencies.
            ("audit/Main/AASChallenge.lean", "import Dep.Core\ntheorem a : True := sorry\n",
             "audit/Main/AASChallenge.lean: import Dep.Core is neither Lean's, a pinned package's nor the "
             "library's own"),
            ("audit/Main/Paper/A.lean", "run_cmd pure ()\n", "audit/Main/Paper/A.lean: unsafe_construct run_cmd"),
        ]
        for path, text, finding in cases:
            with self.subTest(path=path, text=text), tempfile.TemporaryDirectory() as tmp:
                repo = self.repo(Path(tmp))
                write(repo / path, text)
                result, _ = self.scan(repo)
                self.assertEqual(result["result"], "failed")
                self.assertIn(finding, result["reason"])

    def test_an_unresolved_package_and_a_missing_root_fail_the_scan(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.repo(Path(tmp))
            shutil.rmtree(repo / ".lake/packages/dep")
            result, _ = self.scan(repo, ("Paper", "Gone"))
            self.assertEqual(result["result"], "failed")
            self.assertIn("the library root Gone has no file Gone.lean", result["reason"])
            self.assertIn("packages of lake-manifest.json not resolved under .lake/packages: dep", result["reason"])

    def test_a_package_root_is_a_top_level_file_or_a_folder_with_lean_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.repo(Path(tmp))
            self.assertEqual(lc.package_roots(repo, [("frontier", None), ("dep", None), ("mathlib", None)]),
                             {"Frontier", "Dep", "Mathlib"})
            write(repo / "Paper/A.lean", "import Scripts.Tool\n")
            result, _ = self.scan(repo)
            # Reported once, by the rule, not again as the gate's non_allowlisted_import.
            self.assertEqual(result["reason"].count("Scripts.Tool"), 1)

    def test_the_axioms_file_is_found_below_one_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.repo(Path(tmp))
            self.assertEqual(lc.axioms_file(repo, ["Paper"])[0], repo / "Paper/Meta/AxiomsAudit.lean")
            self.assertEqual(lc.axioms_file(repo, ["Other"]), (None, "no root of the library has Meta/AxiomsAudit.lean"))


@unittest.skipUnless(POSIX, "the fake lake is a shell script")
class BuildAndAxiomsTests(unittest.TestCase):
    """`lake build -q --iofail` and the output of Meta/AxiomsAudit.lean, read with a fake lake."""

    def fake(self, base: Path) -> Path:
        lake = base / "bin" / "lake"
        write(lake, '#!/bin/sh\necho "$@" > "$ARGS_FILE"\nif [ "$FAKE_STATUS" = signal ]; then kill -TERM $$; fi\n'
                    'printf "%s" "$FAKE_LOG"\nexit "$FAKE_STATUS"\n')
        lake.chmod(0o755)
        write(base / "bin" / "lean", "")
        return lake.parent

    def test_the_build_fails_on_info_and_reads_the_sorry_warning_of_lean_4_37(self):
        cases = [
            ("", "0", {"result": "passed"}, {"result": "passed"}),
            ("warning: A.lean:2:8: declaration uses `sorry`\nerror: build failed\n", "1",
             {"result": "failed", "reason": "the build printed a warning or an info message"},
             {"result": "failed", "reason": "a declaration uses sorry"}),
            ("warning: A.lean:2:8: declaration uses 'sorry'\n", "0",
             {"result": "failed", "reason": "the build printed a warning or an info message"},
             {"result": "failed", "reason": "a declaration uses sorry"}),
            ("info: A.lean:2:0: 2\nerror: build failed\n", "1",
             {"result": "failed", "reason": "the build printed a warning or an info message"},
             {"result": "not run", "reason": "the build did not pass"}),
            ("error: A.lean:1:7: unknown identifier 'x'\nerror: build failed\n", "1",
             {"result": "failed", "reason": "lake build failed"},
             {"result": "not run", "reason": "the build did not pass"}),
            ("", "signal", {"result": "not run", "reason": "lake build was stopped by signal 15"},
             {"result": "not run", "reason": "the build did not pass"}),
        ]
        for log, status, build, sorry in cases:
            with self.subTest(log=log, status=status), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                lean_bin = self.fake(base)
                with mock.patch.dict(os.environ, {"FAKE_LOG": log, "FAKE_STATUS": status,
                                                  "ARGS_FILE": str(base / "args")}):
                    self.assertEqual(lc.build(base, lean_bin, base / "build.log"), (build, sorry))
                self.assertEqual((base / "args").read_text(encoding="utf-8").split(), ["build", "-q", "--iofail"])

    def test_each_main_theorem_is_printed_once_with_allowed_axioms(self):
        theorems = [{"lean_name": "P.a", "allowed_axioms": ["propext", "Classical.choice", "Quot.sound"]},
                    {"lean_name": "P.b", "allowed_axioms": []}]
        output = "'P.a' depends on axioms: [propext,\n Classical.choice]\n'P.b' does not depend on any axioms\n"
        cases = [
            (output, "0", {"P.a": {"result": "passed", "axioms": ["Classical.choice", "propext"]},
                           "P.b": {"result": "passed", "axioms": []}}),
            (output + "'P.a' does not depend on any axioms\n", "0",
             {"P.a": {"result": "failed", "reason": "printed 2 times, expected once"}}),
            (output.replace("does not depend on any axioms", "depends on axioms: [Quot.sound]"), "0",
             {"P.b": {"result": "failed", "reason": "uses ['Quot.sound'] beyond []", "axioms": ["Quot.sound"]}}),
            ("error: unknown identifier\n", "1",
             {"P.a": {"result": "failed", "reason": "not printed; lake env lean exited 1"}}),
            ("", "signal", {"P.a": {"result": "not run", "reason": "lean was stopped by signal 15"}}),
        ]
        for log, status, expected in cases:
            with self.subTest(log=log, status=status), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                lean_bin = self.fake(base)
                with mock.patch.dict(os.environ, {"FAKE_LOG": log, "FAKE_STATUS": status,
                                                  "ARGS_FILE": str(base / "args")}):
                    results = lc.main_axioms(base, lean_bin, base / "Audit.lean", theorems, base / "axioms.txt")
                for name, result in expected.items():
                    self.assertEqual(results[name], result)
                self.assertEqual((base / "args").read_text(encoding="utf-8").split()[:2], ["env", str(lean_bin / "lean")])


FAKE_GATE = r'''
import json, os, sys
args = sys.argv[1:]
with open(os.environ["GATE_LOG"], "a", encoding="utf-8") as handle:
    handle.write(json.dumps(args) + "\n")
mode = os.environ.get("GATE_MODE", "")
values = lambda flag: [args[i + 1] for i, a in enumerate(args) if a == flag]
if args[0] == "axiom-audit":
    names = values("--declaration")
    if mode == "audit-timeout" and "d" in names:
        print(json.dumps({"ok": False, "axiom_audit_status": "command_failed",
                          "findings": [{"kind": "audit_timeout", "detail": "600s"}]}))
        sys.exit(1)
    bad = os.environ.get("GATE_BAD", "")
    print(json.dumps({"ok": bad not in names, "axiom_audit_status": "audited",
                      "declarations": [{"declaration": n, "axioms": [], "status":
                                        "unsanctioned_axiom" if n == bad else "sanctioned"} for n in names],
                      "findings": [{"kind": "unsanctioned_axiom", "detail": "sorryAx", "declaration": bad}]
                      if bad in names else []}))
elif args[0] == "kernel-check":
    modules = values("--module")
    if mode == "kernel-failed" and "M3" in modules:
        print(json.dumps({"ok": False, "kernel_check_status": "kernel_check_failed",
                          "modules": [{"module": "M3", "status": "kernel_check_failed"}],
                          "findings": [{"kind": "kernel_check_failed", "detail": "M3"}]}))
        sys.exit(1)
    if mode == "kernel-timeout" and "M3" in modules:
        print(json.dumps({"ok": False, "kernel_check_status": "command_failed", "modules": [],
                          "findings": [{"kind": "kernel_check_timeout", "detail": "600s budget"}]}))
        sys.exit(1)
    print(json.dumps({"ok": True, "kernel_check_status": "kernel_checked", "findings": [],
                      "modules": [{"module": m, "status": "kernel_checked"} for m in modules]}))
elif args[0] == "challenge-freeze":
    out = values("--out")[0]
    os.makedirs(out)
    record = {"schema_version": "aas_lean_challenge_files.v1", "theorem_names": values("--theorem"),
              "challenge_sha256": os.environ.get("FREEZE_SHA", "c" * 64),
              "permitted_axioms": values("--permitted-axiom"), "paranoid": "--paranoid" in args}
    with open(os.path.join(out, "challenge.json"), "w", encoding="utf-8") as handle:
        json.dump(record, handle)
    print(json.dumps({"ok": True, "record_sha256": "r" * 64}))
elif args[0] == "comparator":
    receipt = {}
    if os.environ.get("RECEIPT"):
        import hashlib
        with open(os.environ["RECEIPT"], "wb") as handle:
            handle.write(b'{"run": "receipt"}')
        receipt = {"path": os.environ["RECEIPT"], "sha256": os.environ.get("RECEIPT_SHA") or
                   hashlib.sha256(b'{"run": "receipt"}').hexdigest()}
    if mode != "silent":
        print(json.dumps({"comparator_status": os.environ.get("JUDGE_STATUS", "accepted"),
                          "comparator_rejection_kind": os.environ.get("JUDGE_KIND", ""), "receipt": receipt}))
'''


class GateBatchTests(unittest.TestCase):
    """axiom-audit and kernel-check in batches within the gate's caps, and one result from the batches."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.gate_path = self.base / "gate.py"
        write(self.gate_path, FAKE_GATE)
        self.log = self.base / "gate.log"
        patcher = mock.patch.dict(os.environ, {"GATE_LOG": str(self.log)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.gate = types.SimpleNamespace(AXIOM_AUDIT_MAX_DECLARATIONS=2, KERNEL_CHECK_MAX_MODULES=2)
        self.scope = lc.Scope(["M1", "M2", "M3"], {"M1": ["a", "b", "c"], "M2": [], "M3": ["d"]})

    def calls(self) -> list[list[str]]:
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def test_the_audit_names_every_declaration_in_batches_with_their_modules(self):
        result, audited = lc.axiom_audit(self.base, self.base, self.gate, self.gate_path, self.scope, self.base)
        self.assertEqual(result, {"result": "passed", "declarations": 4, "batches": 2})
        self.assertEqual(audited, {"a", "b", "c", "d"})
        tail = ["--input", str(self.base), "--strict"]
        self.assertEqual(self.calls(), [
            ["axiom-audit", "--import", "M1", "--declaration", "a", "--declaration", "b", *tail],
            ["axiom-audit", "--import", "M1", "--import", "M3", "--declaration", "c", "--declaration", "d", *tail]])
        self.assertEqual(len(json.loads((self.base / "axiom-audit.json").read_text(encoding="utf-8"))), 2)

    def test_a_finding_fails_the_audit_and_a_timeout_is_no_verdict(self):
        with mock.patch.dict(os.environ, {"GATE_BAD": "c"}):
            result, audited = lc.axiom_audit(self.base, self.base, self.gate, self.gate_path, self.scope, self.base)
        self.assertEqual(result["result"], "failed")
        self.assertIn("unsanctioned_axiom sorryAx (c)", result["reason"])
        self.assertEqual(audited, {"a", "b", "d"})
        with mock.patch.dict(os.environ, {"GATE_MODE": "audit-timeout"}):
            result, audited = lc.axiom_audit(self.base, self.base, self.gate, self.gate_path, self.scope, self.base)
        self.assertEqual(result, {"result": "not run", "reason": "audit_timeout 600s", "declarations": 4,
                                  "batches": 2})
        with mock.patch.dict(os.environ, {"GATE_MODE": "audit-timeout", "GATE_BAD": "a"}):
            result, _ = lc.axiom_audit(self.base, self.base, self.gate, self.gate_path, self.scope, self.base)
        self.assertEqual(result["result"], "failed")

    def test_the_kernel_replays_every_module_one_per_run(self):
        result, replayed = lc.kernel_check(self.base, self.base, self.gate, self.gate_path, self.scope, self.base)
        self.assertEqual(result, {"result": "passed", "modules": 3})
        self.assertEqual(replayed, {"M1", "M2", "M3"})
        tail = ["--input", str(self.base), "--strict"]
        self.assertEqual(self.calls(), [["kernel-check", "--module", m, *tail] for m in ("M1", "M2", "M3")])
        self.assertEqual(len(json.loads((self.base / "kernel-check.json").read_text(encoding="utf-8"))), 3)
        with mock.patch.dict(os.environ, {"GATE_MODE": "kernel-failed"}):
            result, replayed = lc.kernel_check(self.base, self.base, self.gate, self.gate_path, self.scope, self.base)
        self.assertEqual((result["result"], replayed), ("failed", {"M1", "M2"}))
        with mock.patch.dict(os.environ, {"GATE_MODE": "kernel-timeout"}):
            result, _ = lc.kernel_check(self.base, self.base, self.gate, self.gate_path, self.scope, self.base)
        self.assertEqual((result["result"], result["reason"]), ("not run", "kernel_check_timeout 600s budget"))

    def test_nothing_built_is_no_verdict(self):
        empty = lc.Scope([], {})
        self.assertEqual(lc.axiom_audit(self.base, self.base, self.gate, self.gate_path, empty, self.base),
                         ({"result": "not run", "reason": "no module of the library is built"}, set()))
        self.assertEqual(lc.kernel_check(self.base, self.base, self.gate, self.gate_path, empty, self.base)[0],
                         {"result": "not run", "reason": "no module of the library is built"})
        self.assertFalse(self.log.exists())


@unittest.skipIf(GATE is None, "the lean-strict-verification-gate runtime is not in this checkout")
class ScopeAndNameTests(unittest.TestCase):
    """What the gate can name, and the axiom-audit and kernel-check result of each name."""

    def test_the_scope_keeps_apart_what_the_gate_cannot_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            write(repo / "Paper.lean", "import Paper.A\nimport Paper.B\n")
            write(repo / "Paper/A.lean", "namespace Paper\ntheorem t : True := trivial\n"
                                         "private theorem p : True := trivial\ndef d : Nat := 1\nend Paper\n")
            write(repo / "Paper/B.lean", "theorem Paper.u : True := trivial\n")
            for module in ("Paper", "Paper/A"):
                write(repo / ".lake/build/lib/lean" / f"{module}.olean", "")
            library, _ = lc.library_modules(repo, ["Paper"], GATE)
            facts = {"Paper.d": {"kind": "def", "module": "Paper.A"}, "Paper.A": {"kind": "module"},
                     "Mathlib.x": {"kind": "def", "module": "Mathlib.X"}}
            scope = lc.audit_scope(repo, library, facts, GATE)
            self.assertEqual(scope.modules, ["Paper", "Paper.A"])
            self.assertEqual(scope.names, {"Paper": [], "Paper.A": ["Paper.t", "Paper.d"]})
            self.assertEqual(scope.private, {"Paper.A": ["Paper.p"]})
            self.assertEqual(scope.unbuilt, {"Paper.B": ["Paper.u"]})
            self.assertEqual(lc.unchecked(scope), ["Paper.p", "Paper.u"])

    def test_each_name_gets_its_own_result_or_says_why_not(self):
        facts = {"P.t": {"kind": "theorem", "module": "P.A"}, "P.d": {"kind": "def", "module": "P.A"},
                 "M.x": {"kind": "def", "module": "M.X"}, "P.A": {"kind": "module"},
                 "P.p": {"kind": "theorem", "module": "P.A"}, "Gone": {"kind": "missing"}}
        scope = lc.Scope(["P.A"], {"P.A": ["P.t", "P.d"]}, private={"P.A": ["P.p"]})
        passed = {"result": "passed", "declarations": 2, "batches": 1}
        results = lc.name_results(sorted(facts), facts, scope, passed, {"P.t", "P.d"},
                                  {"result": "passed", "modules": 1, "batches": 1}, {"P.A"})
        ok = {"result": "passed"}
        outside = {"result": "not checked individually",
                   "reason": "declared in M.X, which is not a built module of this library"}
        self.assertEqual(results["P.t"], {"axiom-audit": ok, "kernel-check": ok})
        self.assertEqual(results["P.d"], {"axiom-audit": ok, "kernel-check": ok})
        self.assertEqual(results["M.x"], {"axiom-audit": outside, "kernel-check": outside})
        self.assertEqual(results["P.A"]["axiom-audit"]["reason"],
                         "the module holds private declarations, which the audit cannot name")
        self.assertEqual(results["P.A"]["kernel-check"], ok)
        self.assertEqual(results["P.p"], {"axiom-audit": {"result": "not checked individually", "reason":
                                                          "a private declaration, which the audit cannot name"},
                                          "kernel-check": ok})
        self.assertEqual(results["Gone"]["axiom-audit"]["reason"], "not found in the built library")
        # A library result that did not pass is every name's result, without its counts.
        stopped = {"result": "not run", "reason": "audit_timeout 600s", "declarations": 2, "batches": 1}
        results = lc.name_results(["P.t"], facts, scope, stopped, set(), stopped, set())
        self.assertEqual(results["P.t"], {"axiom-audit": {"result": "not run", "reason": "audit_timeout 600s"},
                                          "kernel-check": {"result": "not run", "reason": "audit_timeout 600s"}})


class JudgeTests(unittest.TestCase):
    """One main theorem frozen and judged by the gate, or the reason it was not."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.gate_path = base / "gate.py"
        write(self.gate_path, FAKE_GATE)
        self.log = base / "gate.log"
        patcher = mock.patch.dict(os.environ, {"GATE_LOG": str(self.log)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.repo, self.store, self.input, self.work, self.out = (base / n for n in ("repo", "store", "input", "work",
                                                                                      "out"))
        for directory in (self.store, self.input, self.work, self.out):
            directory.mkdir()
        write(self.repo / "audit/Main/AASChallenge.lean", "theorem P.main : True := sorry\n")
        self.theorem = {"lean_name": "P.main", "allowed_axioms": ["propext", "Quot.sound"],
                        "challenge": {"path": "audit/Main", "sha256": "c" * 64, "solution_module": "P.Main"}}

    def judge(self, theorem: dict | None = None, **changes) -> dict:
        options = {"store": self.store, "input_dir": self.input, "toolchain": "leanprover/lean4:v4.37.0",
                   "limits": ["--timeout", "60", "--memory-limit", "1K", "--min-free-disk", "1K"],
                   "memory_limit": "1K", "work": self.work, "index": 1, "out": self.out, **changes}
        with mock.patch.object(lc, "host_ready", return_value=changes.pop("ready", True)):
            return lc.judge_theorem(self.gate_path, self.repo, theorem or self.theorem,
                                    **{k: v for k, v in options.items() if k != "ready"})

    def kept(self) -> dict:
        return json.loads((self.out / "1-comparator.json").read_text(encoding="utf-8"))

    def test_a_theorem_the_gate_does_not_judge_says_why(self):
        cases = [
            ({**self.theorem, "challenge": None}, {}, "no frozen statement", "no receipt"),
            ({**self.theorem, "challenge": {**self.theorem["challenge"], "path": "audit/Gone"}}, {}, "not run",
             "the Challenge is not a directory audit/<name> with AASChallenge.lean; no receipt"),
            ({**self.theorem, "challenge": {**self.theorem["challenge"], "path": "audit/../repo"}}, {}, "not run",
             "the Challenge is not a directory audit/<name> with AASChallenge.lean; no receipt"),
            (self.theorem, {"store": None}, "not run",
             "no trusted Mathlib store: a step before the judge failed; no receipt"),
            (self.theorem, {"ready": False}, "not run", "the machine stayed busy or short of memory; no receipt"),
            (self.theorem, {"input_dir": None}, "not run", "the solution's files could not be assembled; no receipt"),
        ]
        for index, (theorem, changes, status, reason) in enumerate(cases, start=1):
            with self.subTest(status=status, reason=reason):
                result = self.judge(theorem, **{**changes, "index": index})
                self.assertEqual(result, {"theorem": "P.main", "comparator_status": status, "reason": reason})
                kept = json.loads((self.out / f"{index}-comparator.json").read_text(encoding="utf-8"))
                self.assertEqual(kept, result)

    def test_a_freeze_record_that_differs_from_the_correspondence_is_not_judged(self):
        with mock.patch.dict(os.environ, {"FREEZE_SHA": "d" * 64}):
            result = self.judge()
        self.assertEqual(result["comparator_status"], "not run")
        self.assertIn("differs from companion/correspondence.json", result["reason"])
        self.assertEqual([c[0] for c in map(json.loads, self.log.read_text(encoding="utf-8").splitlines())],
                         ["challenge-freeze"])

    def test_the_gate_judges_with_the_frozen_record(self):
        result = self.judge()
        self.assertEqual(result["comparator_status"], "accepted")
        self.assertEqual(self.kept()["comparator_status"], "accepted")
        freeze, judge = map(json.loads, self.log.read_text(encoding="utf-8").splitlines())
        self.assertEqual(freeze[:3], ["challenge-freeze", "--source-dir", str(self.repo / "audit/Main")])
        for needle in (["--theorem", "P.main"], ["--toolchain", "leanprover/lean4:v4.37.0"],
                       ["--permitted-axiom", "propext"], ["--permitted-axiom", "Quot.sound"], ["--paranoid"],
                       ["--timeout", "60"]):
            self.assertIn(needle, [freeze[i:i + len(needle)] for i in range(len(freeze))])
        self.assertEqual(judge[:3], ["comparator", "--input", str(self.input)])
        for needle in (["--challenge-record-sha256", "r" * 64], ["--solution-module", "P.Main"], ["--paranoid"],
                       ["--min-free-disk", "1K"]):
            self.assertIn(needle, [judge[i:i + len(needle)] for i in range(len(judge))])
        with mock.patch.dict(os.environ, {"JUDGE_STATUS": "rejected", "JUDGE_KIND": "axiom"}):
            result = self.judge(index=2)
        self.assertEqual((result["comparator_status"], result["comparator_rejection_kind"]), ("rejected", "axiom"))
        with mock.patch.dict(os.environ, {"GATE_MODE": "silent"}):
            result = self.judge(index=3)
        self.assertEqual((result["comparator_status"], result["reason"]),
                         ("not run", "the gate printed no result; no receipt"))
        # The receipt stays with the results when it is the file the gate hashed.
        receipt = self.out.parent / "receipt.json"
        with mock.patch.dict(os.environ, {"RECEIPT": str(receipt)}):
            self.judge(index=4)
        self.assertEqual((self.out / "4-receipt.json").read_bytes(), b'{"run": "receipt"}')
        with mock.patch.dict(os.environ, {"RECEIPT": str(receipt), "RECEIPT_SHA": "0" * 64}):
            self.judge(index=5)
        self.assertFalse((self.out / "5-receipt.json").exists())

    @unittest.skipUnless(Path("/proc/meminfo").is_file(), "the memory check reads /proc/meminfo")
    def test_a_judge_waits_for_a_quiet_machine_with_enough_memory(self):
        self.assertEqual(lc.memory_kib("8G"), 8 * 1024 ** 2)
        self.assertEqual(lc.memory_kib("2048"), 2)
        self.assertEqual((lc.HOST_READY_ATTEMPTS, lc.HOST_READY_PAUSE), (10, 30))
        with mock.patch.object(lc, "HOST_READY_PAUSE", 0), mock.patch.object(lc, "HOST_READY_ATTEMPTS", 2):
            with mock.patch.object(lc.os, "getloadavg", return_value=(0.0, 0.0, 0.0)):
                self.assertTrue(lc.host_ready("1K"))
                self.assertFalse(lc.host_ready("1024T"))
            with mock.patch.object(lc.os, "getloadavg", return_value=(1000.0, 0.0, 0.0)) as load:
                self.assertFalse(lc.host_ready("1K"))
                self.assertEqual(load.call_count, 2)


@unittest.skipIf(GATE is None, "the lean-strict-verification-gate runtime is not in this checkout")
class CommandTests(unittest.TestCase):
    """The judge and lean-checks commands around these steps."""

    def correspondence(self, repo: Path, theorems: list[dict]) -> None:
        write(repo / "companion/correspondence.json",
              json.dumps({"schema_version": "paper-companion.correspondence.v1", "theorems": theorems}))

    def test_judge_records_every_theorem_and_the_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, out = Path(tmp) / "repo", Path(tmp) / "out"
            write(repo / "lean-toolchain", "leanprover/lean4:v4.37.0\n")
            write(repo / "audit/Main/AASChallenge.lean", "theorem P.c : True := sorry\n")
            base = {"paper_label": "Theorem", "allowed_axioms": ["propext"], "review": {"status": "pending"}}
            self.correspondence(repo, [
                {**base, "lean_name": "P.a", "challenge": None},
                {**base, "lean_name": "P.b", "challenge": {"path": "audit/Gone", "sha256": "0" * 64,
                                                           "solution_module": "P.Main"}},
                {**base, "lean_name": "P.c", "challenge": {"path": "audit/Main", "sha256": "1" * 64,
                                                           "solution_module": "P.Main"}}])
            code, report = run("judge", "--repo", str(repo), "--out", str(out), "--timeout", "60",
                               "--memory-limit", "1G", "--min-free-disk", "1G", env=plain_env())
            self.assertEqual(code, 1, report)
            self.assertEqual([(c["name"], c["status"]) for c in report["checks"]],
                             [("P.a", "not_run"), ("P.b", "not_run"), ("P.c", "not_run")])
            records = [json.loads((out / f"{i}-comparator.json").read_text(encoding="utf-8")) for i in (1, 2, 3)]
            self.assertEqual([r["comparator_status"] for r in records], ["no frozen statement", "not run", "not run"])
            self.assertIn("no trusted Mathlib store", records[2]["reason"])
            self.assertEqual((out / "theorems.tsv").read_text(encoding="utf-8").split("\n")[0].split("\t"),
                             ["P.a", "-", "-", "-", "propext"])
            run_record = json.loads((out / "run.json").read_text(encoding="utf-8"))
            self.assertEqual((run_record["where"], run_record["workflow"]), ("author-machine", "judge"))
            self.assertRegex(run_record["content_fingerprint"], r"^[0-9a-f]{64}$")
            # Without the limits the author chose, no theorem is judged.
            code, report = run("judge", "--repo", str(repo), "--out", str(out), "--store", str(repo),
                               env=plain_env())
            self.assertEqual(json.loads((out / "3-comparator.json").read_text(encoding="utf-8"))["reason"],
                             "the comparator limits are not set; no receipt")

    def test_lean_checks_compiles_nothing_when_the_scan_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, out = Path(tmp) / "repo", Path(tmp) / "out"
            write(repo / "lakefile.toml", 'name = "P"\n\n[[lean_lib]]\nname = "Paper"\n')
            write(repo / "lake-manifest.json", json.dumps({"packages": []}))
            write(repo / "Paper.lean", "#eval IO.println \"ran\"\n")
            write(repo / "Paper/Meta/AxiomsAudit.lean", "import Paper\n")
            write(repo / "paper/main.tex", "% lax begin Paper.d\n\\begin{theorem}x\\end{theorem}\n% lax end\n")
            base = {"paper_label": "Theorem", "allowed_axioms": [], "review": {"status": "pending"}, "challenge": None}
            self.correspondence(repo, [{**base, "lean_name": "Paper.t"}])
            # The fake tools would leave a mark if anything ran them.
            for tool in ("lake", "lean"):
                write(Path(tmp) / "bin" / tool, f"#!/bin/sh\ntouch {Path(tmp) / 'ran'}\n")
                (Path(tmp) / "bin" / tool).chmod(0o755)
            code, report = run("lean-checks", "--repo", str(repo), "--lean-bin", str(Path(tmp) / "bin"),
                               "--out", str(out), env=plain_env())
            self.assertEqual(code, 1, report)
            checks = {c["name"]: c for c in report["checks"]}
            self.assertEqual(checks["scan"]["status"], "fail")
            self.assertIn("Paper.lean: unsafe_construct #eval", checks["scan"]["detail"])
            for name in ("build", "sorry", "lean_facts", "axioms", "axiom_audit", "kernel_check"):
                self.assertEqual(checks[name]["status"], "not_run", name)
            self.assertFalse((Path(tmp) / "ran").exists())
            record = json.loads((out / "verify-lean.json").read_text(encoding="utf-8"))
            self.assertEqual(record["build"], {"result": "not run",
                                               "reason": "the scan did not pass, so nothing was compiled"})
            self.assertEqual(record["names"]["Paper.d"]["kernel-check"]["result"], "not run")
            run_record = json.loads((out / "run.json").read_text(encoding="utf-8"))
            self.assertEqual((run_record["where"], run_record["workflow"]), ("author-machine", "lean-checks"))
            code, again = run("lean-checks", "--repo", str(repo), "--lean-bin", str(Path(tmp) / "bin"),
                              "--out", str(out), env=plain_env())
            self.assertEqual((code, again["status"]), (2, "usage_error"))


if __name__ == "__main__":
    unittest.main()
