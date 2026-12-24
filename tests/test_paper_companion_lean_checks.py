"""paper-companion lean_checks.py and the commands lean-checks, judge and check built on it: the scan rules, the
build and axiom readers, the gate's batches, the result of each name and the comparator runs, with fake tools."""
from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
sys.dont_write_bytecode = True
import tempfile
import time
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
        # Outside the library's import closure: Lake does not compile it, but the scan reads every .lean file.
        write(repo / "scripts/Tool.lean", "def tool := 1\n")
        write(repo / "audit/Main/AASChallenge.lean", "import Mathlib.Data.Nat\nimport Batteries.Data\n"
                                                     "import Paper.A\ntheorem a : True := sorry\n")
        write(repo / "audit/Main/Paper/A.lean", "import Mathlib.Data.Nat\ndef x := 1\n")
        return repo

    def scan(self, repo: Path, roots: tuple[str, ...] = ("Paper",)) -> tuple[dict, list[dict]]:
        library, problems = lc.library_modules(repo, list(roots), GATE)
        return lc.scan(repo, library, problems, GATE)

    def test_the_library_and_the_challenges_pass_with_imports_allowed_by_rule(self):
        with tempfile.TemporaryDirectory() as tmp:
            result, records = self.scan(self.repo(Path(tmp)))
            self.assertEqual(result, {"result": "passed", "files": 6}, records)
            self.assertEqual([(r["file"], r["stage"]) for r in records],
                             [("Paper/A.lean", "final_candidate"), ("Paper/Meta/AxiomsAudit.lean", "final_candidate"),
                              ("Paper.lean", "final_candidate"), ("scripts/Tool.lean", "final_candidate"),
                              ("audit/Main/AASChallenge.lean", "stub"), ("audit/Main/Paper/A.lean", "stub")])

    def test_every_lean_file_is_scanned_whatever_imports_it(self):
        cases = [
            # Lean reads `prelude import X` on one line as an import of X; so does the gate now.
            ("Paper.lean", "prelude import Paper.Hidden\n", "Paper/Hidden.lean", "#eval 1\n",
             "Paper/Hidden.lean: unsafe_construct #eval"),
            ("Paper.lean", "module import Paper.Hidden\n", "Paper/Hidden.lean", "#eval 1\n",
             "Paper/Hidden.lean: unsafe_construct #eval"),
            # A file nothing imports, and a suffix in capitals, which a file system without case reads as .lean.
            ("scripts/Tool.lean", "def tool := 1\n", "scripts/Other.LEAN", "#eval 1\n",
             "scripts/Other.LEAN: unsafe_construct #eval"),
        ]
        for importer, header, path, text, finding in cases:
            with self.subTest(header=header, path=path), tempfile.TemporaryDirectory() as tmp:
                repo = self.repo(Path(tmp))
                write(repo / importer, header)
                write(repo / path, text)
                result, _ = self.scan(repo)
                self.assertIn(finding, result["reason"])
        self.assertEqual(GATE.imported_modules("prelude import A.B\nimport C\n"), ["A.B", "C"])
        self.assertEqual(GATE.imported_modules("module\npublic meta import all A\n"), ["A"])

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
            write(repo / "Paper/A.lean", "import Other.Thing\n")
            result, _ = self.scan(repo)
            # Reported once, by the rule, not again as the gate's non_allowlisted_import.
            self.assertEqual(result["reason"].count("Other.Thing"), 1)

    def test_a_package_folder_that_cannot_be_looked_at_or_listed_gives_no_root_and_counts_as_unresolved(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.repo(Path(tmp))
            looked_at, listed = Path.is_dir, Path.iterdir

            def is_dir(path):
                if path.name == "dep":
                    raise OSError(36, "File name too long")
                return looked_at(path)

            def iterdir(path):
                if path.name == "frontier":
                    raise PermissionError(13, "Permission denied")
                return listed(path)

            with mock.patch.object(Path, "is_dir", is_dir), mock.patch.object(Path, "iterdir", iterdir):
                unread: list[str] = []
                self.assertEqual(lc.package_roots(repo, [("dep", None), ("frontier", None), ("mathlib", None)],
                                                  unread), {"Mathlib"})
                self.assertEqual(unread, ["dep", "frontier"])
                self.assertEqual(lc.shadowed_roots(repo, ["Paper"]), [])
                result, _ = self.scan(repo)
            self.assertIn("packages of lake-manifest.json not resolved under .lake/packages: dep, frontier",
                          result["reason"])

    def test_a_library_root_that_is_a_root_of_a_pinned_package_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.repo(Path(tmp))
            write(repo / "lake-manifest.json", json.dumps({"packages": [{"name": "«dep»"}, {"name": "frontier"},
                                                                       {"name": "batteries"}]}))
            self.assertEqual(lc.shadowed_roots(repo, ["Paper", "Dep", "Frontier.Graphs", "Batteries"]), [
                "the library root Dep is a module root of a pinned package",
                "the library root Frontier.Graphs is a module root of a pinned package",
                "the library root Batteries is a module root of a pinned package"])

    def test_notes_beside_the_challenges_are_not_scanned_and_a_lean_file_there_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.repo(Path(tmp))
            write(repo / "audit/README.md", "#eval 1\n")
            write(repo / "audit/.gitkeep", "")
            self.assertEqual(self.scan(repo)[0]["result"], "passed")
            write(repo / "audit/Loose.lean", "theorem a : True := trivial\n")
            result, _ = self.scan(repo)
            self.assertIn("audit/Loose.lean is not a Challenge directory", result["reason"])

    @unittest.skipIf(shutil.which("git") is None, "needs git")
    def test_committed_lake_content_and_build_outputs_are_problems_before_lake_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.repo(Path(tmp))
            git = lambda *a: subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True)
            git("init", "-q")
            git("add", "Paper.lean")
            self.assertEqual(lc.committed_build_outputs(repo), [])
            write(repo / "Paper/A.olean", "")
            git("add", "-f", ".lake/packages/dep/Dep.lean", "Paper/A.olean")
            self.assertEqual(lc.committed_build_outputs(repo), [".lake/packages/dep/Dep.lean", "Paper/A.olean"])
            self.assertIn("build outputs are committed, so Lake would compile nothing: .lake/packages/dep/Dep.lean, "
                          "Paper/A.olean", "; ".join(lc.lakefile(repo)[1]))
        # Capitals, in a repository of their own: where names have no case, .LAKE is the .lake folder.
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            write(repo / ".LAKE/package-overrides.json", "{}")
            write(repo / "Paper/B.TRACE", "")
            subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repo), "add", "-f", ".LAKE/package-overrides.json", "Paper/B.TRACE"],
                           check=True, capture_output=True)
            self.assertEqual(lc.committed_build_outputs(repo), [".LAKE/package-overrides.json", "Paper/B.TRACE"])


