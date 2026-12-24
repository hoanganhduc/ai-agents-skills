"""Multi-file challenges of the Lean gate: freeze a directory, build and export it, judge with it.

A multi-file challenge keeps the module names of the project it comes from,
because a private name includes its module's name. challenge-freeze
--source-dir checks the directory, builds and exports it in the sandbox and
pins every file and the export; comparator hands the export to lake
comparator --challenge-from-export. The admission tests stand in for the
build; the build and judge tests run the gate's wrapper program with a fake
toolchain and a fake bwrap on Linux, as the comparator run tests do.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

sys.dont_write_bytecode = True
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

import test_lean_gate_challenge as challenge_tests  # noqa: E402
import test_lean_gate_comparator as comparator_tests  # noqa: E402

gate = comparator_tests.gate
DEFAULT_TOOLCHAIN = challenge_tests.DEFAULT_TOOLCHAIN
SANCTIONED = ["Classical.choice", "Quot.sound", "propext"]
ROOT_TEXT = "import Dep.Defs\n\ntheorem two_eq : Dep.two = 2 := by\n  sorry\n"
DEFS_TEXT = "namespace Dep\ndef two : Nat := 2\nend Dep\n"
FILES = {"AASChallenge.lean": ROOT_TEXT, "Dep/Defs.lean": DEFS_TEXT}
EXPORT = '{"meta":{"exporter":{"name":"lean4export"}}}\n{"in":1}\n'
TARGETS = [
    *gate.COMPARATOR_QUOT_TARGETS,
    "two_eq",
    *SANCTIONED,
    *gate.COMPARATOR_PRIMITIVE_TARGETS,
]


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _mode(path: Path) -> int:
    return stat.S_IMODE(os.lstat(path).st_mode)


def _kinds(payload: dict[str, Any]) -> list[str]:
    return [finding["kind"] for finding in payload["findings"]]


def _source(root: Path, files: dict[str, str]) -> Path:
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        # newline="\n": the digests below are of these bytes, and Windows would write CRLF.
        path.write_text(text, encoding="utf-8", newline="\n")
    return root


def _files_record(files: dict[str, str], export: bytes, toolchain_files: dict[str, str]) -> dict[str, Any]:
    digests = {relative: _sha256(text.encode("utf-8")) for relative, text in files.items()}
    return {
        "schema_version": gate.CHALLENGE_FILES_RECORD_SCHEMA,
        "challenge_sha256": gate.files_digest(digests),
        "challenge_module": "AASChallenge",
        "challenge_files": digests,
        "export_sha256": _sha256(export),
        "theorem_names": ["two_eq"],
        "definition_names": [],
        "permitted_axioms": SANCTIONED,
        "paranoid": False,
        "toolchain": {"spec": DEFAULT_TOOLCHAIN, "files": dict(toolchain_files)},
        "workspace": {"kind": "core"},
        "allowed_import_roots": ["Init", "Lake", "Lean", "Std"],
    }


def _write_frozen(
    directory: Path, files: dict[str, str], export: bytes, record: dict[str, Any]
) -> tuple[Path, str]:
    """A frozen multi-file challenge as challenge-freeze writes it; the record's path and digest."""

    directory.mkdir(mode=0o700)
    for relative, text in files.items():
        path = directory / "challenge" / relative
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        comparator_tests._write_private(path, text.encode("utf-8"))
    comparator_tests._write_private(directory / "challenge.export", export)
    data = comparator_tests._canonical_record_bytes(record)
    return comparator_tests._write_private(directory / "challenge.json", data), _sha256(data)


class DeclarationModifierTests(unittest.TestCase):
    """The module system's modifiers in the line walk that finds a challenge's theorems."""

    def test_module_system_declarations_and_sections(self) -> None:
        scan = gate.scan_declarations(
            "module\n"
            "public import Init\n"
            "namespace A\n"
            "@[expose] public section\n"
            "public theorem t : True := trivial\n"
            "public meta theorem m : True := trivial\n"
            "end\n"
            "theorem after : True := trivial\n"
            "end A\n"
        )
        self.assertEqual(scan.names, ["A.t", "A.m", "A.after"])
        self.assertEqual(scan.unparsed, [])


