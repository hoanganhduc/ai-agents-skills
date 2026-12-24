"""paper-companion runtime: template, init, check, ready and preview, offline."""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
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
\usepackage{amsthm}
\newtheorem{theorem}{Theorem}
\begin{document}
% lax begin ExamplePaper.mainTheorem
\begin{theorem}\label{thm:main}Every example works.\end{theorem}
% lax end
\end{document}
"""


def run(*args: str, env: dict[str, str] | None = None) -> tuple[int, dict]:
    proc = subprocess.run([sys.executable, "-I", "-B", str(SCRIPT), *args],
                          capture_output=True, text=True, encoding="utf-8", timeout=60, env=env)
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
        self.assertIn("persist-credentials: false", comparator)
        # The checks themselves run in the lane at the pinned commit, not in the repository's workflow files.
        self.assertIn('"$COMPANION" judge --repo paper', comparator)
        self.assertIn('"$COMPANION" lean-checks --repo .', (workflows / "verify-lean.yml").read_text(encoding="utf-8"))

    def test_site_workflow_publishes_only_on_request_without_a_checkout(self):
        workflows = pc.TEMPLATE_DIR / ".github/workflows"
        site = (workflows / "site.yml").read_text(encoding="utf-8")
        self.assertNotIn("push:", site)
        build, deploy = site.split("\n  deploy:\n")
        self.assertIn("actions: read", build)
        self.assertIn("--facts", build)
        self.assertIn("--verification verification.json", build)
        self.assertIn("if: ${{ inputs.publish }}", deploy)
        self.assertIn("pages: write", deploy)
        self.assertNotIn("checkout", deploy)
        verify = (workflows / "verify-lean.yml").read_text(encoding="utf-8")
        for needle in ("name: verify-lean-results", "lean-checks --repo . --lean-bin", "--out results",
                       "--mathlib-cache"):
            self.assertIn(needle, verify)
        # No step runs Lake itself: lean-checks fetches Mathlib's files only after checking what Lake reads.
        self.assertNotRegex(verify, r"(?m)^(?![ \t]*#).*\blake\b")
        self.assertIn("--out results", (workflows / "comparator.yml").read_text(encoding="utf-8"))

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
        # A second init writes only what is missing: the records of the visual view.
        code, out = run("init", "--repo", str(repo), "--apply", *values_args())
        self.assertEqual(code, 0, out)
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
            for name in ("required_files", "allow_non_modules", "pinned_toolchain", "tex_filter", "correspondence",
                         "visual_records"):
                self.assertEqual(checks[name]["status"], "pass", checks[name])
            # Without a Lean toolchain, the steps of the workflows do not run, and each says what it needs.
            for name in ("lean-checks", "judge", "verification", "preview", "interactions"):
                self.assertEqual(checks[name]["status"], "not_run")
                self.assertTrue(checks[name]["detail"].startswith("needs --lean-bin"), checks[name])

    def test_check_runs_the_workflow_steps_on_this_machine(self):
        # check runs on the author's machine: inside GitHub Actions, verification would describe the runner's commit.
        local = {k: v for k, v in os.environ.items() if not k.startswith("GITHUB_")}
        with tempfile.TemporaryDirectory() as tmp:
            repo, out, lean_bin = self.make_repo(tmp), Path(tmp) / "out", Path(tmp) / "bin"
            lean_bin.mkdir()
            for tool in ("lake", "lean"):
                (lean_bin / tool).write_text("", encoding="utf-8")
            code, report = run("check", "--repo", str(repo), "--lean-bin", str(lean_bin), env=local)
            self.assertEqual((code, report["status"]), (2, "usage_error"))
            code, report = run("check", "--repo", str(repo), "--lean-bin", str(lean_bin), "--out", str(out), env=local)
            self.assertEqual((code, report["status"]), (1, "fail"), report)
            checks = checks_by_name(report)
            # The template library has no root file yet, so the scan fails and nothing is compiled.
            self.assertEqual(checks["lean-checks: scan"]["status"], "fail")
            self.assertIn("the library root ExamplePaper has no file", checks["lean-checks: scan"]["detail"])
            self.assertEqual(checks["lean-checks: build"]["status"], "not_run")
            self.assertTrue(checks["judge"]["detail"].startswith("needs --lean-bin, --out, --store"))
            # A repository without a commit has nothing for verification.json to describe.
            self.assertEqual(checks["verification"]["status"], "not_run")
            self.assertIn("no commit", checks["verification"]["detail"])
            self.assertEqual(checks["preview"]["status"], "not_run")
            self.assertTrue(checks["interactions"]["detail"].endswith("to try the built site in a browser"))
            self.assertTrue((out / "verify-lean/verify-lean.json").is_file())
            code, report = run("check", "--repo", str(repo), "--lean-bin", str(lean_bin), "--out", str(out), env=local)
            self.assertEqual((code, report["status"]), (2, "usage_error"))

    def test_init_writes_the_visual_records_and_check_sees_a_changed_statement(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.make_repo(tmp)
            items = json.loads((repo / "companion/visual/items.json").read_text(encoding="utf-8"))
            self.assertEqual(items["schema_version"], "paper-companion.visual.v1")
            self.assertEqual([(r["id"], r["lean_names"]) for r in items["records"]],
                             [("thm:main", ["ExamplePaper.mainTheorem"])])
            (repo / "paper/main.tex").write_text(TEX.replace("Every example works.", "Every example fails."),
                                                 encoding="utf-8")
            code, out = run("check", "--repo", str(repo))
            self.assertEqual(code, 1)
            detail = checks_by_name(out)["visual_records"]["detail"]
            self.assertIn("items: thm:main changed (tex_sha256)", detail)
            self.assertIn("run init --apply", detail)
            code, out = run("init", "--repo", str(repo), "--apply", *values_args())
            self.assertEqual({a["path"]: a["action"] for a in out["actions"]}["companion/visual/items.json"], "keep")

    def test_tex_refusals_come_from_the_lax_filter(self):
        for tex, reason in ((TEX.replace("% lax end\n", ""), "tex-unbalanced-lax-marker"),
                            (TEX.replace("Every", r"\iffalse Every"), "tex-command-needs-review")):
            with tempfile.TemporaryDirectory() as tmp:
                code, out = run("check", "--repo", str(self.make_repo(tmp, tex)))
                self.assertEqual(code, 1)
                self.assertIn(reason, checks_by_name(out)["tex_filter"]["detail"])

    def test_every_refusal_is_listed_with_its_line(self):
        tex_filter = pc.load_tex_filter()
        text = ("\\documentclass{article}\n\\newif\\ifdraft\n\\begin{document}\n% Copyright 2026 Someone\n"
                "Text with \\todo{fix}.\n% lax begin A\nx\n% lax end\n% lax end\n\\verb\n"
                "\\begin{verbatim}\n\\if\n\\end{verbatim}\n\\end{document}\n")
        self.assertEqual(pc.tex_refusals(tex_filter, text), ([
            (2, "tex-command-needs-review"), (4, "tex-license-comment-needs-review"),
            (5, "tex-command-needs-review"), (9, "tex-unbalanced-lax-marker"), (10, "tex-invalid-verbatim")], True))
        self.assertEqual(pc.tex_refusals(tex_filter, "% lax begin A\nx\n"), ([(None, "tex-unbalanced-lax-marker")], True))
        self.assertEqual(pc.tex_refusals(tex_filter, "a\nb ^^M c\n\\if x\n"),
                         ([(2, "tex-unsupported-token-encoding"), (3, "tex-command-needs-review")], True))
        self.assertEqual(pc.tex_refusals(tex_filter, TEX), ([], True))
        self.assertEqual(pc.tex_refusal_lines(tex_filter, "a.tex", "\\fi\n% lax begin A\n"),
                         ["a.tex:1: tex-command-needs-review", "a.tex: end of file: tex-unbalanced-lax-marker"])
        tex = TEX.replace("Every", "\\iffalse Every").replace("\\end{document}", "% licensed under MIT\n\\end{document}")
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run("check", "--repo", str(self.make_repo(tmp, tex)))
        self.assertEqual(code, 1)
        self.assertEqual(checks_by_name(out)["tex_filter"]["detail"],
                         "main.tex:6: tex-command-needs-review; main.tex:8: tex-license-comment-needs-review")

    def test_authors_come_from_the_top_level_list_of_citation_cff(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "CITATION.cff").write_text(
                'cff-version: 1.2.0\nauthors:\n  - family-names: "Author"\n    given-names: "A."\n'
                '# a comment\n  - family-names: Second\ntitle: "T"\npreferred-citation:\n  type: article\n'
                '  authors:\n    - family-names: "Author"\n      given-names: "A."\n', encoding="utf-8")
            self.assertEqual(pc.citation_authors(repo), "A. Author, Second")
            (repo / "CITATION.cff").write_text('authors: [{given-names: "B.", family-names: "Flow"}]\n',
                                               encoding="utf-8")
            self.assertEqual(pc.citation_authors(repo), "B. Flow")
            (repo / "CITATION.cff").write_text('title: "No authors"\n', encoding="utf-8")
            self.assertEqual(pc.citation_authors(repo), "")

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

    def test_preview_refuses_bad_arguments_before_building(self):
        with tempfile.TemporaryDirectory() as tmp:
            common = ["--lean-bin", tmp, "--node-modules", tmp]
            code, out = run("preview", "--repo", str(Path(tmp) / "absent"), "--out", str(Path(tmp) / "o"), *common)
            self.assertEqual((code, out["status"]), (2, "usage_error"))
            code, out = run("preview", "--repo", tmp, "--out", tmp, *common)
            self.assertEqual((code, out["status"]), (2, "usage_error"))
            self.assertIn("exists", out["checks"][0]["detail"])
            code, out = run("preview", "--repo", tmp, "--out", str(Path(tmp) / "o"), *common)
            self.assertEqual((code, out["status"]), (2, "usage_error"))
            self.assertIn("no lake and lean", out["checks"][0]["detail"])
            self.assertFalse((Path(tmp) / "o").exists())

    def test_missing_repository_is_a_usage_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            for command in ("check", "ready"):
                code, out = run(command, "--repo", str(Path(tmp) / "absent"))
                self.assertEqual((code, out["status"]), (2, "usage_error"))


def git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=", *args],
                          cwd=cwd, capture_output=True, text=True, encoding="utf-8", check=True,
                          timeout=60).stdout.strip()


@unittest.skipUnless(shutil.which("git"), "the fingerprint lists tracked files with git")
class ResultsTests(unittest.TestCase):
    """The fingerprint of the Lean content, and the workflows' results gathered into verification.json."""

    def test_the_fingerprint_covers_lean_files_and_pins_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "Lib").mkdir()
            (repo / ".lake/build").mkdir(parents=True)
            for rel, text in (("Lib/A.lean", "def a := 1\n"), ("lakefile.toml", "name = \"x\"\n"), ("README.md", "x\n")):
                (repo / rel).write_text(text, encoding="utf-8")
            first = pc.content_fingerprint(repo)
            (repo / "README.md").write_text("changed\n", encoding="utf-8")
            (repo / ".lake/build/B.lean").write_text("built\n", encoding="utf-8")
            self.assertEqual(pc.content_fingerprint(repo), first)
            (repo / "Lib/A.lean").write_text("def a := 2\n", encoding="utf-8")
            second = pc.content_fingerprint(repo)
            self.assertNotEqual(second, first)
            git("init", "-q", cwd=repo)
            git("add", "Lib/A.lean", "lakefile.toml", cwd=repo)
            git("commit", "-q", "-m", "x", cwd=repo)
            (repo / "Lib/Untracked.lean").write_text("x\n", encoding="utf-8")
            self.assertEqual(pc.content_fingerprint(repo), second, "with commits, only tracked files count")

    def test_the_fingerprint_covers_what_each_main_theorem_is_checked_with(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "A.lean").write_text("def a := 1\n", encoding="utf-8")
            (repo / "companion").mkdir()
            theorem = {"paper_label": "Theorem 1", "lean_name": "A.t", "allowed_axioms": ["propext"],
                       "review": {"status": "pending"}, "challenge": None}

            def fingerprint(**changes) -> str:
                (repo / "companion/correspondence.json").write_text(json.dumps(
                    {"schema_version": pc.CORRESPONDENCE_SCHEMA, "theorems": [{**theorem, **changes}]}),
                    encoding="utf-8")
                return pc.content_fingerprint(repo)

            first = fingerprint()
            self.assertEqual(fingerprint(review={"status": "accepted"}, paper_label="Theorem 2"), first)
            for changes in ({"allowed_axioms": ["propext", "Quot.sound"]}, {"lean_name": "A.u"},
                            {"challenge": {"path": "audit/T", "sha256": "0" * 64, "solution_module": "A"}}):
                with self.subTest(changes=changes):
                    self.assertNotEqual(fingerprint(**changes), first)

    def results(self, root: Path, fingerprint: str, comparator: dict) -> tuple[Path, Path]:
        lean, judge = root / "verify-lean", root / "comparator"
        for directory in (lean, judge):
            directory.mkdir(parents=True)
            (directory / "run.json").write_text(json.dumps({"workflow": f"{directory.name}.yml", "run_id": "7",
                                                            "commit": "a" * 40, "content_fingerprint": fingerprint,
                                                            "aas_commit": "b" * 40}), encoding="utf-8")
        passed = {"result": "passed"}
        (lean / "verify-lean.json").write_text(json.dumps({
            "scan": {**passed, "files": 3}, "build": passed, "sorry": passed,
            "axioms": {"ExamplePaper.mainTheorem": {"result": "passed", "axioms": ["propext"]}},
            "axiom-audit": {**passed, "declarations": 2, "batches": 1},
            "kernel-check": {**passed, "modules": 1, "batches": 1},
            "names": {"ExamplePaper.mainTheorem": {"axiom-audit": passed, "kernel-check": passed},
                      # A declaration of a marked module: lean-checks records its own results.
                      "ExamplePaper.member": {"axiom-audit": passed, "kernel-check": passed},
                      # A name Lean prints with a letter outside ASCII.
                      "ExamplePaper.α_le": {"axiom-audit": passed, "kernel-check": passed},
                      "ExamplePaper.helper": {"axiom-audit": {"result": "not checked individually", "reason":
                                                              "a private declaration, which the audit cannot name"},
                                              "kernel-check": passed}},
            "not_checked_individually": ["ExamplePaper.hidden"]}), encoding="utf-8")
        (judge / "theorems.tsv").write_text("ExamplePaper.mainTheorem\taudit/Main\n", encoding="utf-8")
        (judge / "1-comparator.json").write_text(json.dumps(comparator), encoding="utf-8")
        return lean, judge

    def test_verification_gathers_the_results_of_this_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            checks = CheckTests()
            repo = checks.make_repo(tmp)
            checks.add_theorem(repo, "theorem ExamplePaper.mainTheorem : True := sorry\n")
            (repo / "paper/main.tex").write_text(TEX.replace("\\end{document}", "% lax begin ExamplePaper.helper\n"
                                                             "A helper.\n% lax end\n\\end{document}"), encoding="utf-8")
            git("init", "-q", cwd=repo)
            git("add", "-A", cwd=repo)
            git("commit", "-q", "-m", "x", cwd=repo)
            lean, judge = self.results(Path(tmp) / "results", pc.content_fingerprint(repo),
                                       {"comparator_status": "rejected", "comparator_detail": "statement_mismatch",
                                        "comparator_rejection_kind": "statement_mismatch",
                                        "receipt": {"path": "/x/receipt.json", "sha256": "e" * 64}})
            out = Path(tmp) / "verification.json"
            env = {k: v for k, v in os.environ.items() if not k.startswith("GITHUB_")}
            proc = subprocess.run([sys.executable, "-I", "-B", str(SCRIPT), "verification", "--repo", str(repo),
                                   "--verify-lean", str(lean), "--comparator", str(judge), "--out", str(out)],
                                  capture_output=True, text=True, encoding="utf-8", timeout=60, env=env)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            record = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(record["run"]["where"], "author-machine")
            self.assertEqual(record["content"]["fingerprint"], pc.content_fingerprint(repo))
            self.assertEqual(record["content"]["challenges"], {"audit/Main": pc.challenge_digest(repo / "audit/Main")})
            self.assertEqual([s["workflow"] for s in record["sources"]], ["verify-lean.yml", "comparator.yml"])
            theorem = record["theorems"][0]
            self.assertEqual([(c["check"], c["result"]) for c in theorem["checks"]],
                             [("scan", "passed"), ("build", "passed"), ("sorry", "passed"), ("axioms", "passed"),
                              ("axiom-audit", "passed"), ("kernel-check", "passed"), ("comparator", "rejected")])
            self.assertEqual(theorem["checks"][6]["rejection_kind"], "statement_mismatch")
            self.assertEqual(theorem["checks"][6]["receipt_sha256"], "e" * 64)
            # A marked declaration that is not a main theorem has its own audit results, and no comparator.
            self.assertEqual(record["declarations"], [{"lean_name": "ExamplePaper.helper", "checks": [
                {"check": "scan", "result": "passed"}, {"check": "build", "result": "passed"},
                {"check": "sorry", "result": "passed"},
                {"check": "axiom-audit", "result": "not checked individually",
                 "reason": "a private declaration, which the audit cannot name"},
                {"check": "kernel-check", "result": "passed"}]}, *({"lean_name": name, "checks": [
                    {"check": "scan", "result": "passed"}, {"check": "build", "result": "passed"},
                    {"check": "sorry", "result": "passed"}, {"check": "axiom-audit", "result": "passed"},
                    {"check": "kernel-check", "result": "passed"}]} for name in ("ExamplePaper.member",
                                                                                 "ExamplePaper.α_le"))])
            self.assertEqual(record["unchecked_declarations"], ["ExamplePaper.hidden"])
            self.assertNotIn("/x/receipt.json", json.dumps(record), "only a bounded summary of the comparator is kept")
            try:
                from jsonschema import Draft202012Validator
            except ImportError:
                Draft202012Validator = None
            if Draft202012Validator is not None:
                Draft202012Validator(json.loads((RUNTIME / "schemas/verification.v1.schema.json").read_text(
                    encoding="utf-8"))).validate(record)
            self.assertEqual((theorem["axioms"], theorem["review_status"]), (["propext"], "pending"))
            schema = json.loads((RUNTIME / "schemas/verification.v1.schema.json").read_text(encoding="utf-8"))
            self.assertLessEqual(set(record), set(schema["properties"]))
            self.assertLessEqual(set(schema["required"]), set(record))
            # Results of other Lean content are not used.
            (repo / "Extra.lean").write_text("def extra := 1\n", encoding="utf-8")
            git("add", "Extra.lean", cwd=repo)
            git("commit", "-q", "-m", "y", cwd=repo)
            out.unlink()
            proc = subprocess.run([sys.executable, "-I", "-B", str(SCRIPT), "verification", "--repo", str(repo),
                                   "--verify-lean", str(lean), "--comparator", str(judge), "--out", str(out)],
                                  capture_output=True, text=True, encoding="utf-8", timeout=60, env=env)
            record = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual({c["result"] for c in record["theorems"][0]["checks"]}, {"missing"})
            self.assertIn("other Lean content", record["theorems"][0]["checks"][0]["reason"])

    def test_verification_reports_what_it_cannot_read_as_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = CheckTests().make_repo(tmp)
            (repo / "lake-manifest.json").write_text('{"packages": null}', encoding="utf-8")
            git("init", "-q", cwd=repo)
            git("add", "-A", cwd=repo)
            git("commit", "-q", "-m", "x", cwd=repo)
            env = {k: v for k, v in os.environ.items() if not k.startswith("GITHUB_")}
            out = Path(tmp) / "verification.json"
            code, report = run("verification", "--repo", str(repo), "--out", str(out), env=env)
            self.assertEqual(code, 0, report)
            self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["content"]["mathlib_commit"], "")
            out.unlink()
            (repo / "lean-toolchain").unlink()
            code, report = run("verification", "--repo", str(repo), "--out", str(out), env=env)
            self.assertEqual((code, report["status"]), (2, "usage_error"))
            self.assertIn("lean-toolchain could not be read", report["checks"][0]["detail"])

    def test_verification_never_uses_pull_request_runs_and_keeps_its_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            checks = CheckTests()
            repo = checks.make_repo(tmp)
            checks.add_theorem(repo, "theorem ExamplePaper.mainTheorem : True := sorry\n")
            git("init", "-q", cwd=repo)
            git("add", "-A", cwd=repo)
            git("commit", "-q", "-m", "x", cwd=repo)
            lean, judge = self.results(Path(tmp) / "results", pc.content_fingerprint(repo),
                                       {"comparator_status": "accepted"})
            for directory in (lean, judge):
                run_file = directory / "run.json"
                run = json.loads(run_file.read_text(encoding="utf-8"))
                run_file.write_text(json.dumps({**run, "where": "github-actions", "event": "pull_request"}),
                                    encoding="utf-8")
            out = Path(tmp) / "verification.json"
            env = {k: v for k, v in os.environ.items() if not k.startswith("GITHUB_")}
            proc = subprocess.run([sys.executable, "-I", "-B", str(SCRIPT), "verification", "--repo", str(repo),
                                   "--verify-lean", str(lean), "--comparator", str(judge), "--out", str(out)],
                                  capture_output=True, text=True, encoding="utf-8", timeout=60, env=env)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            record = json.loads(out.read_text(encoding="utf-8"))
        checks_found = record["theorems"][0]["checks"]
        self.assertEqual({c["result"] for c in checks_found}, {"missing"})
        self.assertIn("pull_request run, which is never used", checks_found[0]["reason"])
        self.assertEqual((record["content"]["aas_commit"], record["sources"]), ("", []))
        try:
            from jsonschema import Draft202012Validator
        except ImportError:
            self.skipTest("optional schema test dependency unavailable")
        schema = json.loads((RUNTIME / "schemas/verification.v1.schema.json").read_text(encoding="utf-8"))
        Draft202012Validator(schema).validate(record)

    def test_site_workflow_uses_only_push_and_manual_runs(self):
        site = (pc.TEMPLATE_DIR / ".github/workflows/site.yml").read_text(encoding="utf-8")
        self.assertIn("--json databaseId,event", site)
        self.assertIn('select(.event == "push" or .event == "workflow_dispatch")', site)

    @unittest.skipUnless(shutil.which("pandoc") and shutil.which("dot"), "preview needs pandoc and Graphviz")
    def test_preview_refuses_records_of_other_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = CheckTests().make_repo(tmp)
            modules = Path(tmp) / "node_modules"
            for name in ("shiki", "pdfjs-dist", "katex"):
                (modules / name).mkdir(parents=True)
            facts = Path(tmp) / "facts.json"
            facts.write_text(json.dumps({"schema_version": "other"}), encoding="utf-8")
            code, out = run("preview", "--repo", str(repo), "--out", str(Path(tmp) / "o"), "--node-modules",
                            str(modules), "--facts", str(facts))
            self.assertEqual((code, out["status"]), (2, "usage_error"))
            self.assertIn("is not paper-companion.facts.v1", out["checks"][0]["detail"])
            code, out = run("preview", "--repo", str(repo), "--out", str(Path(tmp) / "o"), "--node-modules", str(modules))
            self.assertIn("give --lean-bin, or --facts", out["checks"][0]["detail"])
            facts.write_text(json.dumps({"schema_version": "paper-companion.facts.v1", "fingerprint": "0" * 64,
                                         "facts": {}}), encoding="utf-8")
            record = Path(tmp) / "verification.json"
            record.write_text(json.dumps({"schema_version": "paper-companion.verification.v1",
                                          "content": {"fingerprint": "0" * 64}}), encoding="utf-8")
            code, out = run("preview", "--repo", str(repo), "--out", str(Path(tmp) / "o"), "--node-modules",
                            str(modules), "--facts", str(facts), "--verification", str(record))
            self.assertEqual((code, out["status"]), (2, "usage_error"))
            self.assertIn("belongs to other Lean content", out["checks"][0]["detail"])
            self.assertFalse((Path(tmp) / "o").exists())