class LakefileTests(unittest.TestCase):
    """lakefile.toml, read by the narrow grammar the scan covers, and lakefile.lean, which Lake runs."""

    TEMPLATE = (RUNTIME / "companion-template/lakefile.toml").read_text(encoding="utf-8")

    def test_the_template_and_a_library_with_roots_are_read(self):
        text = self.TEMPLATE.replace("{{LEAN_PACKAGE}}", "Paper").replace("{{MATHLIB_REV}}", "a" * 40)
        self.assertEqual(lc.read_lakefile(text), (["Paper"], []))
        text += ('\n[[require]]\nname = "cslib"\nscope = "leanprover"\ngit = "https://github.com/leanprover/cslib"\n'
                 f'rev = "{"b" * 40}"  # a comment\n\n[leanOptions]\nautoImplicit = false\n'
                 'maxHeartbeats = 400000\n\n[[lean_lib]]\nname = "Extra"\nroots = ["Extra.A", "Extra.B\'"]\n')
        self.assertEqual(lc.read_lakefile(text), (["Paper", "Extra.A", "Extra.B'"], []))
        self.assertEqual(lc.read_lakefile(text.replace("\n", "\r\n")), (["Paper", "Extra.A", "Extra.B'"], []))

    def test_what_the_reader_refuses(self):
        base = 'name = "P"\ndefaultTargets = ["Paper"]\n\n[[lean_lib]]\nname = "Paper"\n'
        cases = [
            ('srcDir = "src"\n' + base, "srcDir"),
            (base + 'srcDir = "src"\n', "srcDir"),
            (base + 'globs = ["Paper.+"]\n', "globs"),
            (base + 'buildDir = "out"\n', "buildDir"),
            (base + 'moreLeanArgs = ["-Dx"]\n', "moreLeanArgs"),
            (base + 'extraDepTargets = ["t"]\n', "extraDepTargets"),
            (base + '\n[[lean_exe]]\nname = "cache"\nroot = "Main"\n', "[[lean_exe]]"),
            (base + '\n[[require]]\nname = "dep"\npath = "../dep"\n', "path"),
            (base + '\n[[require]]\nname = "dep"\ngit = "https://example.org/dep"\nrev = "main"\n',
             "the requirement dep is not an https git address pinned to a commit"),
            # Lake fetches a git address that names a path of the repository from that path.
            (base + f'\n[[require]]\nname = "dep"\ngit = "vendor/dep.git"\nrev = "{"a" * 40}"\n',
             "the requirement dep is not an https git address pinned to a commit"),
            (base + f'\n[[require]]\nname = "dep"\ngit = "https://example.org/dep"\nrev = "{"a" * 40}"\n'
                    'subDir = "../../../vendor/x"\n', "subDir"),
            # A line separator inside a comment ends the comment for Python but not for Lake.
            (base + "# notes\u2028[leanOptions]\nsrcDir = \"src\"\n", "other than printable ASCII"),
            # Valid TOML outside the grammar, or invalid TOML, is a finding, not a traceback.
            (base + 'description = "A\tpaper"\n', "description"),
            (base + "\n[leanOptions]\nmaxHeartbeats = 0400000\n", "maxHeartbeats"),
            ('name = "P"\ndefaultTargets = true\n\n[[lean_lib]]\nname = "Paper"\n', "defaultTargets is not a list"),
            # A library named after Lean or what `lake exe cache get` compiles would be compiled into it.
            (base + '\n[[lean_lib]]\nname = "Cache"\n', "the library root Cache is a module root of Lean"),
            (base + '\n[[lean_lib]]\nname = "Extra"\nroots = ["Batteries.Tactic"]\n',
             "the library root Batteries.Tactic is a module root of Lean"),
            # Lake uses a package's name as a folder name under .lake/packages without confining it.
            *[(base + f'\n[[require]]\nname = "{name}"\ngit = "https://example.org/dep"\nrev = "{"a" * 40}"\n',
               f"the requirement name {name!r} is not a plain package name")
              for name in ("..", "../..", "../../vendor/x")],
            (base + '\n[[require]]\nname = "dep"\nscope = "x"\nversion = "1.0"\n', "version"),
            (base + "\n  [[lean_lib]]\n  name = \"Q\"\n", "[[lean_lib]]"),
            (base + "\n[[lean_lib]]\nname = 'Q'\n", "name = 'Q'"),
            (base + 'lean_lib = [{name = "Q"}]\n', "lean_lib"),
            (base + 'roots = ["Paper",\n  "Q"]\n', "roots"),
            ('name = "P"\ndefaultTargets = ["Tool"]\n\n[[lean_lib]]\nname = "Paper"\n',
             "the default target Tool is not a [[lean_lib]] of this file"),
            (base + '\n[[lean_lib]]\nname = "Q"\nroots = ["not a module"]\n', "needs a name and module roots"),
        ]
        for text, needle in cases:
            with self.subTest(needle=needle):
                _, problems = lc.read_lakefile(text)
                self.assertTrue(problems)
                self.assertIn(needle, "; ".join(problems))

    def test_a_lakefile_lean_anywhere_and_a_missing_lakefile_toml_are_problems(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            roots, problems = lc.lakefile(repo)
            self.assertEqual(roots, [])
            self.assertIn("lakefile.toml could not be read", problems[0])
            write(repo / "lakefile.toml", 'name = "P"\n\n[[lean_lib]]\nname = "Paper"\n')
            write(repo / "lake-manifest.json", json.dumps({"version": "1.3.0", "packages": []}))
            write(repo / "vendor/dep/lakefile.lean", "import Lake\n")
            # A file system without case opens Lakefile.lean when Lake asks for lakefile.lean.
            write(repo / "vendor/other/Lakefile.lean", "import Lake\n")
            write(repo / ".lake/packages/mathlib/lakefile.lean", "import Lake\n")
            self.assertEqual(lc.lakefile(repo), (["Paper"], [
                "vendor/dep/lakefile.lean: Lake runs a lakefile.lean, which the scan cannot cover; use lakefile.toml",
                "vendor/other/Lakefile.lean: Lake runs a lakefile.lean, which the scan cannot cover; use lakefile.toml"]))
            write(repo / ".lake/package-overrides.json", "{}")
            self.assertIn(".lake/package-overrides.json: Lake takes these packages in place of the pinned ones",
                          lc.lakefile(repo)[1])
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            write(repo / "lakefile.toml", 'name = "P"\n\n[[lean_lib]]\nname = "Paper"\n')
            write(repo / "lake-manifest.json", json.dumps({"packages": []}))
            write(repo / ".lake/build/x", "")
            listed = Path.iterdir

            def iterdir(path):
                if path.name == ".lake":
                    raise PermissionError(13, "Permission denied")
                return listed(path)

            with mock.patch.object(Path, "iterdir", iterdir):
                self.assertIn(".lake could not be listed, so a package-overrides.json in it cannot be ruled out",
                              "; ".join(lc.lakefile(repo)[1]))
        if POSIX:
            # A .lake linked to another disk is read through the link, as Lake reads it.
            with tempfile.TemporaryDirectory() as tmp:
                repo = Path(tmp) / "repo"
                write(repo / "lakefile.toml", 'name = "P"\n\n[[lean_lib]]\nname = "Paper"\n')
                write(repo / "lake-manifest.json", json.dumps({"packages": []}))
                write(Path(tmp) / "elsewhere/package-overrides.json", "{}")
                (repo / ".lake").symlink_to(Path(tmp) / "elsewhere", target_is_directory=True)
                self.assertEqual(lc.lakefile(repo)[1], [
                    ".lake/package-overrides.json: Lake takes these packages in place of the pinned ones"])

    def test_the_manifest_must_take_every_package_from_its_pinned_https_address(self):
        rev, other = "a" * 40, "b" * 40
        entry = {"type": "git", "url": "https://github.com/o/dep", "rev": rev, "name": "«dep»", "subDir": None,
                 "configFile": "lakefile.toml", "manifestFile": "lake-manifest.json", "inherited": False,
                 "scope": "", "inputRev": rev}
        inherited = {**entry, "name": "batteries", "url": "https://github.com/o/batteries", "rev": other,
                     "configFile": "lakefile.lean", "inherited": True, "inputRev": "main"}
        lakefile = ('name = "P"\n\n[[require]]\nname = "dep"\ngit = "https://github.com/o/dep"\n'
                    f'rev = "{rev}"\n\n[[lean_lib]]\nname = "Paper"\n')
        cases = [
            ({}, ""),
            ({"packagesDir": "vendor"}, "packagesDir is not .lake/packages"),
            ({"packages": [entry, {**inherited, "type": "path", "dir": "vendor/inner"}]},
             "batteries is not a git package"),
            ({"packages": [entry, {**inherited, "url": "vendor/batteries.git"}]},
             "the address of batteries is not an https address"),
            ({"packages": [entry, {**inherited, "subDir": "../../../vendor/x"}]}, "batteries lies in a subDir"),
            ({"packages": [{**entry, "configFile": "../../../companion/build.lean"}, inherited]},
             "the configFile of dep is not a plain file name"),
            ({"packages": [{**entry, "rev": other}, inherited]}, "does not pin dep as its own requirement"),
            ({"packages": [{**entry, "inherited": True}, inherited]}, "does not pin dep as its own requirement"),
            ({"packages": [inherited]}, "does not pin dep as its own requirement"),
            ({"extra": 1}, "lake-manifest.json: extra is a key Lake does not write"),
            ({"packages": [entry, {**inherited, "extra": 1}]}, "batteries: extra is a key Lake does not write"),
            ({"lakeDir": "out"}, "lakeDir is not .lake"),
            ({"packages": [entry, {**inherited, "manifestFile": "../m.json"}]},
             "the manifestFile of batteries is not a plain file name"),
            *[({"packages": [entry, {**inherited, "name": name}]},
               f"the package name {name.strip('«»')!r} is not a plain package name")
              for name in ("«..»", "«../..»", "«../../vendor/x»")],
        ]
        for change, needle in cases:
            with self.subTest(needle=needle), tempfile.TemporaryDirectory() as tmp:
                repo = Path(tmp)
                write(repo / "lakefile.toml", lakefile)
                write(repo / "lake-manifest.json", json.dumps({"version": "1.3.0", "packagesDir": ".lake/packages",
                                                               "packages": [entry, inherited], "name": "P",
                                                               "lakeDir": ".lake", **change}))
                problems = lc.lakefile(repo)[1]
                if needle:
                    self.assertIn(needle, "; ".join(problems))
                else:
                    self.assertEqual(problems, [])
        with tempfile.TemporaryDirectory() as tmp:
            # Lake tries an address as a path of the repository first: https: can be a folder name.
            repo = Path(tmp)
            write(repo / "lakefile.toml", lakefile)
            write(repo / "lake-manifest.json", json.dumps({"packages": [entry]}))
            if POSIX:
                write(repo / "https:/github.com/o/dep/lakefile.toml", "")
                self.assertIn("the address of dep is not an https address Lake can only fetch",
                              "; ".join(lc.lakefile(repo)[1]))
            (repo / "lake-manifest.json").unlink()
            self.assertIn("lake-manifest.json is missing", "; ".join(lc.lakefile(repo)[1]))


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

    def test_the_axioms_are_read_from_the_environment_not_from_printed_text(self):
        log = ('{"name":"P.a","axioms":["propext","Classical.choice"]}\n{"name":"P.b","axioms":[]}\n'
               '{"name":"Gone","missing":true}\n'
               # What a `#print "..."` line of the library could print is not read.
               "'P.b' depends on axioms: [sorryAx]\n")
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lean_bin = self.fake(base)
            with mock.patch.dict(os.environ, {"FAKE_LOG": log, "FAKE_STATUS": "0", "ARGS_FILE": str(base / "args")}):
                found = lc.lean_axioms(base, lean_bin, ["Paper", "Extra"], ["P.a", "P.b", "Gone"], base / "axioms.txt")
            self.assertEqual(found, {"P.a": ["Classical.choice", "propext"], "P.b": [], "Gone": None})
            listing = base / "axioms.names"
            self.assertEqual((base / "args").read_text(encoding="utf-8").split(),
                             ["env", str(lean_bin / "lean"), "--run", str(RUNTIME / "site/companion_axioms.lean"),
                              "Paper", "Extra", "--", f"@{listing}"])
            self.assertEqual(listing.read_text(encoding="utf-8"), "P.a\nP.b\nGone\n")
            with mock.patch.dict(os.environ, {"FAKE_LOG": "boom", "FAKE_STATUS": "1",
                                              "ARGS_FILE": str(base / "args")}):
                with self.assertRaisesRegex(ValueError, "companion_axioms.lean exited 1: boom"):
                    lc.lean_axioms(base, lean_bin, ["Paper"], ["P.a"], base / "axioms.txt")

    def test_each_main_theorem_uses_only_allowed_axioms(self):
        theorems = [{"lean_name": "P.a", "allowed_axioms": ["propext", "Classical.choice", "Quot.sound"]},
                    {"lean_name": "P.b", "allowed_axioms": []}, {"lean_name": "P.c", "allowed_axioms": []}]
        found = {"P.a": ["Classical.choice", "propext"], "P.b": ["Quot.sound"]}
        self.assertEqual(lc.main_axioms(theorems, found), {
            "P.a": {"result": "passed", "axioms": ["Classical.choice", "propext"]},
            "P.b": {"result": "failed", "reason": "uses ['Quot.sound'] beyond []", "axioms": ["Quot.sound"]},
            "P.c": {"result": "failed", "reason": "not found in the built library"}})

    def test_the_mathlib_cache_is_fetched_with_lakes_cache_tool(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lean_bin = self.fake(base)
            for status, expected in (("0", {"result": "passed"}),
                                     ("1", {"result": "failed", "reason": "lake exe cache get exited 1"})):
                with mock.patch.dict(os.environ, {"FAKE_LOG": "", "FAKE_STATUS": status,
                                                  "ARGS_FILE": str(base / "args")}):
                    self.assertEqual(lc.mathlib_cache(base, lean_bin, base / "cache.log"), expected)
                self.assertEqual((base / "args").read_text(encoding="utf-8").split(), ["exe", "cache", "get"])

    def test_the_gate_takes_the_kernel_checker_of_the_pinned_toolchain(self):
        with mock.patch.dict(os.environ, {"AAS_LEAN4CHECKER": "/elsewhere/lean4checker"}):
            env = lc.toolchain_env(Path("/t/bin"))
        self.assertEqual((env["AAS_LEAN"], env["AAS_LAKE"], env["AAS_LEAN4CHECKER"]),
                         (str(Path("/t/bin/lean")), str(Path("/t/bin/lake")), str(Path("/t/bin/leanchecker"))))


LEAN_BIN = os.environ.get("PAPER_COMPANION_LEAN_BIN", "")


@unittest.skipUnless(LEAN_BIN and (Path(LEAN_BIN) / "lake").is_file(),
                     "needs PAPER_COMPANION_LEAN_BIN, the bin directory of a Lean 4.37 toolchain")
class AxiomWalkTests(unittest.TestCase):
    """site/companion_axioms.lean on a library of Lean's core, built for the test."""

    MUTUAL = ("noncomputable def g : Nat := Classical.choice ⟨0⟩\n\nmutual\ninductive A where\n  | mk : B → A\n"
              "inductive B where\n  | mk : A → B\n  | other : Fin (g + 1) → B\nend\n\n"
              "theorem aaa (_ : B) : True := trivial\ntheorem zzz (_ : A) : True := trivial\n"
              "theorem free : True := trivial\n")

    # A block where a cycle found by stack depth rather than by entry number leaves X short: W ends with U's depth,
    # and X, entered later at that depth, meets W and takes itself for the root of a cycle (found by a reviewer).
    FOUR = ("noncomputable def g : Nat := Classical.choice ⟨0⟩\n\nmutual\ninductive R where\n  | m1 : U → R\n"
            "  | m2 : X → R\ninductive U where\n  | m1 : W → U\n  | m2 : R → U\ninductive W where\n"
            "  | m : U → Fin (g + 1) → W\ninductive X where\n  | m : W → X\nend\n\n"
            "theorem aaa (_ : R) : True := trivial\ntheorem zzz (_ : X) : True := trivial\n"
            "theorem free : True := trivial\n")

    def library(self, base: Path, text: str) -> Path:
        lean_bin = Path(LEAN_BIN)
        write(base / "lean-toolchain", "leanprover/lean4:v4.37.0\n")
        write(base / "lakefile.toml", 'name = "Probe"\ndefaultTargets = ["Probe"]\n\n[[lean_lib]]\nname = "Probe"\n')
        write(base / "Probe.lean", text)
        subprocess.run([str(lean_bin / "lake"), "build", "-q"], cwd=base, check=True, capture_output=True,
                       env=lc.toolchain_env(lean_bin), timeout=600)
        return base

    def test_the_axioms_of_a_name_do_not_depend_on_the_names_walked_before_it(self):
        lean_bin = Path(LEAN_BIN)
        for text, first, second in ((self.MUTUAL, "aaa", "zzz"), (self.FOUR, "aaa", "zzz")):
            with tempfile.TemporaryDirectory() as tmp:
                repo = self.library(Path(tmp), text)
                # A walk with one cache read zzz short when it came after aaa, which reaches the block first; and
                # a name walked after both keeps none of their axioms.
                for names in ([first, second, "free", "gone"], [second, first, "free", "gone"]):
                    with self.subTest(names=names, block=text[60:90]):
                        found = lc.lean_axioms(repo, lean_bin, ["Probe"], names, repo / "axioms.txt")
                        self.assertEqual(found, {first: ["Classical.choice"], second: ["Classical.choice"],
                                                 "free": [], "gone": None})

    def test_a_dense_mutual_block_is_walked_once(self):
        # Eight types whose three constructors each take all the others: a walk that reads a cycle's members again
        # took about 300 s here, the walk with Tarjan's cycles about 2 s. The bound separates the two; it is a
        # test bound, not a limit of the lane.
        types = [f"T{i}" for i in range(1, 9)]
        blocks = []
        for name in types:
            others = " → ".join(t for t in types if t != name)
            extra = " → Fin (g + 1)" if name == "T8" else ""
            blocks.append(f"inductive {name} where\n" + "".join(f"  | {c} : {others}{extra} → {name}\n"
                                                                for c in ("a", "b", "c")))
        text = ("noncomputable def g : Nat := Classical.choice ⟨0⟩\n\nmutual\n" + "".join(blocks) + "end\n\n"
                + "".join(f"theorem t{name} (_ : {name}) : True := trivial\n" for name in types))
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.library(Path(tmp), text)
            started = time.monotonic()
            found = lc.lean_axioms(repo, Path(LEAN_BIN), ["Probe"], [f"t{name}" for name in types], repo / "a.txt")
            self.assertLess(time.monotonic() - started, 60)
            self.assertEqual(found, {f"t{name}": ["Classical.choice"] for name in types})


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
        self.gate = types.SimpleNamespace(AXIOM_AUDIT_MAX_DECLARATIONS=2, KERNEL_CHECK_MAX_MODULES=2,
                                          SANCTIONED_AXIOMS={"propext", "Classical.choice", "Quot.sound"})
        self.scope = lc.Scope(["M1", "M2", "M3"], {"M1": ["a", "b", "c"], "M2": [], "M3": ["d"]})
        # The axioms site/companion_axioms.lean finds for each name.
        self.own = {"a": ["propext"], "b": [], "c": ["Quot.sound"], "d": ["Classical.choice"]}

    def audit(self, own: dict | None = None) -> tuple[dict, set[str]]:
        return lc.axiom_audit(self.base, self.base, self.gate, self.gate_path, self.scope,
                              self.own if own is None else own, self.base)

    def calls(self) -> list[list[str]]:
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def test_the_audit_names_every_declaration_in_batches_with_their_modules(self):
        result, audited = self.audit()
        self.assertEqual(result, {"result": "passed", "declarations": 4, "batches": 2})
        self.assertEqual(audited, {"a", "b", "c", "d"})
        tail = ["--input", str(self.base), "--strict"]
        self.assertEqual(self.calls(), [
            ["axiom-audit", "--import", "M1", "--declaration", "a", "--declaration", "b", *tail],
            ["axiom-audit", "--import", "M1", "--import", "M3", "--declaration", "c", "--declaration", "d", *tail]])
        self.assertEqual(len(json.loads((self.base / "axiom-audit.json").read_text(encoding="utf-8"))), 2)

    def test_a_finding_fails_the_audit_and_a_timeout_is_no_verdict(self):
        with mock.patch.dict(os.environ, {"GATE_BAD": "c"}):
            result, audited = self.audit()
        self.assertEqual(result["result"], "failed")
        self.assertIn("unsanctioned_axiom sorryAx (c)", result["reason"])
        self.assertEqual(audited, {"a", "b", "d"})
        with mock.patch.dict(os.environ, {"GATE_MODE": "audit-timeout"}):
            result, audited = self.audit()
        self.assertEqual(result, {"result": "not run", "reason": "audit_timeout 600s", "declarations": 4,
                                  "batches": 2})
        with mock.patch.dict(os.environ, {"GATE_MODE": "audit-timeout", "GATE_BAD": "a"}):
            result, _ = self.audit()
        # A failure says what else gave no verdict.
        self.assertEqual(result["result"], "failed")
        self.assertIn("and no verdict: audit_timeout 600s", result["reason"])

    def test_a_name_passes_only_when_the_axiom_walk_agrees_with_the_gate(self):
        # The gate reads `#print axioms`, which a library's macros could imitate; the walk reads the
        # environment.
        result, audited = self.audit({**self.own, "b": ["sorryAx"], "d": None})
        self.assertEqual(result["result"], "failed")
        self.assertIn("collect_axioms_disagrees companion_axioms.lean finds ['sorryAx'] (b)", result["reason"])
        self.assertIn("collect_axioms_disagrees companion_axioms.lean finds None (d)", result["reason"])
        self.assertEqual((audited, result["batches"]), ({"a", "c"}, 2))
        self.assertEqual(len(json.loads((self.base / "axiom-audit.json").read_text(encoding="utf-8"))), 3)

    def test_the_kernel_replays_every_module_one_per_run(self):
        result, replayed = lc.kernel_check(self.base, self.base, self.gate_path, self.scope, self.base)
        self.assertEqual(result, {"result": "passed", "modules": 3})
        self.assertEqual(replayed, {"M1", "M2", "M3"})
        tail = ["--input", str(self.base), "--strict"]
        self.assertEqual(self.calls(), [["kernel-check", "--module", m, *tail] for m in ("M1", "M2", "M3")])
        self.assertEqual(len(json.loads((self.base / "kernel-check.json").read_text(encoding="utf-8"))), 3)
        with mock.patch.dict(os.environ, {"GATE_MODE": "kernel-failed"}):
            result, replayed = lc.kernel_check(self.base, self.base, self.gate_path, self.scope, self.base)
        self.assertEqual((result["result"], replayed), ("failed", {"M1", "M2"}))
        with mock.patch.dict(os.environ, {"GATE_MODE": "kernel-timeout"}):
            result, _ = lc.kernel_check(self.base, self.base, self.gate_path, self.scope, self.base)
        self.assertEqual((result["result"], result["reason"]), ("not run", "kernel_check_timeout 600s budget"))

    def test_nothing_built_is_no_verdict(self):
        empty = lc.Scope([], {})
        self.assertEqual(lc.axiom_audit(self.base, self.base, self.gate, self.gate_path, empty, {}, self.base),
                         ({"result": "not run", "reason": "no module of the library is built"}, set()))
        self.assertEqual(lc.kernel_check(self.base, self.base, self.gate_path, empty, self.base)[0],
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

    def test_the_scope_reads_each_modules_own_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            write(repo / "Paper.lean", "namespace P\ntheorem _root_.Nat.z : True := trivial\n"
                                       "theorem comp.{u} : True := trivial\ntheorem t' : True := trivial\n"
                                       "@[\n  simp] theorem hidden : True := trivial\nend P\n")
            write(repo / ".lake/build/lib/lean/Paper.olean", "")
            # A symlinked folder elsewhere in the repository is not walked.
            if POSIX:
                (repo / "elsewhere").symlink_to(repo / ".lake", target_is_directory=True)
            library, _ = lc.library_modules(repo, ["Paper"], GATE)
            scope = lc.audit_scope(repo, library, {"Paper": {"kind": "module"}}, GATE)
            self.assertEqual(scope.names, {"Paper": ["Nat.z", "P.comp", "P.t'"]})
            self.assertEqual(scope.unparsed_in, {"Paper": ["Paper: simp] theorem hidden : True := trivial"]})
            self.assertEqual(scope.unparsed, scope.unparsed_in["Paper"])
            results = lc.name_results(["Paper"], {"Paper": {"kind": "module"}}, scope,
                                      {"result": "passed"}, {"Nat.z", "P.comp", "P.t'"}, {"result": "passed"},
                                      {"Paper"})
            self.assertEqual(results["Paper"]["axiom-audit"],
                             {"result": "not checked individually",
                              "reason": "the module has declarations the audit cannot read or name"})

    def test_a_member_name_lean_prints_with_escapes_is_not_named_to_the_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            write(repo / "Paper.lean", "theorem Paper.t : True := trivial\n")
            write(repo / ".lake/build/lib/lean/Paper.olean", "")
            library, _ = lc.library_modules(repo, ["Paper"], GATE)
            module = {"kind": "module", "declarations": [
                {"name": "Paper.t", "kind": "theorem", "module": "Paper"},
                {"name": "Paper.«term_≺_»", "kind": "def", "module": "Paper"}]}
            facts = {"Paper": module, **lc.module_members({"Paper": module})}
            self.assertEqual(sorted(lc.module_members({"Paper": module})), ["Paper.t", "Paper.«term_≺_»"])
            scope = lc.audit_scope(repo, library, facts, GATE)
            self.assertEqual(scope.names, {"Paper": ["Paper.t"]})
            self.assertEqual(scope.unparsed_in, {"Paper": ["Paper: Paper.«term_≺_» is not a name the audit can use"]})
            self.assertIn("Paper: Paper.«term_≺_» is not a name the audit can use", lc.unchecked(scope))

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
            ({**self.theorem, "allowed_axioms": []}, {}, "not run",
             "the gate's challenge-freeze cannot permit no axiom: without --permitted-axiom it permits propext, "
             "Classical.choice and Quot.sound; no receipt"),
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
        self.assertEqual(lc.memory_kib("off"), 0)
        self.assertEqual([bool(lc.MEMORY_LIMIT.fullmatch(v)) for v in ("off", "8G", "512M", "2048", "1T", "0G")],
                         [True, True, True, False, False, False])
        self.assertEqual((lc.HOST_READY_ATTEMPTS, lc.HOST_READY_PAUSE), (10, 30))
        with mock.patch.object(lc, "HOST_READY_PAUSE", 0), mock.patch.object(lc, "HOST_READY_ATTEMPTS", 2):
            with mock.patch.object(lc.os, "getloadavg", return_value=(0.0, 0.0, 0.0)):
                self.assertTrue(lc.host_ready("1K"))
                self.assertFalse(lc.host_ready("1073741824G"))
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

    def fake_bin(self, base: Path, lake: str = "") -> Path:
        """lake and lean that leave the file `ran` in ``base``; lake then runs ``lake``."""
        for tool in ("lake", "lean"):
            write(base / "bin" / tool, f"#!/bin/sh\ntouch {base / 'ran'}\n" + (lake if tool == "lake" else ""))
            (base / "bin" / tool).chmod(0o755)
        return base / "bin"

    def library(self, repo: Path, lakefile: str = 'name = "P"\n\n[[lean_lib]]\nname = "Paper"\n') -> None:
        write(repo / "lakefile.toml", lakefile)
        write(repo / "lake-manifest.json", json.dumps({"packages": []}))
        write(repo / "Paper.lean", "theorem t : True := trivial\n")
        write(repo / "paper/main.tex", "\\begin{theorem}x\\end{theorem}\n")
        base = {"paper_label": "Theorem", "allowed_axioms": ["propext"], "review": {"status": "pending"},
                "challenge": None}
        self.correspondence(repo, [{**base, "lean_name": "t"}])

    def test_judge_and_lean_checks_refuse_theorems_they_cannot_read(self):
        base = {"paper_label": "Theorem", "review": {"status": "pending"}, "challenge": None}
        cases = [
            ({**base, "lean_name": "P.a", "allowed_axioms": [["propext"]]}, "theorems[0].allowed_axioms must be"),
            ({**base, "lean_name": "P.a", "allowed_axioms": ["sorryAx"]}, "theorems[0].allowed_axioms must be"),
            ({**base, "lean_name": 3, "allowed_axioms": []}, "theorems[0] has no Lean name"),
            ({**base, "lean_name": "P.a", "allowed_axioms": [], "challenge": {"path": 1}},
             "theorems[0].challenge must be null or name its path, sha256 and solution_module"),
        ]
        for theorem, needle in cases:
            with self.subTest(needle=needle), tempfile.TemporaryDirectory() as tmp:
                repo, out = Path(tmp) / "repo", Path(tmp) / "out"
                self.correspondence(repo, [theorem])
                for args in (["judge", "--out", str(out)],
                             ["lean-checks", "--lean-bin", str(self.fake_bin(Path(tmp))), "--out", str(out)]):
                    code, report = run(*args, "--repo", str(repo), env=plain_env())
                    self.assertEqual((code, report["status"]), (2, "usage_error"), args)
                    self.assertIn(needle, report["checks"][0]["detail"])
                self.assertFalse(out.exists())
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            self.correspondence(repo, [{**base, "lean_name": "P.a", "allowed_axioms": [],
                                        "review": {"status": ["listed"]}}])
            data, problems = pc.read_correspondence(repo)
            self.assertEqual(problems, ["theorems[0].review.status must be one of ['accepted', 'pending', 'rejected']"])
            code, report = run("judge", "--repo", str(repo), "--out", str(Path(tmp) / "out"), "--memory-limit",
                               "2048", env=plain_env())
            self.assertEqual((code, report["status"]), (2, "usage_error"))
            self.assertIn("--memory-limit must be off, or a whole number followed by K, M or G",
                          report["checks"][0]["detail"])

    @unittest.skipUnless(POSIX, "the fake tools are shell scripts")
    def test_facts_and_preview_load_no_library_whose_scan_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, facts = Path(tmp) / "repo", Path(tmp) / "facts.json"
            self.library(repo)
            write(repo / "Paper.lean", "#eval 1\n")
            lean_bin = str(self.fake_bin(Path(tmp)))
            for args in (["facts", "--out", str(facts)],
                         ["preview", "--out", str(Path(tmp) / "site"), "--node-modules", tmp]):
                code, report = run(*args, "--repo", str(repo), "--lean-bin", lean_bin, env=plain_env())
                self.assertEqual(code, 1, report)
                self.assertIn("the scan did not pass: Paper.lean: unsafe_construct #eval", report["checks"][0]["detail"])
            self.assertFalse((Path(tmp) / "ran").exists())
            self.assertFalse(facts.exists())

    @unittest.skipUnless(POSIX and shutil.which("git"), "the fake tools are shell scripts; needs git")
    def test_lean_checks_runs_no_lake_command_before_lakes_input_is_checked(self):
        cases = [
            ("a committed override", ".lake/package-overrides.json", True,
             "build outputs are committed, so Lake would compile nothing: .lake/package-overrides.json"),
            ("an override on disk", ".lake/package-overrides.json", False,
             ".lake/package-overrides.json: Lake takes these packages in place of the pinned ones"),
            ("no commit", None, False, "not the top of a git checkout with a commit"),
        ]
        for label, path, tracked, needle in cases:
            with self.subTest(label), tempfile.TemporaryDirectory() as tmp:
                repo, out = Path(tmp) / "repo", Path(tmp) / "out"
                self.library(repo)
                git = lambda *a: subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True)
                git("init", "-q")
                if path:
                    write(repo / path, "{}")
                if tracked:
                    git("add", "-f", path)
                if label != "no commit":
                    git("add", "-A")
                    git("-c", "user.name=test", "-c", "user.email=", "commit", "-q", "-m", "x")
                code, report = run("lean-checks", "--repo", str(repo), "--lean-bin", str(self.fake_bin(Path(tmp))),
                                   "--out", str(out), "--mathlib-cache", env=plain_env())
                self.assertEqual(code, 1, report)
                checks = {c["name"]: c for c in report["checks"]}
                self.assertEqual(checks["mathlib_cache"]["status"], "not_run")
                self.assertIn(needle, checks["scan"]["detail"])
                self.assertFalse((Path(tmp) / "ran").exists())

    @unittest.skipUnless(POSIX, "the fake tools are shell scripts")
    def test_a_manifest_lake_refuses_gives_a_report_not_a_traceback(self):
        for label, manifest in (("null packages", '{"packages": null}'),
                                ("a subDir that is no text", '{"packages": [{"name": "dep", "subDir": 5}]}'),
                                ("deep nesting", '{"packages": ' + "[" * 100000 + "]" * 100000 + "}")):
            with self.subTest(label), tempfile.TemporaryDirectory() as tmp:
                repo, out = Path(tmp) / "repo", Path(tmp) / "out"
                self.library(repo)
                write(repo / "lake-manifest.json", manifest)
                write(repo / ".lake/packages/dep/Dep.lean", "")
                for args in (["lean-checks", "--out", str(out)], ["facts", "--out", str(Path(tmp) / "facts.json")]):
                    code, report = run(*args, "--repo", str(repo), "--lean-bin", str(self.fake_bin(Path(tmp))),
                                       env=plain_env())
                    self.assertEqual((code, report["status"]), (1, "fail"), args)
                self.assertTrue((out / "verify-lean.json").is_file())
                self.assertFalse((Path(tmp) / "ran").exists())

    @unittest.skipUnless(POSIX, "the fake tools are shell scripts")
    def test_a_library_root_of_a_pinned_package_fails_lean_checks_and_facts(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, out = Path(tmp) / "repo", Path(tmp) / "out"
            self.library(repo, 'name = "P"\n\n[[lean_lib]]\nname = "Paper"\n')
            write(repo / "lake-manifest.json", json.dumps({"packages": [{
                "name": "dep", "type": "git", "url": "https://github.com/o/dep", "rev": "a" * 40, "subDir": None,
                "configFile": "lakefile.toml", "manifestFile": "lake-manifest.json", "inherited": True,
                "scope": "", "inputRev": "main"}]}))
            write(repo / ".lake/packages/dep/Paper/X.lean", "")
            for args in (["lean-checks", "--out", str(out)], ["facts", "--out", str(Path(tmp) / "facts.json")]):
                code, report = run(*args, "--repo", str(repo), "--lean-bin", str(self.fake_bin(Path(tmp))),
                                   env=plain_env())
                self.assertEqual(code, 1, report)
                self.assertIn("the library root Paper is a module root of a pinned package", json.dumps(report))
            self.assertFalse((Path(tmp) / "ran").exists())

    @unittest.skipUnless(POSIX and shutil.which("git"), "the fake tools are shell scripts; needs git")
    def test_a_cache_step_that_changes_the_checkout_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, out = Path(tmp) / "repo", Path(tmp) / "out"
            self.library(repo)
            for args in (("init", "-q"), ("add", "-A"),
                         ("-c", "user.name=test", "-c", "user.email=", "commit", "-q", "-m", "x")):
                subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
            # Lake run with a name such as `../..` checked another commit out over the repository.
            lake = 'if [ "$1" = exe ]; then printf "%s\\n" "-- changed" >> Paper.lean; fi\n'
            code, report = run("lean-checks", "--repo", str(repo), "--lean-bin", str(self.fake_bin(Path(tmp), lake)),
                               "--out", str(out), "--mathlib-cache", env=plain_env())
            self.assertEqual(code, 1, report)
            checks = {c["name"]: c for c in report["checks"]}
            self.assertEqual((checks["mathlib_cache"]["status"], checks["mathlib_cache"]["detail"]),
                             ("fail", "lake exe cache get changed the commit checked out or its Lean files"))
            self.assertEqual(checks["build"]["status"], "not_run")

    @unittest.skipUnless(POSIX and shutil.which("git"), "the fake tools are shell scripts; needs git")
    def test_a_tracked_file_that_cannot_be_read_still_gives_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, out = Path(tmp) / "repo", Path(tmp) / "out"
            self.library(repo)
            write(repo / "Paper/Gone.lean", "def gone := 1\n")
            for args in (("init", "-q"), ("add", "-A"),
                         ("-c", "user.name=test", "-c", "user.email=", "commit", "-q", "-m", "x")):
                subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
            committed = pc.content_fingerprint(repo)
            # Deleted from the work tree after the commit, as a dangling link or an empty submodule would read.
            (repo / "Paper/Gone.lean").unlink()
            self.assertNotEqual(pc.content_fingerprint(repo), committed)
            code, report = run("lean-checks", "--repo", str(repo), "--lean-bin", str(self.fake_bin(Path(tmp))),
                               "--out", str(out), "--mathlib-cache", env=plain_env())
            self.assertEqual(report["command"], "lean-checks")
            self.assertTrue((out / "scan.json").is_file())

    @unittest.skipUnless(POSIX, "the fake tools are shell scripts; the .lake is a link")
    def test_build_outputs_behind_a_linked_lake_fail_the_build_with_a_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, out = Path(tmp) / "repo", Path(tmp) / "out"
            self.library(repo)
            (Path(tmp) / "elsewhere").mkdir()
            (repo / ".lake").symlink_to(Path(tmp) / "elsewhere", target_is_directory=True)
            build = ('if [ "$1" = build ]; then mkdir -p .lake/build/lib/lean && '
                     'touch .lake/build/lib/lean/Paper.olean; fi\n')
            code, report = run("lean-checks", "--repo", str(repo), "--lean-bin", str(self.fake_bin(Path(tmp), build)),
                               "--out", str(out), env=plain_env())
            self.assertEqual(code, 1, report)
            checks = {c["name"]: c for c in report["checks"]}
            self.assertEqual(checks["build"]["status"], "fail")
            self.assertIn("the build outputs could not be read", checks["build"]["detail"])
            self.assertTrue((out / "verify-lean.json").is_file())

    def test_the_members_of_a_marked_module_get_results_of_their_own(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, out, lean_bin = Path(tmp) / "repo", Path(tmp) / "out", Path(tmp) / "bin"
            self.library(repo)
            write(repo / "paper/main.tex", "% lax begin Paper\n\\begin{theorem}x\\end{theorem}\n% lax end\n")
            write(repo / ".lake/build/lib/lean/Paper.olean", "")
            for tool in ("lake", "lean"):
                write(lean_bin / tool, "")
            member = {"name": "Paper.member", "kind": "theorem", "module": "Paper"}
            facts = {"Paper": {"name": "Paper", "kind": "module", "declarations": [
                {"name": "t", "kind": "theorem", "module": "Paper"}, member]},
                "t": {"name": "t", "kind": "theorem", "module": "Paper"}}
            walked: list[list[str]] = []

            def axioms(repo_, lean_bin_, roots, names, out_):
                walked.append(list(names))
                return {name: [] for name in names}

            passed = {"result": "passed"}
            with mock.patch.object(lc, "build", return_value=(dict(passed), dict(passed))), \
                    mock.patch.object(pc, "save_facts", return_value=(pc.Check("lean_facts", "pass", ""), facts)), \
                    mock.patch.object(lc, "lean_axioms", side_effect=axioms), \
                    mock.patch.object(lc, "axiom_audit", return_value=({**passed, "declarations": 2, "batches": 1},
                                                                       {"t", "Paper.member"})), \
                    mock.patch.object(lc, "kernel_check", return_value=({**passed, "modules": 1}, {"Paper"})), \
                    mock.patch.dict(os.environ, plain_env(), clear=True), \
                    contextlib.redirect_stdout(io.StringIO()):
                code = pc.cmd_lean_checks(argparse.Namespace(repo=str(repo), out=str(out), lean_bin=str(lean_bin),
                                                             mathlib_cache=False))
            self.assertEqual(code, 0)
            self.assertIn("Paper.member", walked[0])
            record = json.loads((out / "verify-lean.json").read_text(encoding="utf-8"))
            self.assertEqual(record["names"]["Paper.member"], {"axiom-audit": passed, "kernel-check": passed})

    @unittest.skipUnless(POSIX, "the fake tools are shell scripts")
    def test_a_lakefile_outside_the_grammar_gives_a_report_not_a_traceback(self):
        for label, lakefile in (("a tab", 'name = "P"\ndescription = "A\tpaper"\n\n[[lean_lib]]\nname = "Paper"\n'),
                                ("not a list", 'name = "P"\ndefaultTargets = true\n\n[[lean_lib]]\nname = "Paper"\n'),
                                ("leading zero", 'name = "P"\n\n[leanOptions]\nmaxHeartbeats = 0400000\n\n'
                                                 '[[lean_lib]]\nname = "Paper"\n')):
            with self.subTest(label), tempfile.TemporaryDirectory() as tmp:
                repo, out = Path(tmp) / "repo", Path(tmp) / "out"
                self.library(repo, lakefile)
                code, report = run("lean-checks", "--repo", str(repo), "--lean-bin", str(self.fake_bin(Path(tmp))),
                                   "--out", str(out), env=plain_env())
                self.assertEqual((code, report["status"]), (1, "fail"))
                self.assertTrue((out / "verify-lean.json").is_file())

    @unittest.skipUnless(POSIX, "the fake tools are shell scripts")
    def test_lean_checks_runs_no_lake_command_before_the_lakefile_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, out = Path(tmp) / "repo", Path(tmp) / "out"
            self.library(repo, 'name = "P"\n\n[[lean_lib]]\nname = "Paper"\n\n[[lean_exe]]\nname = "cache"\n'
                               'root = "Main"\n')
            code, report = run("lean-checks", "--repo", str(repo), "--lean-bin", str(self.fake_bin(Path(tmp))),
                               "--out", str(out), "--mathlib-cache", env=plain_env())
            self.assertEqual(code, 1, report)
            checks = {c["name"]: c for c in report["checks"]}
            self.assertEqual((checks["mathlib_cache"]["status"], checks["mathlib_cache"]["detail"]),
                             ("not_run", "the lakefile check did not pass, so Lake was not run"))
            self.assertIn("lakefile.toml:6: '[[lean_exe]]' is outside what the scan covers", checks["scan"]["detail"])
            self.assertFalse((Path(tmp) / "ran").exists())

    @unittest.skipUnless(POSIX, "the fake tools are shell scripts")
    def test_a_module_lake_built_beyond_the_scan_fails_the_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, out = Path(tmp) / "repo", Path(tmp) / "out"
            self.library(repo)
            build = ('if [ "$1" = build ]; then mkdir -p .lake/build/lib/lean && '
                     'touch .lake/build/lib/lean/Paper.olean .lake/build/lib/lean/Extra.olean; fi\n')
            code, report = run("lean-checks", "--repo", str(repo), "--lean-bin", str(self.fake_bin(Path(tmp), build)),
                               "--out", str(out), env=plain_env())
            self.assertEqual(code, 1, report)
            checks = {c["name"]: c for c in report["checks"]}
            self.assertEqual((checks["scan"]["status"], checks["build"]["status"]), ("pass", "fail"))
            self.assertEqual(checks["build"]["detail"],
                             "Lake built modules the scan did not read, or .lake/build holds old ones: Extra")
            self.assertEqual((checks["sorry"]["status"], checks["lean_facts"]["status"]), ("not_run", "not_run"))

    @unittest.skipUnless(POSIX, "the fake tools are shell scripts")
    def test_check_previews_only_the_facts_of_a_scanned_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, out = Path(tmp) / "repo", Path(tmp) / "out"
            self.library(repo)
            write(repo / "Paper.lean", "#eval 1\n")
            write(repo / "audit/Main/AASChallenge.lean", "theorem t : True := sorry\n")
            base = {"paper_label": "Theorem", "allowed_axioms": ["propext"], "review": {"status": "pending"}}
            self.correspondence(repo, [{**base, "lean_name": "t", "challenge": {
                "path": "audit/Main", "sha256": "0" * 64, "solution_module": "Paper"}}])
            code, report = run("check", "--repo", str(repo), "--lean-bin", str(self.fake_bin(Path(tmp))),
                               "--out", str(out), "--store", tmp, "--comparator-timeout", "60",
                               "--comparator-memory", "1G", "--comparator-min-free-disk", "1G",
                               "--node-modules", tmp, "--browser", "chromium", env=plain_env())
            checks = {c["name"]: c for c in report["checks"]}
            self.assertEqual(checks["lean-checks: scan"]["status"], "fail")
            self.assertEqual((checks["preview"]["status"], checks["preview"]["detail"]),
                             ("not_run", "lean-checks saved no Lean facts: its scan or build did not pass"))
            self.assertEqual((checks["interactions"]["status"], checks["interactions"]["detail"]),
                             ("not_run", "preview wrote no site"))
            for step in ("assemble-input", "judge"):
                self.assertEqual(checks[step]["status"], "not_run")
                self.assertIn("companion/correspondence.json has problems: theorems[0].challenge.sha256 does not "
                              "match audit/Main", checks[step]["detail"])
            self.assertFalse((Path(tmp) / "ran").exists())
            code, report = run("check", "--repo", str(repo), "--lean-bin", str(self.fake_bin(Path(tmp))),
                               "--out", str(Path(tmp) / "again"), "--comparator-memory", "8", env=plain_env())
            self.assertEqual((code, report["status"]), (2, "usage_error"))


if __name__ == "__main__":
    unittest.main()