class ChallengeFilesFreezeTests(unittest.TestCase):
    """challenge-freeze --source-dir with the sandboxed build stood in for."""

    def setUp(self) -> None:
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.base = Path(os.path.realpath(stack.enter_context(tempfile.TemporaryDirectory())))
        home = self.base / "home"
        home.mkdir()
        elan = self.base / "elan"
        self.toolchain = challenge_tests._comparator_toolchain(
            elan / "toolchains" / "leanprover--lean4---v4.35.0"
        )
        stack.enter_context(
            challenge_tests._readiness_environment(
                home, ELAN_HOME=str(elan), XDG_STATE_HOME=str(self.base / "state")
            )
        )
        self.out = self.base / "frozen"

    def _freeze(self, files: dict[str, str], *, export: Any = None, **options: Any) -> dict[str, Any]:
        source = _source(self.base / "source", files)
        side_effect = export if isinstance(export, Exception) else None
        with mock.patch.object(
            gate,
            "_challenge_files_export",
            return_value=(export or EXPORT).encode("utf-8") if side_effect is None else None,
            side_effect=side_effect,
        ) as build:
            payload = gate.challenge_files_freeze_payload(
                source,
                out_dir=options.pop("out", self.out),
                theorems=options.pop("theorems", ["two_eq"]),
                definitions=[],
                permitted_axioms=[],
                allow_compiler_trust=False,
                paranoid=False,
                toolchain=DEFAULT_TOOLCHAIN,
                **options,
            )
        self.build = build
        return payload

    def test_freezes_every_file_and_the_export(self) -> None:
        payload = self._freeze(FILES)
        self.assertTrue(payload["ok"], payload["findings"])
        self.assertEqual(payload["challenge_files"], 2)
        record_bytes = (self.out / "challenge.json").read_bytes()
        record = json.loads(record_bytes)
        self.assertEqual(set(record), gate.CHALLENGE_FILES_RECORD_KEYS)
        self.assertEqual(record["schema_version"], "aas_lean_challenge_files.v1")
        digests = {relative: _sha256(text.encode("utf-8")) for relative, text in FILES.items()}
        self.assertEqual(record["challenge_files"], digests)
        self.assertEqual(record["challenge_sha256"], gate.files_digest(digests))
        self.assertEqual(record["export_sha256"], _sha256(EXPORT.encode("utf-8")))
        self.assertEqual(record["permitted_axioms"], SANCTIONED)
        self.assertEqual(record["workspace"], {"kind": "core"})
        self.assertEqual(payload["record_sha256"], _sha256(record_bytes))
        self.assertEqual(payload["export_sha256"], record["export_sha256"])
        # Owner-only modes are POSIX; Windows has no mode bits to check.
        posix = os.name == "posix"
        for relative, text in FILES.items():
            path = self.out / "challenge" / relative
            self.assertEqual(path.read_text(encoding="utf-8"), text)
            if posix:
                self.assertEqual(_mode(path), 0o600)
        if posix:
            self.assertEqual(_mode(self.out / "challenge" / "Dep"), 0o700)
        self.assertEqual((self.out / "challenge.export").read_text(encoding="utf-8"), EXPORT)
        if posix:
            self.assertEqual(_mode(self.out / "challenge.export"), 0o600)
        # The export holds what lake comparator exports: the theorems, the axioms
        # and the kernel's built-in constants.
        self.assertEqual(self.build.call_args.kwargs["targets"], TARGETS)
        # The record is what the comparator admits.
        admitted, _, export = gate.admit_challenge_record(
            self.out / "challenge.json", _sha256(record_bytes), self.base / "solution"
        )
        self.assertEqual(admitted, record)
        self.assertEqual(export, EXPORT.encode("utf-8"))

    def test_module_system_root(self) -> None:
        root = (
            "module\n"
            "public import Dep.Defs\n"
            "@[expose] public section\n"
            "public theorem two_eq : Dep.two = 2 := sorry\n"
            "end\n"
        )
        payload = self._freeze({**FILES, "AASChallenge.lean": root})
        self.assertTrue(payload["ok"], payload["findings"])

    def test_refusals(self) -> None:
        cases = {
            "a file that is not Lean": ({**FILES, "notes.txt": "x\n"}, "challenge_directory_invalid"),
            "a file the root does not import": (
                {**FILES, "Extra.lean": "def extra := 1\n"},
                "challenge_file_unused",
            ),
            "an import outside the toolchain": (
                {**FILES, "Dep/Defs.lean": "import Mathlib.Data.Nat\n" + DEFS_TEXT},
                "challenge_import_not_trusted",
            ),
            "an #eval": ({**FILES, "Dep/Defs.lean": DEFS_TEXT + "#eval 1\n"}, "challenge_unsafe_construct"),
            "an axiom": (
                {**FILES, "Dep/Defs.lean": DEFS_TEXT + "axiom bad : False\n"},
                "challenge_unsafe_construct",
            ),
            "no root module": ({"Dep/Defs.lean": DEFS_TEXT}, "theorem_not_declared"),
            "the theorem outside the root": (
                {
                    "AASChallenge.lean": "import Dep.Defs\n",
                    "Dep/Defs.lean": DEFS_TEXT + "theorem two_eq : Dep.two = 2 := sorry\n",
                },
                "theorem_not_declared",
            ),
            "a reserved module": (
                {**FILES, "AASSolution.lean": "def x := 1\n"},
                "challenge_directory_invalid",
            ),
            "a path part that is not a Lean name": (
                {**FILES, "Dep/My-Defs.lean": "def x := 1\n"},
                "challenge_directory_invalid",
            ),
        }
        for label, (files, kind) in cases.items():
            with self.subTest(case=label):
                if (self.base / "source").exists():
                    _remove_tree(self.base / "source")
                payload = self._freeze(files)
                self.assertFalse(payload["ok"])
                self.assertIn(kind, _kinds(payload))
                self.assertFalse(self.out.exists())
                self.build.assert_not_called()

    def test_symlinks_and_bounds(self) -> None:
        source = _source(self.base / "source", FILES)
        os.symlink(source / "Dep" / "Defs.lean", source / "Link.lean")
        payload = self._freeze({})
        self.assertIn("challenge_directory_invalid", _kinds(payload))
        (source / "Link.lean").unlink()
        with mock.patch.object(gate, "CHALLENGE_DIR_MAX_FILES", 1):
            self.assertIn("challenge_directory_invalid", _kinds(self._freeze({})))
        with mock.patch.object(gate, "CHALLENGE_DIR_MAX_TOTAL_BYTES", 10):
            self.assertIn("challenge_directory_invalid", _kinds(self._freeze({})))
        payload = self._freeze({}, out=source / "frozen")
        self.assertIn("output_dir_unusable", _kinds(payload))
        self.assertFalse(self.out.exists())

    def test_a_build_refusal_is_a_finding_and_leaves_nothing(self) -> None:
        refusal = gate.ComparatorRefusal("command_failed", "challenge_build_failed", "lake build exited 1")
        payload = self._freeze(FILES, export=refusal)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["findings"][-1], {"kind": "challenge_build_failed", "detail": "lake build exited 1"})
        self.assertFalse(self.out.exists())

    def test_cli(self) -> None:
        source = _source(self.base / "source", FILES)
        emitted: list[dict[str, Any]] = []
        argv = ["challenge-freeze", "--source-dir", str(source), "--theorem", "two_eq", "--out", str(self.out)]
        with mock.patch.object(gate, "emit", side_effect=emitted.append), mock.patch.object(
            gate, "challenge_files_freeze_payload", return_value={"ok": True}
        ) as freeze:
            code = gate.main([*argv, "--nice", "5", "--lean-threads", "2", "--memory-limit", "8G"])
        self.assertEqual((code, emitted), (0, [{"ok": True}]))
        self.assertEqual(freeze.call_args.args, (source,))
        options = freeze.call_args.kwargs
        self.assertEqual(
            (options["nice"], options["lean_threads"], options["memory_limit"], options["timeout"]),
            (5, 2, "8G", None),
        )
        single = ["challenge-freeze", "--source", str(source / "AASChallenge.lean"), "--theorem", "two_eq"]
        for label, extra in (
            ("a build option with --source", ["--out", str(self.out), "--nice", "5"]),
            ("both sources", ["--out", str(self.out), "--source-dir", str(source)]),
        ):
            with self.subTest(case=label), contextlib.redirect_stderr(_Sink()), self.assertRaises(
                SystemExit
            ) as exit_:
                gate.main([*single, *extra])
            self.assertEqual(exit_.exception.code, 2)