class FactsTests(unittest.TestCase):
    """Where a marked declaration's source is, and which marked names have no single meaning."""

    def test_a_declaration_of_a_pinned_dependency_points_to_its_repository_at_the_pinned_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            rev = "a" * 40
            (repo / "lake-manifest.json").write_text(json.dumps({"packages": [
                {"name": "«dep»", "type": "git", "url": "https://github.com/o/dep.git", "rev": rev, "subDir": "lib"},
                {"name": "other", "type": "git", "url": "https://example.org/other", "rev": rev}]}), encoding="utf-8")
            for path in (".lake/packages/dep/lib/Dep/Core.lean", ".lake/packages/other/Other.lean", "Paper/X.lean"):
                (repo / path).parent.mkdir(parents=True, exist_ok=True)
                (repo / path).write_text("", encoding="utf-8")
            facts = {"Dep.core": {"kind": "def", "module": "Dep.Core"}, "Paper.x": {"kind": "theorem", "module": "Paper.X"},
                     "Other.y": {"kind": "def", "module": "Other"}, "Mathlib.z": {"kind": "def", "module": "Mathlib.Z"},
                     "Dep.Core": {"kind": "module", "declarations": [{"kind": "def", "name": "Dep.core",
                                                                      "module": "Dep.Core"}]}}
            pc.dependency_sources(repo, facts)
            expected = {"package": "dep", "repository": "https://github.com/o/dep", "commit": rev,
                        "path": "lib/Dep/Core.lean"}
            self.assertEqual(facts["Dep.core"]["source"], expected)
            self.assertEqual(facts["Dep.Core"]["declarations"][0]["source"], expected)
            # In this repository, on a host other than GitHub, or not pinned here: no dependency link.
            for name in ("Paper.x", "Other.y", "Mathlib.z", "Dep.Core"):
                self.assertNotIn("source", facts[name])

    def test_a_tex_file_that_is_not_utf8_is_left_to_the_tex_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            paper = Path(tmp)
            (paper / "a.tex").write_text("% lax begin A.b\nx\n% lax end\n", encoding="utf-8")
            (paper / "b.tex").write_bytes(b"% lax begin C.d\n\xff\n% lax end\n")
            self.assertEqual(pc.marked_names(paper), ["A.b"])

    def test_a_marked_name_must_name_one_thing(self):
        facts = {"A": {"kind": "theorem"}, "B": {"kind": "ambiguous"}, "C": {"kind": "missing"}}
        self.assertEqual(pc.unresolved(["A"], facts), "")
        self.assertEqual(pc.unresolved(["A", "B", "C", "D"], facts),
                         "names not found in the built library: ['C', 'D']; "
                         "names of both a module and a declaration: ['B']")


