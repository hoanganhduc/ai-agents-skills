"""paper-companion runtime: template, init, check, ready and preview, offline."""
from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
sys.dont_write_bytecode = True
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "canonical/runtime/skills/paper-companion"
SCRIPT = RUNTIME / "paper_companion.py"
spec = importlib.util.spec_from_file_location("paper_companion", SCRIPT)
assert spec and spec.loader
pc = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = pc
spec.loader.exec_module(pc)

VALUES = {
    "--paper-title": 'A "quoted" title: with a colon',
    "--authors": "A. Author and B. Author",
    "--arxiv-id": "2610.31263",
    "--repo-name": "Example-Companion",
    "--lean-package": "ExamplePaper",
    "--lean-toolchain": "leanprover/lean4:v4.37.0",
    "--lean-sha256": "7b808df6098591a7f3ce1d473e7a6d55043683fc9fb35242db744ce871f25a43",
    "--mathlib-rev": "b19a33db3379b26e9dd8e640ee93c4f0548fca0a",
    "--paper-license": "CC-BY-SA-4.0",
}
TEX = r"""\documentclass{article}
\begin{document}
% lax begin ExamplePaper.mainTheorem
\begin{theorem}Every example works.\end{theorem}
% lax end
\end{document}
"""


def run(*args: str) -> tuple[int, dict]:
    proc = subprocess.run([sys.executable, "-I", "-B", str(SCRIPT), *args],
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    return proc.returncode, json.loads(proc.stdout)


def values_args() -> list[str]:
    return [x for pair in VALUES.items() for x in pair]


def checks_by_name(payload: dict) -> dict:
    return {c["name"]: c for c in payload["checks"]}


class TemplateTests(unittest.TestCase):
    def test_every_placeholder_is_a_known_value(self):
        for src in pc.template_files():
            for name in pc.placeholders_of(src):
                self.assertIn(name, pc.VALUE_RULES, f"{src}: unknown placeholder {name}")

    def test_lakefile_keeps_lake_quiet_and_challenges_out_of_the_build(self):
        text = (pc.TEMPLATE_DIR / "lakefile.toml").read_text(encoding="utf-8")
        self.assertRegex(text, r"(?m)^allowNonModules = true$")
        self.assertIn('defaultTargets = ["{{LEAN_PACKAGE}}"]', text)
        # A Challenge directory keeps its modules' own names, so no Lake library may build it.
        self.assertEqual(re.findall(r'(?m)^name = "([^"]+)"', text), ["{{LEAN_PACKAGE}}", "mathlib", "{{LEAN_PACKAGE}}"])
        self.assertNotIn("Audit", text)

    def test_workflows_pin_actions_and_never_judge_pull_requests(self):
        workflows = pc.TEMPLATE_DIR / ".github/workflows"
        for path in workflows.glob("*.yml"):
            text = path.read_text(encoding="utf-8")
            self.assertIn("permissions:\n  contents: read", text, path.name)
            for use in re.findall(r"uses: (\S+)", text):
                self.assertRegex(use, r"@[0-9a-f]{40}$", f"{path.name}: {use} is not pinned to a commit")
        comparator = (workflows / "comparator.yml").read_text(encoding="utf-8")
        self.assertNotIn("pull_request", comparator)
        self.assertIn("--paranoid", comparator)
        self.assertIn("persist-credentials: false", comparator)
        self.assertIn("lake build -q", (workflows / "verify-lean.yml").read_text(encoding="utf-8"))

    def test_readme_keeps_the_credit_block(self):
        text = (pc.TEMPLATE_DIR / "README.md").read_text(encoding="utf-8")
        for needle in ("https://laxarchive.org", "https://github.com/amelieloher/math-paper-skills",
                       "https://github.com/scottnarmstrong/HighContrastHomogenization",
                       "https://github.com/scottnarmstrong/LeanAutoformalizationSkills"):
            self.assertIn(needle, text)


class InitTests(unittest.TestCase):
    def test_plan_writes_nothing_and_lists_missing_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            code, out = run("init", "--repo", str(repo))
            self.assertEqual(code, 0)
            self.assertEqual(out["status"], "planned")
            self.assertFalse(repo.exists())
            self.assertTrue(all(a["action"] == "would_add" for a in out["actions"]))
            self.assertIn("LEAN_PACKAGE", out["missing_values"])
            self.assertNotIn("REPO_NAME", out["missing_values"])

    def test_apply_refuses_without_every_value_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            code, out = run("init", "--repo", str(repo), "--apply", "--lean-package", "ExamplePaper")
            self.assertEqual(code, 1)
            self.assertEqual(out["status"], "refused")
            self.assertFalse(repo.exists())

    def test_apply_fills_every_file_and_keeps_json_and_quotes_valid(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            code, out = run("init", "--repo", str(repo), "--apply", *values_args())
            self.assertEqual(code, 0, out)
            self.assertEqual(out["status"], "applied")
            written = sorted(p.relative_to(repo).as_posix() for p in repo.rglob("*") if p.is_file())
            self.assertEqual(written, sorted(a["path"] for a in out["actions"]))
            self.assertIn("ExamplePaper/Meta/AxiomsAudit.lean", written)
            for path in repo.rglob("*"):
                if path.is_file():
                    text = path.read_text(encoding="utf-8")
                    self.assertIsNone(pc.PLACEHOLDER.search(text), path)
            data = json.loads((repo / "companion/correspondence.json").read_text(encoding="utf-8"))
            self.assertEqual(data["paper"]["title"], VALUES["--paper-title"])
            self.assertIn(r'\"quoted\"', (repo / "CITATION.cff").read_text(encoding="utf-8"))
            self.assertEqual((repo / "lean-toolchain").read_text(encoding="utf-8"), "leanprover/lean4:v4.37.0\n")

    def test_existing_files_are_kept_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "README.md").write_text("mine\n", encoding="utf-8")
            code, out = run("init", "--repo", str(repo), "--apply", *values_args())
            self.assertEqual(code, 0, out)
            self.assertEqual((repo / "README.md").read_text(encoding="utf-8"), "mine\n")
            actions = {a["path"]: a["action"] for a in out["actions"]}
            self.assertEqual(actions["README.md"], "keep")
            self.assertEqual(actions["LICENSE"], "add")

    def test_a_symlinked_parent_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as outside:
            repo = Path(tmp)
            os.symlink(outside, repo / "companion")
            code, out = run("init", "--repo", str(repo), "--apply", *values_args())
            self.assertEqual(code, 1)
            self.assertEqual({a["path"]: a["action"] for a in out["actions"]}["companion/correspondence.json"], "refuse")
            self.assertEqual(os.listdir(outside), [])
            self.assertFalse((repo / "LICENSE").exists())

    def test_invalid_values_are_usage_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            for flag, bad in (("--lean-package", "my-package"), ("--lean-toolchain", "leanprover/lean4:v4.38.0-rc1"),
                              ("--mathlib-rev", "b19a33d"), ("--paper-title", "two\nlines")):
                code, out = run("init", "--repo", tmp, flag, bad)
                self.assertEqual(code, 2, flag)
                self.assertEqual(out["status"], "usage_error")


class CheckTests(unittest.TestCase):
    def make_repo(self, tmp: str, tex: str = TEX) -> Path:
        repo = Path(tmp) / "repo"
        code, out = run("init", "--repo", str(repo), "--apply", *values_args())
        self.assertEqual(code, 0, out)
        (repo / "paper/main.tex").write_text(tex, encoding="utf-8")
        (repo / "lake-manifest.json").write_text("{}\n", encoding="utf-8")
        return repo

    def add_theorem(self, repo: Path, challenge: str | None) -> None:
        data = json.loads((repo / "companion/correspondence.json").read_text(encoding="utf-8"))
        entry = {"paper_label": "Theorem 1", "lean_name": "ExamplePaper.mainTheorem", "challenge": None,
                 "allowed_axioms": ["propext", "Classical.choice", "Quot.sound"], "review": {"status": "pending"}}
        if challenge is not None:
            directory = repo / "audit/Main"
            (directory / "ExamplePaper").mkdir(parents=True)
            (directory / "AASChallenge.lean").write_text(challenge, encoding="utf-8")
            (directory / "ExamplePaper" / "Defs.lean").write_text("def two : Nat := 2\n", encoding="utf-8")
            entry["challenge"] = {"path": "audit/Main", "sha256": pc.challenge_digest(directory),
                                  "solution_module": "ExamplePaper.Theorem"}
        data["theorems"].append(entry)
        (repo / "companion/correspondence.json").write_text(json.dumps(data), encoding="utf-8")

    def test_template_repo_passes_what_this_version_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run("check", "--repo", str(self.make_repo(tmp)))
            self.assertEqual(code, 0, out)
            self.assertEqual(out["status"], "incomplete")
            checks = checks_by_name(out)
            for name in ("required_files", "allow_non_modules", "pinned_toolchain", "tex_filter", "correspondence"):
                self.assertEqual(checks[name]["status"], "pass", checks[name])
            for name in ("lean_build", "sorry_and_warnings", "axiom_audit", "comparator", "pdf_and_site"):
                self.assertEqual(checks[name]["status"], "not_run")
            self.assertNotIn("pass", {checks[n]["status"] for n in ("lean_build", "comparator")})

    def test_tex_refusals_come_from_the_lax_filter(self):
        for tex, reason in ((TEX.replace("% lax end\n", ""), "tex-unbalanced-lax-marker"),
                            (TEX.replace("Every", r"\iffalse Every"), "tex-command-needs-review")):
            with tempfile.TemporaryDirectory() as tmp:
                code, out = run("check", "--repo", str(self.make_repo(tmp, tex)))
                self.assertEqual(code, 1)
                self.assertIn(reason, checks_by_name(out)["tex_filter"]["detail"])

    def test_missing_lax_filter_is_not_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.make_repo(tmp)
            saved = pc.LAX_TEX_FILTER
            pc.LAX_TEX_FILTER = Path(tmp) / "absent.py"
            try:
                check = pc.check_tex(repo / "paper")
            finally:
                pc.LAX_TEX_FILTER = saved
            self.assertEqual(check.status, "not_run")

    def test_correspondence_problems_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.make_repo(tmp)
            self.add_theorem(repo, "theorem x : True := sorry\n")
            self.assertEqual(checks_by_name(run("check", "--repo", str(repo))[1])["correspondence"]["status"], "pass")
            (repo / "audit/Main/ExamplePaper/Defs.lean").write_text("def two : Nat := 3\n", encoding="utf-8")
            code, out = run("check", "--repo", str(repo))
            self.assertEqual(code, 1)
            self.assertIn("sha256 does not match", checks_by_name(out)["correspondence"]["detail"])
            data = json.loads((repo / "companion/correspondence.json").read_text(encoding="utf-8"))
            data["theorems"][0]["challenge"]["path"] = "../outside"
            data["theorems"][0]["allowed_axioms"] = ["sorryAx"]
            (repo / "companion/correspondence.json").write_text(json.dumps(data), encoding="utf-8")
            detail = checks_by_name(run("check", "--repo", str(repo))[1])["correspondence"]["detail"]
            self.assertIn("challenge.path is not a directory audit/<name>", detail)
            self.assertIn("allowed_axioms", detail)

    def test_ready_is_never_ready_in_this_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.make_repo(tmp)
            code, out = run("ready", "--repo", str(repo))
            self.assertEqual((code, out["status"]), (1, "not_ready"))
            self.assertEqual(checks_by_name(out)["challenges"]["detail"], "no main theorem is listed")
            self.add_theorem(repo, None)
            items = checks_by_name(run("ready", "--repo", str(repo))[1])
            self.assertEqual(items["challenges"]["status"], "fail")
            self.assertIn("no frozen statement", items["challenges"]["detail"])
            self.assertEqual(items["comparator_results"]["status"], "not_run")

    def test_preview_says_it_is_not_implemented(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run("preview", "--repo", tmp)
            self.assertEqual((code, out["status"]), (3, "not_implemented"))

    def test_missing_repository_is_a_usage_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            for command in ("check", "ready"):
                code, out = run(command, "--repo", str(Path(tmp) / "absent"))
                self.assertEqual((code, out["status"]), (2, "usage_error"))


class SchemaTests(unittest.TestCase):
    SCHEMAS = sorted((RUNTIME / "schemas").glob("*.schema.json"))

    def test_schemas_are_draft_2020_12(self):
        self.assertEqual([p.name for p in self.SCHEMAS], ["correspondence.v1.schema.json",
                                                           "verification.v1.schema.json",
                                                           "visual-records.v1.schema.json"])
        for path in self.SCHEMAS:
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["$schema"], "https://json-schema.org/draft/2020-12/schema")

    def test_correspondence_schema_matches_the_runtime(self):
        try:
            from jsonschema import Draft202012Validator
        except ImportError:
            self.skipTest("optional schema test dependency unavailable")
        for path in self.SCHEMAS:
            Draft202012Validator.check_schema(json.loads(path.read_text(encoding="utf-8")))
        validator = Draft202012Validator(json.loads((RUNTIME / "schemas/correspondence.v1.schema.json").read_text(encoding="utf-8")))
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            run("init", "--repo", str(repo), "--apply", *values_args())
            data = json.loads((repo / "companion/correspondence.json").read_text(encoding="utf-8"))
        validator.validate(data)
        theorem = {"paper_label": "Theorem 1", "lean_name": "ExamplePaper.mainTheorem",
                   "challenge": {"path": "audit/Main", "sha256": "0" * 64,
                                 "solution_module": "ExamplePaper.Theorem"},
                   "allowed_axioms": ["propext"], "review": {"status": "accepted", "reviewer": "A. Author"}}
        validator.validate({**data, "theorems": [theorem, {**theorem, "challenge": None}]})
        for bad in ({**theorem, "allowed_axioms": ["sorryAx"]}, {**theorem, "review": {"status": "verified"}},
                    {**theorem, "challenge": {**theorem["challenge"], "path": "../Challenge"}},
                    {**theorem, "challenge": {**theorem["challenge"], "path": "Audit/Main/Challenge.lean"}}):
            self.assertTrue(list(validator.iter_errors({**data, "theorems": [bad]})))


class InProcessTests(unittest.TestCase):
    def test_main_returns_the_exit_code(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(StringIO()) as out:
            self.assertEqual(pc.main(["preview", "--repo", tmp]), 3)
        self.assertEqual(json.loads(out.getvalue())["command"], "preview")


if __name__ == "__main__":
    unittest.main()