class _Sink:
    def write(self, text: str) -> int:
        return len(text)

    def flush(self) -> None:
        pass


def _remove_tree(path: Path) -> None:
    for directory, directories, names in os.walk(path, topdown=False):
        for name in names:
            os.unlink(os.path.join(directory, name))
        for name in directories:
            target = os.path.join(directory, name)
            (os.unlink if os.path.islink(target) else os.rmdir)(target)
    os.rmdir(path)


@unittest.skipUnless(*comparator_tests.LINUX_RUN)
class ChallengeFilesRunTests(unittest.TestCase):
    """The freeze's sandboxed build and the judge with its export, through the gate's wrapper.

    As in the comparator run tests, a fake toolchain's tools record each call
    and follow scenario.json, and a fake bwrap records its arguments and runs
    the step's command.
    """

    def setUp(self) -> None:
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.base = Path(os.path.realpath(stack.enter_context(tempfile.TemporaryDirectory())))
        home = self.base / "home"
        home.mkdir()
        self.fake = self.base / "fake"
        self.fake.mkdir()
        elan = self.base / "elan"
        self.toolchain = comparator_tests._judge_toolchain(
            elan / "toolchains" / "leanprover--lean4---v4.35.0", self.fake
        )
        self.files = challenge_tests._toolchain_files(self.toolchain)
        bwrap = comparator_tests._fake_bwrap(
            self.base / "opt" / "bubblewrap-0.12.0" / "bin" / "bwrap", self.fake
        )
        self.state = self.base / "state" / "ai-agents-skills" / "comparator"
        cgroup_root = self.base / "cgroup"
        cgroup_root.mkdir()
        events = comparator_tests._fake_cgroup(cgroup_root)
        if events is None:
            self.skipTest("the wrapper reads its cgroup's memory.events, which needs a cgroup v2 path")
        self.events = events
        stack.enter_context(mock.patch.object(gate, "COMPARATOR_CGROUP_ROOT", str(cgroup_root)))
        (self.fake / "settings.json").write_text(
            json.dumps(
                {
                    "memory_events": str(events),
                    "toolchain": str(self.toolchain),
                    "banner": comparator_tests.BANNER,
                    "manifest": comparator_tests.FAKE_MANIFEST,
                    "covers": comparator_tests.BWRAP_COVERS,
                    "isolation": comparator_tests.BWRAP_ISOLATION,
                    "kernel_arguments": comparator_tests.KERNEL_ARGUMENTS,
                }
            ),
            encoding="utf-8",
        )
        stack.enter_context(
            challenge_tests._readiness_environment(
                home,
                ELAN_HOME=str(elan),
                XDG_STATE_HOME=str(self.base / "state"),
                AAS_BWRAP=str(bwrap),
            )
        )

    def _plan(self, plan: dict[str, Any]) -> None:
        (self.fake / "scenario.json").write_text(json.dumps(plan), encoding="utf-8")
        (self.fake / "calls.jsonl").write_bytes(b"")

    def _calls(self, call: str) -> list[dict[str, Any]]:
        lines = (self.fake / "calls.jsonl").read_text(encoding="utf-8").splitlines()
        return [entry for entry in map(json.loads, lines) if entry["call"] == call]

    def _freeze(self, out: Path) -> dict[str, Any]:
        source = _source(self.base / "source", FILES)
        return gate.challenge_files_freeze_payload(
            source,
            out_dir=out,
            theorems=["two_eq"],
            definitions=[],
            permitted_axioms=[],
            allow_compiler_trust=False,
            paranoid=False,
            toolchain=DEFAULT_TOOLCHAIN,
            timeout=60,
        )

    def test_build_and_export(self) -> None:
        outputs = {"resolve": "LEAN_PATH=/lean/path\nPATH=/bin/path\n", "export AASChallenge": EXPORT}
        self._plan({"outputs": outputs})
        payload = self._freeze(self.base / "frozen")
        self.assertTrue(payload["ok"], payload["findings"])
        self.assertEqual((self.base / "frozen" / "challenge.export").read_text(encoding="utf-8"), EXPORT)
        self.assertEqual(
            [(phase["phase"], phase["target"], phase["rc"]) for phase in payload["build"]["phases"]],
            [("resolve", "", 0), ("build", "AASChallenge", 0), ("export", "AASChallenge", 0)],
        )
        self.assertEqual(
            [entry["step"] for entry in self._calls("step")],
            ["resolve", "build AASChallenge", "export AASChallenge"],
        )
        export_args = self._calls("step")[-1]["args"]
        self.assertEqual(export_args, ["AASChallenge", "--", *TARGETS])
        bwrap = [entry["args"] for entry in self._calls("bwrap")]
        self.assertEqual(len(bwrap), 3)
        export_options = bwrap[-1]
        for name, value in (("LEAN_PATH", "/lean/path"), ("PATH", "/bin/path")):
            index = export_options.index(name)
            self.assertEqual(export_options[index - 1 : index + 2], ["--setenv", name, value])
        # The run directory is gone, and the workspace held the files under their names.
        self.assertEqual(os.listdir(self.state / "runs"), [])

    def test_build_failures(self) -> None:
        search_path = {"resolve": "LEAN_PATH=/lean/path\nPATH=/bin/path\n"}
        cases = {
            "the build fails": (
                {"outputs": search_path, "rcs": {"build AASChallenge": 1}},
                "challenge_build_failed",
            ),
            "the export fails": (
                {"outputs": search_path, "rcs": {"export AASChallenge": 1}},
                "challenge_export_failed",
            ),
            "lake env reports no search path": ({}, "challenge_resolve_failed"),
            "the export is empty": ({"outputs": search_path}, "challenge_export_failed"),
            "an out-of-memory kill": (
                {"outputs": search_path, "oom": {"build AASChallenge": 1}},
                "out_of_memory",
            ),
        }
        for index, (label, (plan, kind)) in enumerate(cases.items()):
            with self.subTest(case=label):
                self._plan(plan)
                out = self.base / f"frozen{index}"
                payload = self._freeze(out)
                self.assertFalse(payload["ok"])
                self.assertEqual(_kinds(payload)[-1], kind)
                self.assertFalse(out.exists())
                _remove_tree(self.base / "source")

    def _judge(self, record_path: Path, record_sha: str) -> dict[str, Any]:
        solution = comparator_tests._tree(
            self.base / "solution", {"Solution.lean": "theorem two_eq : True := trivial\n"}
        )
        (self.fake / "calls.jsonl").write_bytes(b"")
        return gate.comparator_payload(
            solution,
            challenge_record=record_path,
            challenge_record_sha256=record_sha,
            solution_modules=["Solution"],
            timeout=60,
            paranoid=False,
            keep_workspace=False,
            memory_limit="off",
        )

    def test_judge_with_the_export(self) -> None:
        steps = [step for step in comparator_tests.PRE_KERNEL_PLAN if step.get("target") != "AASChallenge"]
        self._plan(
            {
                "steps": [*steps, {"step": "kernel", "target": "leanchecker"}],
                "stdout": comparator_tests.ComparatorClassificationTests.ACCEPTED_STDOUT,
                "rc": 0,
            }
        )
        record = _files_record(FILES, EXPORT.encode("utf-8"), self.files)
        record_path, record_sha = _write_frozen(self.base / "frozen", FILES, EXPORT.encode("utf-8"), record)
        payload = self._judge(record_path, record_sha)
        self.assertEqual(payload["comparator_status"], "accepted", payload["findings"])
        [call] = self._calls("comparator")
        flag = [argument for argument in call["args"] if argument.startswith("--challenge-from-export=")]
        self.assertEqual(len(flag), 1)
        self.assertTrue(flag[0].endswith("/challenge.export"))
        self.assertIn("challenge.export", call["run"])
        self.assertNotIn("AASChallenge.lean", call["workspace"])

        # The steps of a judge that builds the challenge are not those of one given its export.
        self._plan(comparator_tests._accepted_plan())
        payload = self._judge(record_path, record_sha)
        self.assertEqual(payload["comparator_status"], "command_failed")
        self.assertIn("inconsistent_run", _kinds(payload))

    def test_admission_of_a_changed_challenge(self) -> None:
        record = _files_record(FILES, EXPORT.encode("utf-8"), self.files)
        cases = {
            "a changed file": ("challenge/Dep/Defs.lean", b"-- changed\n", "challenge_mismatch"),
            "a changed export": ("challenge.export", b"{}\n", "challenge_mismatch"),
        }
        for index, (label, (relative, data, kind)) in enumerate(cases.items()):
            with self.subTest(case=label):
                directory = self.base / f"frozen{index}"
                record_path, record_sha = _write_frozen(directory, FILES, EXPORT.encode("utf-8"), record)
                (directory / relative).write_bytes(data)
                with self.assertRaises(gate.ComparatorRefusal) as refused:
                    gate.admit_challenge_record(record_path, record_sha, self.base / "solution")
                self.assertEqual((refused.exception.status, refused.exception.kind), ("not_run", kind))
        missing = self.base / "frozen-missing"
        record_path, record_sha = _write_frozen(missing, FILES, EXPORT.encode("utf-8"), record)
        (missing / "challenge" / "Dep" / "Defs.lean").unlink()
        with self.assertRaises(gate.ComparatorRefusal) as refused:
            gate.admit_challenge_record(record_path, record_sha, self.base / "solution")
        self.assertEqual(refused.exception.kind, "challenge_unreadable")
        for label, change in (
            ("a digest that is not the files'", {"challenge_sha256": "0" * 64}),
            ("no root module", {"challenge_files": {"Dep/Defs.lean": "1" * 64}}),
            ("a path outside", {"challenge_files": {**record["challenge_files"], "../x.lean": "1" * 64}}),
        ):
            with self.subTest(case=label):
                changed = {**record, **change}
                data = comparator_tests._canonical_record_bytes(changed)
                with self.assertRaises(gate.ComparatorRefusal) as refused:
                    gate._challenge_record_content(data)
                self.assertEqual(refused.exception.kind, "challenge_record_invalid")


if __name__ == "__main__":
    unittest.main()