@unittest.skipUnless(shutil.which("git"), "assemble-input copies pinned git dependencies")
class AssembleInputTests(unittest.TestCase):
    """The solution directory: the import closure over the paper and its pinned dependencies."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.store = base / "store"
        (self.store / ".lake/packages/mathlib/.lake/build/lib/lean").mkdir(parents=True)
        (self.store / ".lake/packages/mathlib/.lake/build/lib/lean/Mathlib.olean").write_bytes(b"")
        (self.store / "lake-manifest.json").write_text(json.dumps({"packages": [{"name": "mathlib"}]}), encoding="utf-8")
        self.dep = base / "dep-origin"
        (self.dep / "Dep").mkdir(parents=True)
        (self.dep / "Dep/Core.lean").write_text("import Mathlib.Logic.Basic\ndef core := 1\n", encoding="utf-8")
        (self.dep / "scripts").mkdir()
        (self.dep / "scripts/Tool.lean").write_text("def tool := 1\n", encoding="utf-8")
        git("init", "-q", cwd=self.dep)
        git("config", "uploadpack.allowAnySHA1InWant", "true", cwd=self.dep)
        git("add", "-A", cwd=self.dep)
        git("commit", "-q", "-m", "dep", cwd=self.dep)
        self.rev = git("rev-parse", "HEAD", cwd=self.dep)
        self.repo = base / "repo"
        (self.repo / "Paper").mkdir(parents=True)
        (self.repo / "Paper/Main.lean").write_text("import Dep.Core\nimport Init\ntheorem t : True := trivial\n", encoding="utf-8")
        (self.repo / "audit/Main/Paper").mkdir(parents=True)
        (self.repo / "audit/Main/Paper/Main.lean").write_text("-- a frozen copy\n", encoding="utf-8")
        self._manifest(self.rev)
        self.out = base / "input"

    DEP_URL = "https://example.invalid/dep"

    def _manifest(self, rev: str, url: str = DEP_URL, name: str = "«dep»") -> None:
        packages = [{"name": "mathlib", "type": "git", "url": "x", "rev": "0" * 40},
                    {"name": name, "type": "git", "url": url, "rev": rev}]
        (self.repo / "lake-manifest.json").write_text(json.dumps({"packages": packages}), encoding="utf-8")

    def _fetching(self, env: dict[str, str] | None = None) -> dict[str, str]:
        """Git fetches the dependency's https address from the local repository instead, by url.insteadOf."""
        env = dict(os.environ if env is None else env)
        count = int(env.get("GIT_CONFIG_COUNT", "0"))
        return {**env, "GIT_CONFIG_COUNT": str(count + 1), f"GIT_CONFIG_KEY_{count}": f"url.{self.dep.as_posix()}.insteadOf",
                f"GIT_CONFIG_VALUE_{count}": self.DEP_URL}

    def _assemble(self, *extra: str, env: dict[str, str] | None = None) -> tuple[int, dict]:
        return run("assemble-input", "--repo", str(self.repo), "--store", str(self.store),
                   "--out", str(self.out), "--module", "Paper.Main", *extra, env=env)

    def _files(self) -> list[str]:
        return sorted(p.relative_to(self.out).as_posix() for p in self.out.rglob("*") if p.is_file())

    def test_local_checkout_and_fetch(self) -> None:
        local = self.repo / ".lake/packages/dep"
        local.parent.mkdir(parents=True)
        shutil.copytree(self.dep, local)
        code, out = self._assemble()
        self.assertEqual(code, 0, out)
        self.assertEqual(self._files(), ["Dep/Core.lean", "Paper/Main.lean"])
        self.assertEqual((self.out / "Paper/Main.lean").read_text(encoding="utf-8"),
                         (self.repo / "Paper/Main.lean").read_text(encoding="utf-8"))
        shutil.rmtree(self.out)
        # Git writes its objects read-only, which Windows will not delete.
        for item in local.rglob("*"):
            if item.is_file():
                item.chmod(0o600)
        shutil.rmtree(local)
        # Without a checkout at the pinned commit, only --fetch gets the dependency.
        code, out = self._assemble()
        self.assertEqual(code, 1)
        self.assertIn("--fetch", out["checks"][-1]["detail"])
        self.assertFalse(self.out.exists())
        code, out = self._assemble("--fetch", env=self._fetching())
        self.assertEqual(code, 0, out)
        self.assertEqual(self._files(), ["Dep/Core.lean", "Paper/Main.lean"])

    def test_a_manifest_that_is_no_list_of_packages_is_reported(self) -> None:
        for text, detail in (("[]", "no list of package objects"), ('{"packages": [5]}', "no list of package objects"),
                             ('{"packages": ' + "[" * 100000 + "]" * 100000 + "}", "nested too deeply")):
            with self.subTest(detail=detail, text=text[:20]):
                (self.repo / "lake-manifest.json").write_text(text, encoding="utf-8")
                code, out = self._assemble()
                self.assertEqual(code, 1, out)
                self.assertIn(detail, out["checks"][-1]["detail"])
                self.assertFalse(self.out.exists())

    @unittest.skipUnless(os.name == "posix", "the fsmonitor command is a shell command")
    def test_no_git_command_runs_a_command_the_checkouts_own_configuration_names(self) -> None:
        # `git status` runs a checkout's core.fsmonitor; the files are read from the pinned commit's objects.
        local = self.repo / ".lake/packages/dep"
        local.parent.mkdir(parents=True)
        shutil.copytree(self.dep, local)
        marker = Path(self.tmp.name) / "fsmonitor-ran"
        git("config", "core.fsmonitor", f"touch {marker}", cwd=local)
        code, out = self._assemble()
        self.assertEqual(code, 0, out)
        self.assertFalse(marker.exists())

    def test_a_dependency_git_could_read_as_an_option_is_refused(self) -> None:
        marker = Path(self.tmp.name) / "ran"
        for url, name, detail in ((f"--upload-pack=touch {marker}", "«dep»", "dep: the url must be an https address"),
                                  (str(self.dep), "«dep»", "dep: the url must be an https address"),
                                  (self.DEP_URL, "-dep", "'-dep': not a package name")):
            with self.subTest(url=url, name=name):
                self._manifest(self.rev, url, name)
                code, out = self._assemble("--fetch")
                self.assertEqual(code, 1, out)
                self.assertIn(detail, out["checks"][-1]["detail"])
                self.assertFalse(marker.exists())
                self.assertFalse(self.out.exists())

    def test_a_checkout_that_converts_line_endings_still_gives_the_pinned_bytes(self) -> None:
        # Git for Windows converts LF to CRLF when it checks files out (core.autocrlf), in a local checkout
        # and in a fetched one alike; the comparator must still read the bytes of the pinned commit.
        converting = {**os.environ, "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.autocrlf",
                      "GIT_CONFIG_VALUE_0": "true"}
        pinned = subprocess.run(["git", "cat-file", "blob", f"{self.rev}:Dep/Core.lean"], cwd=self.dep,
                                capture_output=True, check=True, timeout=60).stdout
        local = self.repo / ".lake/packages/dep"
        local.parent.mkdir(parents=True)
        shutil.copytree(self.dep, local)
        (local / "Dep/Core.lean").unlink()
        subprocess.run(["git", "checkout", "--", "."], cwd=local, env=converting, capture_output=True,
                       check=True, timeout=60)
        self.assertIn(b"\r\n", (local / "Dep/Core.lean").read_bytes())
        code, out = self._assemble(env=converting)
        self.assertEqual(code, 0, out)
        self.assertEqual((self.out / "Dep/Core.lean").read_bytes(), pinned)
        shutil.rmtree(self.out)
        for item in local.rglob("*"):
            if item.is_file():
                item.chmod(0o600)
        shutil.rmtree(local)
        code, out = self._assemble("--fetch", env=self._fetching(converting))
        self.assertEqual(code, 0, out)
        self.assertEqual((self.out / "Dep/Core.lean").read_bytes(), pinned)

    def test_an_untracked_file_of_a_local_checkout_is_never_copied(self) -> None:
        local = self.repo / ".lake/packages/dep"
        local.parent.mkdir(parents=True)
        shutil.copytree(self.dep, local)
        (local / "Dep/Extra.lean").write_text("def extra := 1\n", encoding="utf-8")
        (self.repo / "Paper/Main.lean").write_text("import Dep.Core\nimport Dep.Extra\ntheorem t : True := trivial\n",
                                                   encoding="utf-8")
        code, out = self._assemble()
        self.assertEqual(code, 1)
        self.assertIn("Dep.Extra: dep/Dep/Extra.lean is not the file of the pinned commit", out["checks"][-1]["detail"])
        self.assertFalse(self.out.exists())

    def test_refusals(self) -> None:
        local = self.repo / ".lake/packages/dep"
        local.parent.mkdir(parents=True)
        shutil.copytree(self.dep, local)
        (self.repo / "Dep").mkdir()
        (self.repo / "Dep/Core.lean").write_text("def core := 2\n", encoding="utf-8")
        code, out = self._assemble()
        self.assertEqual(code, 1)
        self.assertIn("Dep.Core is in both paper and dep", out["checks"][-1]["detail"])
        shutil.rmtree(self.repo / "Dep")
        (self.repo / "Paper/Main.lean").write_text("import Other.Thing\n", encoding="utf-8")
        code, out = self._assemble()
        self.assertEqual(code, 1)
        self.assertIn("Other.Thing is neither", out["checks"][-1]["detail"])
        self._manifest("1" * 40)
        (self.repo / "Paper/Main.lean").write_text("import Dep.Core\n", encoding="utf-8")
        code, out = self._assemble()
        self.assertEqual(code, 1)
        self.assertFalse(self.out.exists())


class SchemaTests(unittest.TestCase):
    SCHEMAS = sorted((RUNTIME / "schemas").glob("*.schema.json"))

    def test_schemas_are_draft_2020_12(self):
        self.assertEqual([p.name for p in self.SCHEMAS], ["correspondence.v1.schema.json",
                                                           "verification.v1.schema.json",
                                                           "visual-records.v1.schema.json"])
        for path in self.SCHEMAS:
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["$schema"], "https://json-schema.org/draft/2020-12/schema")

    def test_a_declaration_name_may_hold_any_letter_lean_prints(self):
        data = json.loads((RUNTIME / "schemas/verification.v1.schema.json").read_text(encoding="utf-8"))
        pattern = data["$defs"]["declaration"]["properties"]["lean_name"]["pattern"]
        for name in ("Paper.α_le", "Kempe.φ'", "Paper.«term_≺_»"):
            self.assertRegex(name, pattern)
        self.assertNotRegex("two words", pattern)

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


class PreviewInputTests(unittest.TestCase):
    """What preview refuses before it builds anything, and what its build copies leave out."""

    def test_a_used_work_directory_and_a_short_commit_are_refused_with_a_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            work = Path(tmp) / "work"
            (work / "public").mkdir(parents=True)
            base = ["preview", "--repo", str(repo), "--out", str(Path(tmp) / "out"), "--node-modules", tmp]
            code, out = run(*base, "--work", str(work))
            self.assertEqual(code, 2)
            self.assertIn("not an empty directory", out["checks"][0]["detail"])
            code, out = run(*base, "--commit", "abc1234")
            self.assertEqual(code, 2)
            self.assertIn("40 hexadecimal", out["checks"][0]["detail"])
            code, out = run(*base, "--reference-pdf", str(Path(tmp) / "none.pdf"))
            self.assertEqual(code, 2)
            self.assertIn("give the reference PDF", out["checks"][0]["detail"])

    def test_interactions_needs_a_built_site_and_a_browser(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run("interactions", "--site", tmp, "--browser", "chromium")
            self.assertEqual(code, 2)
            self.assertIn("not a site that preview built", out["checks"][0]["detail"])
            (Path(tmp) / "lean").mkdir()
            (Path(tmp) / "lean/index.html").write_text("<p>x</p>", encoding="utf-8")
            code, out = run("interactions", "--site", tmp, "--browser", "no-such-browser-here")
            self.assertEqual(code, 2)
            self.assertIn("not a browser on this machine", out["checks"][0]["detail"])
            # A program that is no browser starts and stops at once: the checks did not run.
            code, out = run("interactions", "--site", tmp, "--browser", sys.executable)
            self.assertEqual((code, out["status"]), (1, "incomplete"))
            self.assertEqual([(c["name"], c["status"]) for c in out["checks"]], [("browser", "not_run")])

    def test_build_copies_leave_out_build_outputs_but_keep_a_shipped_bbl(self):
        with tempfile.TemporaryDirectory() as tmp:
            paper = Path(tmp) / "paper"
            (paper / "figures").mkdir(parents=True)
            for name in ("main.tex", "main.aux", "main.log", "main.pdf", "main.bbl", "main.synctex.gz",
                         "figures/plot.pdf", "figures/old.aux", "sec.tex"):
                (paper / name).write_text("x\n", encoding="utf-8")
            self.assertEqual(pc.build_outputs(paper), ["figures/old.aux", "main.aux", "main.log", "main.pdf",
                                                       "main.synctex.gz"])
            pc.copy_for_build(paper, Path(tmp) / "copy")
            copied = sorted(p.relative_to(Path(tmp) / "copy").as_posix() for p in (Path(tmp) / "copy").rglob("*")
                            if p.is_file())
        self.assertEqual(copied, ["figures/plot.pdf", "main.bbl", "main.tex", "sec.tex"])

    def test_the_build_date_is_the_commit_time_and_is_restored(self):
        saved = {name: os.environ.pop(name, None) for name in ("SOURCE_DATE_EPOCH", "FORCE_SOURCE_DATE")}
        try:
            with tempfile.TemporaryDirectory() as tmp:
                repo = Path(tmp)
                with pc.source_date(repo) as epoch:
                    self.assertEqual(epoch, "")
                    self.assertNotIn("SOURCE_DATE_EPOCH", os.environ)
                git("init", "-q", cwd=repo)
                (repo / "a.txt").write_text("a\n", encoding="utf-8")
                git("add", "a.txt", cwd=repo)
                git("commit", "-q", "-m", "x", cwd=repo)
                with pc.source_date(repo) as epoch:
                    self.assertEqual(epoch, pc.commit_time(repo))
                    self.assertTrue(epoch.isdigit())
                    self.assertEqual((os.environ["SOURCE_DATE_EPOCH"], os.environ["FORCE_SOURCE_DATE"]), (epoch, "1"))
                self.assertNotIn("SOURCE_DATE_EPOCH", os.environ)
                self.assertNotIn("FORCE_SOURCE_DATE", os.environ)
                os.environ["SOURCE_DATE_EPOCH"] = "12345"
                with pc.source_date(repo) as epoch:
                    self.assertEqual(epoch, "12345")
                self.assertEqual(os.environ["SOURCE_DATE_EPOCH"], "12345")
                self.assertNotIn("FORCE_SOURCE_DATE", os.environ)
        finally:
            for name, value in saved.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value


class InProcessTests(unittest.TestCase):
    def test_main_returns_the_exit_code(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(StringIO()) as out:
            self.assertEqual(pc.main(["check", "--repo", str(Path(tmp) / "absent")]), 2)
        self.assertEqual(json.loads(out.getvalue())["command"], "check")


if __name__ == "__main__":
    unittest.main()
