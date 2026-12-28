"""paper-companion runtime: template, init, check, ready and preview, offline."""
from __future__ import annotations

import importlib.util
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
sys.dont_write_bytecode = True
import tempfile
import textwrap
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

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
    "--repository": "example-owner/Example-Companion",
    "--lean-package": "ExamplePaper",
    "--lean-toolchain": "leanprover/lean4:v4.37.0",
    "--mathlib-rev": "b19a33db3379b26e9dd8e640ee93c4f0548fca0a",
    "--paper-license": "CC-BY-SA-4.0",
    "--main-theorem": "ExamplePaper.mainTheorem",
    "--main-module": "ExamplePaper.Main",
}
TEX = r"""\documentclass{article}
\usepackage{amsthm}
\newtheorem{theorem}{Theorem}[section]
\begin{document}
\section{Results}
% lax begin ExamplePaper.mainTheorem
\begin{theorem}\label{thm:main}Every example works.\end{theorem}
% lax end
\end{document}
"""
LEAN_FILES = {
    "ExamplePaper.lean": "import ExamplePaper.Main\n",
    "ExamplePaper/Defs.lean": "namespace ExamplePaper\n\n/-- An example works. -/\ndef Works (_ : Nat) : Prop := True\n\n"
                              "end ExamplePaper\n",
    "ExamplePaper/Main.lean": "import ExamplePaper.Defs\n\nnamespace ExamplePaper\n\n"
                              "/-- The main theorem. -/\ntheorem mainTheorem : ∀ n, Works n := fun _ => trivial\n\nend ExamplePaper\n",
    "Challenge/Defs.lean": "import Mathlib\n\nnamespace ExamplePaper\n\ndef Works (_ : Nat) : Prop := True\n\nend ExamplePaper\n",
}
DIFFERENCES = "The Lean statement of Theorem 1.2, `ExamplePaper.mainTheorem`, says the same as the printed one.\n"
# What the author writes in the places of the template, by file and by words of the place; nothing in the others.
ANSWERS = {
    "README.md": {"version N of the paper": "version 1 of the paper",
                  "one row for each theorem": "| [`mainTheorem`](ExamplePaper/Main.lean#L6) | Every example works. | None |"},
    "CORRESPONDENCE.md": {"how the Lean statements": DIFFERENCES},
    "Challenge.lean": {"import Challenge.<File>": "import Challenge.Defs\n",
                       "as its whole proof": "namespace ExamplePaper\n\n/-- Theorem 1.1.\n“Every example\nworks.” -/\n"
                                             "theorem mainTheorem : ∀ n, Works n := by\n  sorry\n\nend ExamplePaper\n"},
    "paper/CHANGES.md": {"for each version after the first": "## Version 2 (3 May 2027)\n\nVersion 2 differs from version 1 in "
                                                             "one word.\n"},
}
FILL = re.compile(r"<!--\s*fill:.*?-->|^(--|#) fill:[^\n]*\n(?:\1[^\n]*\n)*", re.M | re.S)


def run(*args: str, env: dict[str, str] | None = None) -> tuple[int, dict]:
    proc = subprocess.run([sys.executable, "-I", "-B", str(SCRIPT), *args],
                          capture_output=True, text=True, encoding="utf-8", timeout=60, env=env)
    return proc.returncode, json.loads(proc.stdout)


def values_args(**changes: str) -> list[str]:
    values = VALUES | {"--" + name.replace("_", "-"): value for name, value in changes.items()}
    return [x for pair in values.items() for x in pair]


def checks_by_name(payload: dict) -> dict:
    return {c["name"]: c for c in payload["checks"]}


def template_names() -> list[str]:
    return [src.relative_to(pc.TEMPLATE_DIR).as_posix() for src in pc.template_files()]


def write(repo: Path, name: str, text: str) -> None:
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text(text, encoding="utf-8", newline="\n")


def fill_places(repo: Path) -> None:
    """What the template leaves to the author: the places in ANSWERS, and an example for every <...>."""
    for name in template_names():
        answers = ANSWERS.get(name, {})
        text = FILL.sub(lambda m: next((answer for words, answer in answers.items() if words in m[0]), ""),
                        (repo / name).read_text(encoding="utf-8"))
        write(repo, name, pc.ANGLE.sub(lambda m: "version 1 of the paper" if "version N" in m[0] else "Example", text)
              if name in pc.ANGLE_FILES else text)


def make_repo(tmp: str, tex: str = TEX, **values: str) -> Path:
    """A small repository made from the template, with everything an author adds and fills in."""
    repo = Path(tmp) / "repo"
    code, out = run("init", "--repo", str(repo), "--apply", *values_args(**values))
    assert code == 0, out
    fill_places(repo)
    # Its paper is version 1, so there are no changes to list.
    (repo / "paper/CHANGES.md").unlink()
    for name, text in {**LEAN_FILES, "paper/paper.tex": tex, "paper/paper.pdf": "%PDF-1.5\n",
                       "lake-manifest.json": "{}\n",
                       "scripts/expected_paper_labels.tsv": "theorem\t1.1\tthm:main\tpage 1\n"}.items():
        write(repo, name, text)
    generator = (repo / "scripts/gen_correspondence.py").read_text(encoding="utf-8")
    write(repo, "scripts/gen_correspondence.py", generator.replace("HYPOTHESES = {}", 'HYPOTHESES = {"thm:main": "None"}'))
    if sys.version_info >= pc.build_site.SCRIPTS_PYTHON:
        code, said = script(repo, "gen_correspondence.py")
        assert code == 0 or tex != TEX, said
    return repo


def script(repo: Path, name: str, *options: str, stdin: str = "") -> tuple[int, str]:
    proc = subprocess.run([sys.executable, "-B", str(repo / "scripts" / name), *options], cwd=repo, input=stdin,
                          capture_output=True, text=True, encoding="utf-8", timeout=60,
                          env={**os.environ, "PYTHONUTF8": "1"})
    return proc.returncode, proc.stdout + proc.stderr


def git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=", *args],
                          cwd=cwd, capture_output=True, text=True, encoding="utf-8", check=True,
                          timeout=60).stdout.strip()


# The scripts of the template read lakefile.toml with tomllib, which Python has since 3.11.
needs_tomllib = unittest.skipIf(sys.version_info < pc.build_site.SCRIPTS_PYTHON, "the template's scripts need Python 3.11")


class TemplateTests(unittest.TestCase):
    def test_every_placeholder_is_a_known_value(self):
        for src in pc.template_files():
            for name in pc.placeholders_of(src):
                self.assertIn(name, {*pc.VALUE_RULES, *pc.DERIVED_VALUES}, f"{src}: unknown placeholder {name}")
        self.assertLessEqual(set(pc.DERIVED_VALUES.values()), set(pc.VALUE_RULES))

    def test_every_paper_gets_these_files_and_no_others(self):
        # One template for every paper: a file that is added here is added to every repository.
        self.assertEqual(template_names(), sorted([
            ".github/workflows/verify.yml", ".gitignore", "CITATION.cff", "CORRESPONDENCE.md", "Challenge.lean",
            "LICENSE", "Meta/AxiomsAudit.lean", "Meta/SiteFacts.lean", "NOTICE.md", "README.md", "comparator.json",
            "formalization.yaml", "lakefile.toml", "lean-toolchain", "licenses/LICENSE-TSTJ-Small-Treewidth.txt",
            "paper/CHANGES.md", "scripts/check_axioms.py", "scripts/check_inventory.py",
            "scripts/expected_paper_labels.tsv", "scripts/gen_correspondence.py", "scripts/field_index.py",
            "scripts/lean_scan.py",
            "site/COPYING", "site/package.json", "site/package-lock.json", "site/build_site.py",
            "site/site_build.py", "site/site_interactions.py", "site/site_lean.py", "site/site_visual.py",
            "site/tex_compile.py", "site/tex_sanitize.py", "site/assets/THIRD_PARTY_LICENSES.txt",
            "site/assets/companionpos.sty", "site/assets/highlight.mjs", "site/assets/katex.mjs",
            "site/assets/lean-view.mjs", "site/assets/site.css"]))

    def test_nothing_that_is_published_names_these_tools(self):
        for path in pc.template_files():
            self.assertNotRegex(pc.template_text(path), r"(?i)ai-agents-skills|\bAAS\b|AAS_|paper[-_ ]companion",
                                path)

    def test_the_sources_of_the_template_are_credited(self):
        notice = (pc.TEMPLATE_DIR / "NOTICE.md").read_text(encoding="utf-8")
        for needle in ("https://laxarchive.org", "https://github.com/hoanganhduc/TSTJ-Small-Treewidth/tree/"):
            self.assertIn(needle, notice)
        for name in ("check_axioms.py", "check_inventory.py", "gen_correspondence.py", "../.github/workflows/verify.yml"):
            self.assertIn("TSTJ-Small-Treewidth by Niranka", " ".join(
                (pc.TEMPLATE_DIR / "scripts" / name).read_text(encoding="utf-8")[:900].split()), name)
        skill = (ROOT / "canonical/skills/paper-companion/SKILL.md").read_text(encoding="utf-8")
        for needle in ("https://laxarchive.org", "https://github.com/hoanganhduc/TSTJ-Small-Treewidth",
                       "https://github.com/amelieloher/math-paper-skills",
                       "https://github.com/scottnarmstrong/HighContrastHomogenization",
                       "https://github.com/scottnarmstrong/LeanAutoformalizationSkills"):
            self.assertIn(needle, skill)

    def test_lakefile_keeps_lake_quiet_and_builds_only_the_library_by_default(self):
        text = (pc.TEMPLATE_DIR / "lakefile.toml").read_text(encoding="utf-8")
        self.assertRegex(text, r"(?m)^allowNonModules = true$")
        self.assertIn('defaultTargets = ["{{LEAN_PACKAGE}}"]', text)
        self.assertEqual(re.findall(r'(?m)^name = "([^"]+)"', text),
                         ["{{LEAN_PACKAGE}}", "mathlib", "{{LEAN_PACKAGE}}", "Meta", "Challenge"])

    def test_the_workflow_pins_its_actions_and_starts_only_by_hand(self):
        text = (pc.TEMPLATE_DIR / ".github/workflows/verify.yml").read_text(encoding="utf-8")
        self.assertIn("permissions:\n  contents: read", text)
        self.assertIn("persist-credentials: false", text)
        self.assertRegex(text, r"(?m)^  workflow_dispatch:$")
        self.assertNotRegex(text, r"(?m)^  (push|pull_request|schedule):")
        for use in re.findall(r"uses: (\S+)", text):
            self.assertRegex(use, r"@[0-9a-f]{40}$", f"{use} is not pinned to a commit")

    def test_site_uses_only_this_jobs_results_and_saves_the_checked_pages(self):
        workflow = (pc.TEMPLATE_DIR / ".github/workflows/verify.yml").read_text(encoding="utf-8")
        verify, site = workflow.split("\n  site:\n")
        self.assertIn("verification_id: ${{ steps.upload.outputs.artifact-id }}", verify)
        self.assertIn("needs: verify", site)
        self.assertIn("artifact-ids: ${{ needs.verify.outputs.verification_id }}", site)
        self.assertIn("ref: ${{ github.sha }}", site)
        self.assertIn("merge-multiple: true", site)
        self.assertIn("include-hidden-files: true", site)  # .nojekyll
        self.assertNotRegex(workflow, r": write|deploy-pages|git push|gh run list")
        order = ["actions/download-artifact@", "verification.json", "npm ci", "site/build_site.py preview",
                 '--commit "$GITHUB_SHA"', "site/build_site.py interactions", "actions/upload-artifact@", "name: site\n"]
        positions = [site.index(item) for item in order]
        self.assertEqual(positions, sorted(positions))
        check = textwrap.dedent(site.split("<<'PY'\n", 1)[1].split("          PY\n", 1)[0])
        with tempfile.TemporaryDirectory() as tmp:
            results = Path(tmp) / "verification"
            for name in ("axioms.txt", "facts.jsonl"):
                write(results, name, "data")
            def validate(commit: str, run_id: str) -> str:
                write(results, "verification.json", json.dumps({"commit": commit, "run_id": run_id}))
                proc = subprocess.run([sys.executable, "-B", "-"], input=check, text=True, encoding="utf-8", capture_output=True,
                                      env={**os.environ, "RUNNER_TEMP": tmp, "GITHUB_SHA": "a" * 40, "GITHUB_RUN_ID": "37"},
                                      timeout=30)
                return proc.stderr if proc.returncode else ""
            self.assertEqual(validate("a" * 40, "37"), "")
            self.assertIn("different commit", validate("b" * 40, "37"))
            self.assertIn("workflow run", validate("a" * 40, "38"))
            (results / "facts.jsonl").unlink()
            self.assertIn("facts.jsonl", validate("a" * 40, "37"))

    def test_verify_runs_leans_own_checks_and_then_the_scripts(self):
        text = (pc.TEMPLATE_DIR / ".github/workflows/verify.yml").read_text(encoding="utf-8")
        steps = ['lake-check: "true"', "lake comparator --config comparator.json", "lake build Meta.AxiomsAudit",
                 "python3 scripts/check_axioms.py\n", "Meta/SiteFacts.lean", "python3 scripts/check_inventory.py",
                 "python3 scripts/check_axioms.py --scan", "python3 scripts/gen_correspondence.py --check",
                 "name: verification\n"]
        places = [text.index(step) for step in steps]
        self.assertEqual(places, sorted(places))
        for name in pc.build_site.VERIFY_FILES:
            self.assertIn(name, text)
        # A step that fails fails the run.
        self.assertNotIn("continue-on-error", text)
        self.assertNotIn("|| true", text)

    def test_the_record_of_verify_holds_the_outcome_of_each_step(self):
        text = (pc.TEMPLATE_DIR / ".github/workflows/verify.yml").read_text(encoding="utf-8")
        step = text[text.index("- name: Record verification results\n"):text.index("- name: Upload verification results\n")]
        self.assertIn("\n        if: always()\n", step)
        steps = re.findall(r"(?m)^        id: (\w+)$", text[:text.index("- name: Record verification results")])
        self.assertEqual(dict(re.findall(r"(?m)^          ([A-Z_]+): \$\{\{ (.+) \}\}$", step)),
                         {**{name.upper(): f"steps.{name}.outcome" for name in steps},
                          "LAKE_CHECK": "steps.lean.outputs.lake-check-status || 'skipped'"})
        program = textwrap.dedent(step[step.index("<<'PY'\n") + len("<<'PY'\n"):step.index("          PY\n")])

        def record(folder: Path, checkout: str = "success") -> dict:
            # lean-action writes the status of lake check in capitals.
            outcomes = {**{name.upper(): "success" for name in steps}, "CHECKOUT": checkout, "LAKE_CHECK": "SUCCESS",
                        "COMPARATOR": "failure"}
            subprocess.run([sys.executable, "-B", "-"], input=program, cwd=folder, text=True, encoding="utf-8", check=True,
                           timeout=60, env={**os.environ, **outcomes, "GITHUB_SHA": "a" * 40, "GITHUB_RUN_ID": "37",
                                            "GITHUB_RUN_ATTEMPT": "2", "RUNNER_TEMP": str(folder.parent)})
            return json.loads((folder.parent / "verification/verification.json").read_text(encoding="utf-8"))

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "checkout"
            for name in ("A.lean", ".lake/x.olean", "build.log"):
                write(folder, name, "one\n")
            first = record(folder)
            self.assertEqual(first["commit"], "a" * 40)
            self.assertEqual((first["run_id"], first["run_attempt"]), ("37", "2"))
            self.assertEqual(first["steps"], {**dict.fromkeys([*steps, "lake_check"], "success"), "comparator": "failure"})
            for name in (".lake/x.olean", "build.log"):
                write(folder, name, "two\n")
            self.assertEqual(record(folder), first)
            write(folder, "A.lean", "two\n")
            self.assertNotEqual(record(folder)["source_sha256"], first["source_sha256"])
            self.assertIsNone(record(folder, "failure")["source_sha256"])
        try:
            from jsonschema import Draft202012Validator
        except ImportError:
            return  # an optional dependency of the tests
        Draft202012Validator(json.loads((RUNTIME / "schemas/verification.v1.schema.json").read_text(encoding="utf-8"))
                             ).validate(first)


class InitTests(unittest.TestCase):
    def test_plan_writes_nothing_and_lists_the_values_to_give(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            code, out = run("init", "--repo", str(repo))
            self.assertEqual(code, 0)
            self.assertEqual(out["status"], "planned")
            self.assertFalse(repo.exists())
            self.assertTrue(all(a["action"] == "would_add" for a in out["actions"]))
            # A value that init derives, such as the address of the website, is listed as the one it comes from.
            self.assertEqual(out["missing_values"], sorted(pc.VALUE_RULES))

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
            self.assertEqual(written, template_names())
            self.assertFalse((pc.SITE_DIR / "package.json").exists())
            lock = json.loads((repo / "site/package-lock.json").read_text(encoding="utf-8"))
            package = json.loads((repo / "site/package.json").read_text(encoding="utf-8"))
            self.assertEqual(package, {"private": True, **lock["packages"][""]})
            self.assertEqual(json.loads((repo / "comparator.json").read_text(encoding="utf-8"))["theorem_names"],
                             ["ExamplePaper.mainTheorem"])
            for path in repo.rglob("*"):
                if path.is_file():
                    text = path.read_text(encoding="utf-8")
                    self.assertIsNone(pc.PLACEHOLDER.search(text), path)
            for name in ("CITATION.cff", "formalization.yaml"):
                self.assertIn(r'A \"quoted\" title: with a colon"', (repo / name).read_text(encoding="utf-8"), name)
            self.assertEqual((repo / "lean-toolchain").read_text(encoding="utf-8"), "leanprover/lean4:v4.37.0\n")
            readme = (repo / "README.md").read_text(encoding="utf-8")
            self.assertIn('# A "quoted" title: with a colon\n', readme)
            self.assertIn("**[Companion website](https://example-owner.github.io/Example-Companion/):**", readme)
            self.assertIn("[ExamplePaper/Main.lean](ExamplePaper/Main.lean) contains the main results.", readme)
            self.assertIn("selects Lean 4.37.0. ", readme)
            self.assertIn("title         = {{A \"quoted\" title: with a colon}},", readme)
            self.assertIn("eprint        = {2610.31263},", readme)
            self.assertIn('"uses [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/), the licence of the '
                          'paper on arXiv"; or', readme)

    def test_a_licence_has_the_name_and_the_address_that_readers_know(self):
        for licence, link in (("CC-BY-4.0", "[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)"),
                              ("CC-BY-NC-ND-4.0", "[CC BY-NC-ND 4.0](https://creativecommons.org/licenses/by-nc-nd/4.0/)"),
                              ("CC0-1.0", "[CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/)"),
                              ("none", "none"), ("", "")):
            values = dict.fromkeys(pc.VALUE_RULES, "") | {"PAPER_LICENSE": licence}
            self.assertEqual(pc.derived_values(values)["PAPER_LICENSE_LINK"], link)

    def test_a_paper_that_is_not_on_arxiv_leaves_the_number_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            code, out = run("init", "--repo", str(repo), "--apply", *values_args(arxiv_id="none", paper_license="none"))
            self.assertEqual((code, out["status"]), (0, "applied"), out)
            # The places still say what to write for a paper that is there, or that is not.
            readme = (repo / "README.md").read_text(encoding="utf-8")
            self.assertIn('"version N of the paper", for a paper that is not on arXiv with its date', readme)
            self.assertIn("(https://arxiv.org/abs/{{ARXIV_ID}}vN)", readme)
            self.assertIn('"has no public licence, and all rights stay with its authors"', readme)
            fill_places(repo)
            for name in template_names():
                if name.startswith("site/"):
                    source = pc.template_text(pc.TEMPLATE_DIR / name)
                    self.assertEqual((repo / name).read_bytes(), source.encode("utf-8"), name)
                elif not name.startswith("scripts/"):
                    self.assertNotRegex((repo / name).read_text(encoding="utf-8"), r"(?i)arxiv(?!\.org/abs/…)(?!: \[)", name)
            readme = " ".join((repo / "README.md").read_text(encoding="utf-8").split())
            self.assertIn("by A. Author and B. Author. A copy of the paper is in", readme)
            self.assertIn("title = {{A \"quoted\" title: with a colon}}, year = {}, } ```", readme)

    def test_pending_arxiv_uses_the_same_fields_without_publishing_a_fake_identifier(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp, arxiv_id="pending")
            marker = "XXXX.XXXXXX"
            for name, count in (("README.md", 3), ("CITATION.cff", 1), ("formalization.yaml", 1)):
                self.assertEqual((repo / name).read_text(encoding="utf-8").count(marker), count)
            self.assertEqual([p.name for p in repo.rglob("*.py") if marker in p.read_text(encoding="utf-8")], [])
            self.assertIn("[arXiv:XXXX.XXXXXX](https://arxiv.org/abs/XXXX.XXXXXX)",
                          (repo / "README.md").read_text(encoding="utf-8"))
            self.assertEqual(pc.paper_identity(repo)[1], "")
            self.assertEqual(pc.check_template_text(repo).status, "pass")
            self.assertEqual(pc.check_versions(repo).status, "warn")
            self.assertEqual(checks_by_name(run("ready", "--repo", str(repo))[1])["arxiv_version"]["status"], "fail")
            for name in ("README.md", "formalization.yaml", "CITATION.cff"):
                path = repo / name
                original = path.read_text(encoding="utf-8")
                write(repo, name, original.replace(marker, "2610.31263", 1))
                self.assertEqual(pc.check_versions(repo).status, "fail", name)
                write(repo, name, original)
            for name in ("README.md", "formalization.yaml", "CITATION.cff"):
                write(repo, name, (repo / name).read_text(encoding="utf-8").replace(marker, "2610.31263"))
            self.assertEqual(pc.paper_identity(repo)[1], "2610.31263")
            self.assertEqual(pc.check_template_text(repo).status, "pass")
            self.assertEqual(pc.check_versions(repo).status, "pass")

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
            os.symlink(outside, repo / "scripts")
            code, out = run("init", "--repo", str(repo), "--apply", *values_args())
            self.assertEqual(code, 1)
            self.assertEqual({a["path"]: a["action"] for a in out["actions"]}["scripts/check_axioms.py"], "refuse")
            self.assertEqual(os.listdir(outside), [])
            self.assertFalse((repo / "LICENSE").exists())

    def test_invalid_values_are_usage_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            for flag, bad in (("--lean-package", "my-package"), ("--lean-toolchain", "leanprover/lean4:v4.38.0-rc1"),
                              ("--mathlib-rev", "b19a33d"), ("--paper-title", "two\nlines"),
                              ("--main-theorem", "mainTheorem"), ("--main-module", "a b"), ("--main-theorem", "A.1b"),
                              ("--paper-license", "arXiv-nonexclusive"), ("--paper-license", "LicenseRef-own"),
                              ("--paper-license", "CC-BY-4"), ("--paper-license", "None"), ("--paper-license", "MIT"),
                              ("--repository", "Example-Companion"), ("--arxiv-id", "2610.31263v2")):
                code, out = run("init", "--repo", tmp, flag, bad)
                self.assertEqual(code, 2, flag)
                self.assertEqual(out["status"], "usage_error")
            # Lean allows letters such as φ in a name.
            code, out = run("init", "--repo", tmp, "--main-theorem", "Paper.φ_main'", "--main-module", "Paper.Über")
            self.assertEqual((code, out["status"]), (0, "planned"))


class CheckTests(unittest.TestCase):
    @needs_tomllib
    def test_a_filled_template_passes_every_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run("check", "--repo", str(make_repo(tmp)))
        self.assertEqual((code, out["status"]), (0, "pass"), out)
        self.assertEqual([c["name"] for c in out["checks"]],
                         ["required_files", "other_files", "paper_files", "template_text", "places_to_fill",
                          "paper_version", "main_results", "links", "allow_non_modules", "pinned_toolchain", "libraries", "tex_filter",
                          "marks", "numbered_results", "check_inventory.py", "check_axioms.py --scan",
                          "gen_correspondence.py --check"])
        self.assertEqual({c["status"] for c in out["checks"]}, {"pass"})

    @needs_tomllib
    def test_an_unfilled_template_says_what_is_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            run("init", "--repo", str(repo), "--apply", *values_args())
            code, out = run("check", "--repo", str(repo))
            checks = checks_by_name(out)
            self.assertEqual(code, 1)
            self.assertIn("ExamplePaper needs globs", checks["check_inventory.py"]["detail"])
            self.assertEqual(checks["required_files"]["detail"], "lake-manifest.json, paper/paper.pdf, paper/paper.tex")
            self.assertIn("paper/paper.tex is missing", checks["numbered_results"]["detail"])
            (repo / "scripts/check_inventory.py").unlink()
            self.assertIn("is missing", checks_by_name(run("check", "--repo", str(repo))[1])["check_inventory.py"]["detail"])

    def test_places_left_open_are_listed(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            run("init", "--repo", str(repo), "--apply", *values_args())
            check = pc.check_places(repo)
            self.assertEqual(check.status, "fail")
            self.assertEqual({place.rpartition(":")[0] for place in check.detail.split(", ")},
                             {"README.md", "NOTICE.md", "CORRESPONDENCE.md", "CITATION.cff", "formalization.yaml",
                              "Challenge.lean", "Meta/AxiomsAudit.lean", "paper/CHANGES.md"})
            fill_places(repo)
            self.assertEqual(pc.check_places(repo), pc.Check("places_to_fill", "pass", "none left"))
            # Other text in angle brackets or double braces is the author's.
            for name, text in (("CITATION.cff", "abstract: for k <l and l> 3\n"),
                               ("README.md", "```mermaid\nflowchart\n A{{Hexagon}} --> B{{G}}\n```\nThe type is <b>.\n")):
                with open(repo / name, "a", encoding="utf-8") as handle:
                    handle.write(text)
            self.assertEqual(pc.check_places(repo).status, "pass")
            write(repo, "NOTICE.md", "one\n{{PAPER_LICENSE}}\n<!--\nfill: x -->\n")
            write(repo, "CITATION.cff", 'title: "x"\nyear: <year of version 1 of the paper, or of its publication>\n')
            write(repo, "Meta/AxiomsAudit.lean", "import ExamplePaper\n  -- fill: more\n")
            self.assertEqual(pc.check_places(repo).detail,
                             "CITATION.cff:2, Meta/AxiomsAudit.lean:2, NOTICE.md:2, NOTICE.md:3")
            # The later lines of a comment count too, and so does the N of a quoted text.
            challenge = pc.TEMPLATE_DIR / "Challenge.lean"
            last = pc.fill_text(challenge.read_text(encoding="utf-8"), {"MAIN_THEOREM": "A.b"}, False).splitlines()[-1]
            write(repo, "CITATION.cff", "")
            for name in ("CITATION.cff", "lakefile.toml", "lean-toolchain", "Meta/AxiomsAudit.lean", ".github/workflows/verify.yml"):
                # An editor that is set to another encoding writes this byte for é.
                before = (repo / name).read_bytes()
                (repo / name).write_bytes(b"# Andr\xe9\n" + before)
                self.assertIn(f"{name}:1 (not saved as UTF-8)",
                              {c.name: c.detail for c in pc.repo_checks(repo)}["places_to_fill"].split(", "))
                (repo / name).write_bytes(before)
            for name, text, place in (("Challenge.lean", f"import A\n\n{last}\n", "Challenge.lean:3"),
                                      ("README.md", "Its source is [version N](https://arxiv.org/abs/1vN) on arXiv.\n",
                                       "README.md:1"),
                                      ("paper/CHANGES.md", "# Changes in the paper\n\n## Version N\n", "paper/CHANGES.md:3"),
                                      ("paper/CHANGES.md", "## Version 2\n\nVersion 2 differs in <how\nmany> places.\n",
                                       "paper/CHANGES.md:3")):
                with self.subTest(file=name):
                    before = (repo / name).read_text(encoding="utf-8")
                    write(repo, name, text)
                    self.assertIn(place, pc.check_places(repo).detail.split(", "))
                    write(repo, name, before)
            # A statement may end in vN) without naming a version.
            write(repo, "Challenge.lean", "import A\n\ntheorem a (h : R v0 vN) : True\n")
            self.assertEqual(pc.check_places(repo).detail, "Meta/AxiomsAudit.lean:2, NOTICE.md:2, NOTICE.md:3")

    def test_a_folder_holds_only_what_the_template_and_the_paper_need(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp)
            self.assertEqual([(c.name, c.status) for c in pc.check_files(repo)],
                             [("required_files", "pass"), ("other_files", "pass"), ("paper_files", "pass")])
            kept = ["paper/figures/plot.pdf", "paper/sections/one.tex", "paper/paper.bbl", "paper/CHANGES.md",
                    "licenses/LICENSE-other-project.txt", "ExamplePaper/Deep/More.lean", "Challenge/More.lean"]
            others = ["PLAN.md", "docs/notes.md", "tests/Check.lean", "ExamplePaper/README.md", "Loose.lean",
                      "paper/LICENSE", "paper/notes.md", "paper/paper.aux", "paper/sections/one.fls",
                      ".github/workflows/other.yml", "scripts/extra.py", "Meta/More.lean", "licenses/README.md"]
            for name in (*kept, *others, ".lake/build/x.olean", "scripts/__pycache__/x.pyc"):
                write(repo, name, "x")
            self.assertEqual(pc.check_files(repo)[1:], [
                pc.Check("other_files", "fail",
                         "not in the template, the paper or a Lean library: " + ", ".join(sorted(others))),
                pc.Check("paper_files", "warn", "nothing in paper/ mentions paper/figures/plot.pdf, paper/sections/one.tex")])
            write(repo, "paper/paper.tex", TEX.replace("% lax begin", "\\input{sections/one}\n% lax begin"))
            write(repo, "paper/sections/one.tex", "\\includegraphics{figures/plot}\n")
            self.assertEqual(pc.check_files(repo)[2].status, "pass")
            # A word of the text names no file, and a file that is read and missing is one of the TeX installation at best.
            for name in ("paper/main.pdf", "paper/example.txt"):
                write(repo, name, "x")
            write(repo, "paper/sections/one.tex", "\\includegraphics{figures/plot}\\input{two}\\input{#1} % \\input{three}\n")
            self.assertEqual(pc.check_files(repo)[2], pc.Check(
                "paper_files", "warn", "nothing in paper/ mentions paper/example.txt, paper/main.pdf; paper/ lacks two, which "
                                       "the source reads; only a file of the TeX installation may be missing"))
            if shutil.which("git"):
                # With git, what .gitignore names is not published.
                git("init", "-q", cwd=repo)
                for name in ("paper/paper.log", "verification.json"):
                    write(repo, name, "x")
                self.assertEqual(pc.check_files(repo)[1].detail.partition(": ")[2], ", ".join(sorted(others)))
                self.assertIn("paper/figures/plot.pdf", pc.repository_files(repo))
                with mock.patch.object(pc.subprocess, "run", side_effect=FileNotFoundError("git")):
                    self.assertIn("paper/paper.log", pc.repository_files(repo))

    @unittest.skipUnless(shutil.which("git"), "a nested repository")
    def test_a_link_and_a_nested_repository_are_no_files_of_the_paper(self):
        for in_git in (False, True):
            with self.subTest(in_git=in_git), tempfile.TemporaryDirectory() as tmp:
                repo = make_repo(tmp)
                if in_git:
                    git("init", "-q", cwd=repo)
                (repo / "LICENSE").unlink()
                os.symlink(repo / "NOTICE.md", repo / "LICENSE")
                os.symlink(Path(tmp) / "gone", repo / "paper/notes.tex")
                others = ["LICENSE", "paper/notes.tex"]
                if in_git:
                    write(repo, "paper/old/paper.tex", "x")
                    git("init", "-q", cwd=repo / "paper/old")
                    git("add", "-A", cwd=repo / "paper/old")
                    git("commit", "-q", "-m", "x", cwd=repo / "paper/old")
                    others.append("paper/old/")
                required, other, _ = pc.check_files(repo)
                self.assertEqual(required, pc.Check("required_files", "fail", "LICENSE"))
                self.assertEqual(other.detail.partition(": ")[2], ", ".join(others))
                if in_git:
                    # Once it is added, git lists it without a slash.
                    git("-c", "advice.addEmbeddedRepo=false", "add", "-A", cwd=repo)
                    self.assertEqual(pc.check_files(repo)[1].detail.partition(": ")[2], "LICENSE, paper/notes.tex, paper/old")

    def test_the_text_of_the_template_is_the_same_in_every_repository(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp)
            self.assertEqual(pc.check_template_text(repo).status, "pass", pc.check_template_text(repo).detail)
            before = {name: (repo / name).read_text(encoding="utf-8") for name in template_names() if (repo / name).is_file()}
            for name, old, new, said in (
                    ("README.md", "The build needs Linux", "You need Linux", "Build instructions"),
                    ("README.md", "## 3. External premises and their provenance", "## 3. Premises", "## External premises"),
                    ("README.md", "| [LICENSE](LICENSE), [NOTICE.md]", "| [docs/](docs/) | Notes |\n| [LICENSE](LICENSE), [NOTICE.md]",
                     "Build, dependency and comparator configuration"),
                    ("README.md", "## 11. Licence", "## 11. Licence\n\nMore.", "Licence"),
                    ("NOTICE.md", "Each project link points to the version used here.", "", "Each project link points"),
                    ("CORRESPONDENCE.md", "except the paragraphs before the first section", "by a script", "except the"),
                    ("Challenge.lean", "The `sorry`s here are intentional.", "", "a question for the reader."),
                    ("Meta/SiteFacts.lean", "import Lean\n", "import Lean\nimport Std\n", "import Lean"),
                    (".github/workflows/verify.yml", "  workflow_dispatch:\n", "  push:\n  workflow_dispatch:\n", '"on":'),
                    ("scripts/check_axioms.py", "ALLOWED = {", "ALLOWED = {\"sorryAx\", ", "ALLOWED ="),
                    ("scripts/check_inventory.py", "def main():", "def main(quiet=False):", "def main():"),
                    ("scripts/gen_correspondence.py", "    check_quotations(statements, extra)\n", "", "check_settings("),
                    # White space has a meaning in a script, and the order has one everywhere.
                    ("scripts/check_axioms.py", "\n    scan(all_tokens=False)\n", "\n        scan(all_tokens=False)\n",
                     "unexpected axiom set"),
                    ("README.md", "The default targets of the [Lake configuration]",
                     "The project uses the [Apache License 2.0](LICENSE). The default targets of the [Lake configuration]",
                     "Citation and project metadata"),
                    (".github/workflows/verify.yml", "\n    runs-on:", "\n     runs-on:", "runs-on:"),
                    ("LICENSE", "Version 2.0, January 2004", "Version 3", "Apache License"),
                    ("formalization.yaml", 'version: "v0.4"', 'version: "v0.5"', "version:"),
                    ("README.md", "[arXiv:2610.31263](https://arxiv.org/abs/2610.31263)", "[arXiv:2610.99999](https://arxiv.org/abs/2610.99999)",
                     "arXiv:2610.31263"),
                    ("CITATION.cff", "abs/2610.31263", "abs/2610.31263v1", "https://arxiv.org/abs/2610.31263"),
                    ("CITATION.cff", "please cite it together with the paper.", "cite us.", "If you use this formalization,")):
                with self.subTest(file=name, old=old):
                    self.assertIn(old, before[name])
                    write(repo, name, before[name].replace(old, new, 1))
                    check = pc.check_template_text(repo)
                    write(repo, name, before[name])
                    self.assertEqual(check.status, "fail")
                    self.assertTrue(check.detail.startswith(f"the template's text is changed or missing at {name}: “"),
                                    check.detail)
                    self.assertIn(said, check.detail)
        self.assertEqual(pc.departure(["one two", "three", "four"], "one two x three y four"), "")
        self.assertEqual(pc.departure(["one two", "three", "four"], "one two x four y three"), "four")

    def test_what_a_repository_says_in_its_places_is_no_change_of_the_template(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp)
            readme = (repo / "README.md").read_text(encoding="utf-8")
            # An optional section moves the numbers of the later ones.
            readme = readme.replace("## 9. AI-use disclosure", "## 9. Another result\n\nMore.\n\n## 10. AI-use disclosure"
                                    ).replace("## 10. Citation", "## 11. Citation").replace("## 11. Licence", "## 12. Licence")
            write(repo, "README.md", readme)
            generator = (repo / "scripts/gen_correspondence.py").read_text(encoding="utf-8")
            write(repo, "scripts/gen_correspondence.py", generator.replace(
                "NOTES = {}", 'NOTES = {"lem:a": "Folklore."}').replace("COUNTED = True", "COUNTED = False"))
            # The index is generated, and more than one paper has a table there.
            with open(repo / "CORRESPONDENCE.md", "a", encoding="utf-8") as handle:
                handle.write("\nMore below the index.\n")
            write(repo, "lakefile.toml", "# the project's own\n")
            write(repo, "paper/CHANGES.md", (pc.TEMPLATE_DIR / "paper/CHANGES.md").read_text(encoding="utf-8").replace(
                "{{ARXIV_ID}}", VALUES["--arxiv-id"]).split("<!--")[0] + "## Version 2\n\nMore.\n")
            self.assertEqual(pc.check_template_text(repo), pc.Check(
                "template_text", "pass", "every file has the text of the template"))
            write(repo, "paper/CHANGES.md", "# Changes\n")
            self.assertIn("at paper/CHANGES.md: “# Changes in the paper", pc.check_template_text(repo).detail)
            (repo / "paper/CHANGES.md").unlink()
            # Some editors begin a file with a byte order mark.
            write(repo, "README.md", "\ufeff" + readme)
            self.assertEqual(pc.check_template_text(repo).status, "pass", pc.check_template_text(repo).detail)
        # A paper without an arXiv number has the template's text without what names an arXiv version.
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp, arxiv_id="none", paper_license="none")
            self.assertEqual(pc.check_template_text(repo).status, "pass", pc.check_template_text(repo).detail)

    def test_every_version_of_the_paper_has_its_section_and_the_texts_name_the_newest(self):
        address = "https://arxiv.org/abs/2610.31263v"

        def section(number: int, more: str = "") -> str:
            return (f"## Version {number}\n\nVersion {number} differs from [version {number - 1}]({address}{number - 1}) in one "
                    f"place.\n\n- Version {number - 1}: “a”\n- Version {number}: “b”\n{more}\n")
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp)
            self.assertEqual(pc.check_versions(repo), pc.Check("paper_version", "pass", "version 1"))
            readme, metadata = ((repo / name).read_text(encoding="utf-8") for name in ("README.md", "formalization.yaml"))
            listed = readme.replace("is compiled from it.", "is compiled from it. [CHANGES.md](paper/CHANGES.md) lists the "
                                                            "changes in each version.")
            self.assertNotEqual(listed, readme)

            def says(changes: str, version: str = "version 3 of the paper", other: str = "version 3 of the paper",
                     readme: str = listed) -> str:
                write(repo, "paper/CHANGES.md", "# Changes in the paper\n\nUp to [paper.pdf](paper.pdf).\n\n" + changes)
                write(repo, "README.md", readme.replace("version 1 of the paper", version))
                write(repo, "formalization.yaml", metadata.replace("version 1 of the paper", other))
                check = pc.check_versions(repo)
                return check.detail if check.status == "fail" else check.status
            # A further version only adds its section above the others.
            two, three = section(2), section(3) + section(2)
            self.assertEqual(says(two, "version 2 of the paper", "version 2 of the paper"), "pass")
            self.assertEqual(says(three), "pass")
            many = "".join(section(number) for number in range(12, 1, -1))
            self.assertEqual(says(many, "version\n12 of the paper", "version 12 of the paper"), "pass")
            shown = f"the version submitted to arXiv as [version 3]({address}3), except"
            self.assertEqual(says(three, shown, "version 3 on arXiv"), "pass")
            for version, other in ((shown, "version 3 of the paper"), ("version 3 of the paper", "version 3 on arXiv")):
                self.assertEqual(says(three, version, other),
                                 "only one of README.md and formalization.yaml says that arXiv has this version")
            self.assertEqual(says(three, "version 2 of the paper"),
                             "the newest section of paper/CHANGES.md is version 3, but README.md names version 2")
            self.assertEqual(says(three, "version 2 or version 3 of the paper", "newer than its copy on arXiv"),
                             "the newest section of paper/CHANGES.md is version 3, but README.md names version 2 and version 3 "
                             "and formalization.yaml names no version")
            for wrong in (f"{address}2", address[:-1], "https://arxiv.org/abs/2610.99999v3"):
                self.assertEqual(says(three, shown.replace(f"{address}3", wrong), "version 3 on arXiv"), f"the address in README.md "
                                 f"is not {address}3, with the identifier in CITATION.cff")
            # An editor may wrap a line, and may put a no-break space before a number.
            wrapped = three.replace("differs from [version 2]", "differs\nfrom [version\n2]").replace("## Version 2", "## Version\u00a02")
            self.assertEqual(says(wrapped, "version\u00a03 of the\npaper", "version\n      3 of the paper",
                                  listed.replace("is compiled from it", "is compiled\nfrom it")), "pass")
            self.assertEqual(says(three, readme=readme), "README.md does not say that paper/CHANGES.md lists the changes")
            for changes, has in ((two + section(3), "“## Version 2”, “## Version 3”"), (section(3), "“## Version 3”"),
                                 ("More.\n", "none, and a paper with only one version has no such file"),
                                 ("## Since version 2\n\n" + two, "“## Since version 2”, “## Version 2”"),
                                 ("## Version 2 (this copy)\n", "“## Version 2 (this copy)”"),
                                 (three + "## Version 1\n", "“## Version 3”, “## Version 2”, “## Version 1”"),
                                 ("<!-- fill: a section\n## Version 2 -->\n", "none, and a paper with only one version has no such file")):
                with self.subTest(changes=changes):
                    self.assertTrue(says(changes).endswith("; it has " + has), says(changes))
            # A section that was copied from the one before is about another version, and one with only a title is empty.
            for changes, said in (
                    (two.replace("## Version 2", "## Version 3") + two, "the section of version 3 does not begin with “Version 3 "
                                                                        f"differs from [version 2]({address}2)”"),
                    (three.replace(f"{address}2", f"{address}1"), "the section of version 3 does not begin with"),
                    ("## Version 3\n\n" + two, "the section of version 3 does not begin with"),
                    (three.replace("- Version 3:", "- Version 4:"), "the section of version 3 quotes version 4"),
                    (section(3, "\nSee [line 7](paper.tex#L7).") + two, "a section of paper/CHANGES.md links to paper.tex#L7, which a "
                                                                      "later version can move"),
                    (section(3, "\nSee [page 7](paper.pdf#page=7).") + two, "links to paper.pdf#page=7, which"),
                    ("## Version 20270503\n" + two, "it has “## Version 20270503”, “## Version 2”")):
                with self.subTest(changes=changes):
                    self.assertIn(said, says(changes))
            (repo / "paper/CHANGES.md").unlink()
            self.assertEqual(pc.check_versions(repo).detail, "without paper/CHANGES.md the paper has only version 1, but "
                                                             "README.md names version 3 and formalization.yaml names version 3")

    def test_the_versions_of_a_paper_that_is_not_on_arxiv_have_dates(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp, arxiv_id="none", paper_license="none")
            for name in ("README.md", "formalization.yaml"):
                text = (repo / name).read_text(encoding="utf-8")
                write(repo, name, text.replace("version 1 of the paper", "version 2 of the paper (3 May 2027)").replace(
                    "is compiled from it.", "is compiled from it. [CHANGES.md](paper/CHANGES.md) lists the changes in each version."))
            tag = "https://github.com/o/r/tree/paper-v1"
            for title, begins, said in (("Version 2 (3 May 2027)", "Version 2 differs from version 1 in one place.", "version 2"),
                                        ("Version 2 (3 May 2027)", f"Version 2 differs from [version 1]({tag}) in one place.", "version 2"),
                                        ("Version 2 (4 May 2027)", "Version 2 differs from version 1 in one place.",
                                         "formalization.yaml (3 May 2027), paper/CHANGES.md (4 May 2027)"),
                                        ("Version 2", "Version 2 differs from version 1 in one place.",
                                         "with a date because CITATION.cff has no address on arXiv; it has “## Version 2”"),
                                        ("Version 2 (3 May 2027)", "Version 2 differs from [version 1] in one place.",
                                         "does not begin with “Version 2 differs from version 1 ” or “Version 2 differs from "
                                         "[version 1](https://”"),
                                        ("Version 2 (3 May 2027)", "Version 2 has one more lemma.", "does not begin with")):
                with self.subTest(title=title, begins=begins):
                    write(repo, "paper/CHANGES.md", f"# Changes in the paper\n\n## {title}\n\n{begins}\n")
                    self.assertIn(said, pc.check_versions(repo).detail)
            (repo / "paper/CHANGES.md").unlink()
            for old, new, said in (("version 2 of the paper (3 May 2027)", "version 1 of the paper (3 May 2027)", "version 1"),
                                   (" (3 May 2027)", "", "the date of its version in each of README.md (no date), formalization.yaml "
                                                         "(3 May 2027)")):
                for name in ("README.md", "formalization.yaml")[:1 if not new else 2]:
                    write(repo, name, (repo / name).read_text(encoding="utf-8").replace(old, new))
                self.assertIn(said, pc.check_versions(repo).detail)

    def test_the_texts_name_the_main_theorems_of_the_configuration(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp)
            self.assertEqual(pc.check_main_results(repo), pc.Check("main_results", "pass", "ExamplePaper.mainTheorem"))
            for name, old, new, said in (
                    ("README.md", "| [`mainTheorem`]", "| [`other`]", "the table in Section 2 of README.md has ['other']"),
                    ("README.md", "| [`mainTheorem`]", "| `mainTheorem`", "the table in Section 2 of README.md has []"),
                    ("formalization.yaml", 'declaration: "ExamplePaper.mainTheorem"', "declaration: ExamplePaper.old",
                     "main_results in formalization.yaml has ['ExamplePaper.old']")):
                before = (repo / name).read_text(encoding="utf-8")
                self.assertIn(old, before)
                write(repo, name, before.replace(old, new))
                self.assertEqual(pc.check_main_results(repo), pc.Check(
                    "main_results", "fail", f"{said}; comparator.json has ['ExamplePaper.mainTheorem']"))
                write(repo, name, before)
            # The table may give the full name, and a name may end in a prime.
            for name, old, new in (("README.md", "[`mainTheorem`]", "[`ExamplePaper.mainTheorem'`]"),
                                   ("formalization.yaml", '"ExamplePaper.mainTheorem"', "\"ExamplePaper.mainTheorem'\""),
                                   ("comparator.json", '"ExamplePaper.mainTheorem"', "\"ExamplePaper.mainTheorem'\"")):
                write(repo, name, (repo / name).read_text(encoding="utf-8").replace(old, new))
            self.assertEqual(pc.check_main_results(repo), pc.Check("main_results", "pass", "ExamplePaper.mainTheorem'"))

    @needs_tomllib
    def test_table_can_list_separately_audited_results_after_the_compared_theorems(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp)
            path = "scripts/check_axioms.py"
            write(repo, path, (repo / path).read_text(encoding="utf-8").replace(
                "EXACT_AXIOMS = ()", 'EXACT_AXIOMS = ("ExamplePaper.bound",)'))
            text = (repo / "README.md").read_text(encoding="utf-8")
            row = "| [`bound`](ExamplePaper/Main.lean#L8) | Time bound. | None |"
            text = text.replace("Every example works. | None |", "Every example works. | None |\n" + row)
            write(repo, "README.md", text)
            self.assertEqual(pc.check_main_results(repo).status, "pass")
            for bad in (text.replace("[`bound`]", "[`bogus`]"), text.replace("[`mainTheorem`]", "[`bound`]"),
                        text.replace(row, row + "\n" + row)):
                write(repo, "README.md", bad)
                self.assertEqual(pc.check_main_results(repo).status, "fail")

    def test_links_lead_to_files_headings_and_the_lines_of_lean_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp)
            if sys.version_info < pc.build_site.SCRIPTS_PYTHON:
                # The generator needs tomllib. Supply its heading for the link test on 3.10.
                write(repo, "CORRESPONDENCE.md", "# Paper correspondence\n\n## Theorem 1.1\n")
            self.assertEqual(pc.check_links(repo).status, "pass", pc.check_links(repo).detail)
            readme = (repo / "README.md").read_text(encoding="utf-8")
            write(repo, "README.md", readme + "\n[x](https://example.org/a#b) [x](mailto:x) [x](paper/) [x](#11-licence) "
                  "[x](./paper/../LICENSE) [`ExamplePaper.mainTheorem`](ExamplePaper/Main.lean#L6) "
                  "[x](CORRESPONDENCE.md#theorem-11) [x](paper/paper.tex#L1-L3) <!-- [x](gone) -->\n\n```\n[x](gone)\n```\n"
                  "[x](/ExamplePaper/Main.lean) [x](<ExamplePaper/Main.lean> 'title') [`Main.lean`](ExamplePaper/Main.lean#L1) "
                  "[x](LICENSE \"title\") `[x](gone)` $N[v](u)$ $$N[v](u)$$ [x][own], [own][] and [OWN] - [ ] \\[sic\\]\n\n"
                  "[x](https://doi.org/10.1002/(SICI)1097-0118(199601)21:1<1::AID-JGT1>3.0.CO;2-N)\n\n"
                  "[own]: paper/paper.tex\n")
            self.assertEqual(pc.check_links(repo).status, "pass", pc.check_links(repo).detail)
            # Where a text quotes the paper, it may have brackets.
            write(repo, "paper/CHANGES.md", "Version 1: “by [12, Theorem 3], [3][4] and \\[12\\](b)”\n")
            self.assertEqual(pc.check_links(repo).status, "pass", pc.check_links(repo).detail)
            (repo / "paper/CHANGES.md").unlink()
            for link, said in (("[x](docs/notes.md)", "docs/notes.md does not exist"), ("[x](paper/#one)", "does not exist"),
                               ("[x](../repo/README.md)", "does not exist"),
                               ("[`mainTheorem`](ExamplePaper/Main.lean#L1)", "#L1 is not the line of `mainTheorem`"),
                               ("[x](ExamplePaper/Main.lean#L99)", "#L99 names no line of the file"),
                               ("[x](CORRESPONDENCE.md#theorem-9)", "#theorem-9 names no heading"),
                               ("[x](docs/notes.md 'title')", "docs/notes.md does not exist"),
                               ("[x](<docs/my notes.md>)", "docs/my notes.md does not exist"),
                               ("[x](docs/a_(b).md)", "docs/a_(b).md does not exist"),
                               ("[x][y]\n\n[y]: docs/notes.md", "docs/notes.md does not exist"),
                               ("[x](my notes.md)", "README.md: [x](my notes.md) is no link for a reader"),
                               ("[x][nowhere]", "README.md: [x][nowhere] is no link for a reader"),
                               ("uses [other-library] here", "README.md: [other-library] is no link for a reader"),
                               ("[x](#12-licence)", "README.md: #12-licence names no heading")):
                with self.subTest(link=link):
                    write(repo, "README.md", f"{readme}\n{link}\n")
                    check = pc.check_links(repo)
                    self.assertEqual(check.status, "fail")
                    self.assertIn(said, check.detail)

    def test_equal_headings_get_the_numbers_of_github(self):
        self.assertEqual(pc.heading_anchors("# The `T` (x)\n## A\n## A\n### A\n## [A](b.md)\n"), {"the-t-x", "a", "a-1", "a-2", "a-3"})

    def test_marks_that_the_website_cannot_place_are_reported(self):
        inside = "works:\n\\[\n% lax begin ExamplePaper.Works\nx\n% lax end\n\\]"
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp)
            self.assertEqual(pc.check_marks(repo).status, "pass")
            write(repo, "paper/paper.tex", TEX.replace("works.", inside))
            self.assertEqual(pc.check_marks(repo).status, "fail")
            self.assertIn("paper/paper.tex:", pc.check_marks(repo).detail)
            for old, new in (("\\documentclass{", "\\documentclass[10pt, twocolumn]{"), ("\\section{", "\\twocolumn\n\\section{")):
                write(repo, "paper/paper.tex", TEX.replace(old, new))
                self.assertEqual(pc.check_marks(repo), pc.Check(
                    "marks", "warn", "no website can be built for a layout of two columns"))
            write(repo, "paper/paper.tex", TEX.replace("\\section{", "% \\twocolumn\n\\section{"))
            self.assertEqual(pc.check_marks(repo).status, "pass")

    def test_only_a_release_of_lean_is_pinned(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp)
            for toolchain, status in (("leanprover/lean4:v4.37.0", "pass"), ("leanprover/lean4:v4.38.0-rc1", "fail"),
                                      ("leanprover/lean4:nightly", "fail")):
                write(repo, "lean-toolchain", f"{toolchain}\n")
                self.assertEqual({c.name: c for c in pc.repo_checks(repo)}["pinned_toolchain"],
                                 pc.Check("pinned_toolchain", status, toolchain))

    def test_the_audit_and_verify_name_every_default_library(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp)
            self.assertEqual(pc.check_libraries(repo), pc.Check("libraries", "pass", "ExamplePaper"))
            for name, old, new in (("lakefile.toml", '["ExamplePaper"]', "[\"ExamplePaper\", 'Second'] # and \"Third\""),
                                   ("Meta/AxiomsAudit.lean", "import ExamplePaper\n", "import ExamplePaper.Main\n")):
                content = (repo / name).read_text(encoding="utf-8")
                self.assertIn(old, content)
                write(repo, name, content.replace(old, new))
            self.assertEqual(pc.check_libraries(repo), pc.Check("libraries", "fail", (
                "Meta/AxiomsAudit.lean does not name Second; the facts step of verify.yml does not name Second")))
            verify = (repo / ".github/workflows/verify.yml").read_text(encoding="utf-8")
            write(repo, ".github/workflows/verify.yml",
                  verify.replace("            ExamplePaper -- >", "            ExamplePaper \\\n            Second -- >"))
            self.assertEqual(pc.check_libraries(repo).detail, "Meta/AxiomsAudit.lean does not name Second")
            # A longer name is another library.
            audit = (repo / "Meta/AxiomsAudit.lean").read_text(encoding="utf-8")
            write(repo, "Meta/AxiomsAudit.lean", "import SecondPart\n" + audit)
            self.assertEqual(pc.check_libraries(repo).detail, "Meta/AxiomsAudit.lean does not name Second")
            write(repo, "lakefile.toml", 'name = "ExamplePaper"\n')
            self.assertEqual(pc.check_libraries(repo).detail, "lakefile.toml has no defaultTargets")

    def test_tex_refusals_come_from_the_lax_filter(self):
        for tex, reason in ((TEX.replace("% lax end\n", ""), "tex-unbalanced-lax-marker"),
                            (TEX.replace("Every", r"\iffalse Every"), "tex-command-needs-review")):
            with tempfile.TemporaryDirectory() as tmp:
                code, out = run("check", "--repo", str(make_repo(tmp, tex)))
                self.assertEqual(code, 1)
                self.assertIn(reason, checks_by_name(out)["tex_filter"]["detail"])

    def test_every_refusal_is_listed_with_its_line(self):
        tex_filter = pc.load_tex_filter()
        text = ("\\documentclass{article}\n\\newif\\ifdraft\n\\begin{document}\n% Copyright 2026 Someone\n"
                "Text with \\todo{fix}.\n% lax begin A\nx\n% lax end\n% lax end\n\\verb\n"
                "\\begin{verbatim}\n\\if\n\\end{verbatim}\n\\end{document}\n")
        self.assertEqual(pc.build_site.tex_refusals(tex_filter, text), ([
            (2, "tex-command-needs-review"), (4, "tex-license-comment-needs-review"),
            (5, "tex-command-needs-review"), (9, "tex-unbalanced-lax-marker"), (10, "tex-invalid-verbatim")], True))
        self.assertEqual(pc.build_site.tex_refusals(tex_filter, "% lax begin A\nx\n"), ([(None, "tex-unbalanced-lax-marker")], True))
        self.assertEqual(pc.build_site.tex_refusals(tex_filter, "a\nb ^^M c\n\\if x\n"),
                         ([(2, "tex-unsupported-token-encoding"), (3, "tex-command-needs-review")], True))
        self.assertEqual(pc.build_site.tex_refusals(tex_filter, TEX), ([], True))
        self.assertEqual(pc.tex_refusal_lines(tex_filter, "a.tex", "\\fi\n% lax begin A\n"),
                         ["a.tex:1: tex-command-needs-review", "a.tex: end of file: tex-unbalanced-lax-marker"])
        tex = TEX.replace("Every", "\\iffalse Every").replace("\\end{document}", "% licensed under MIT\n\\end{document}")
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run("check", "--repo", str(make_repo(tmp, tex)))
        self.assertEqual(code, 1)
        self.assertEqual(checks_by_name(out)["tex_filter"]["detail"],
                         "paper.tex:7: tex-command-needs-review; paper.tex:9: tex-license-comment-needs-review")

    def test_the_title_the_number_and_the_authors_of_the_paper_come_from_citation_cff(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            write(repo, "CITATION.cff",
                  'cff-version: 1.2.0\ntitle: "Lean formalization of T"\nauthors:\n  - family-names: "Author"\n'
                  '    given-names: "A."\n# a comment\n  - family-names: Second\npreferred-citation:\n  type: article\n'
                  '  title: "T with \\"quotes\\" and é"\n  authors:\n    - family-names: "Paper"\n      given-names: "P."\n'
                  '    # a comment\n    - family-names: Third\n  url: "https://arxiv.org/abs/2610.31263"\n'
                  '  editors:\n    - family-names: "Editor"\nkeywords: []\n')
            self.assertEqual(pc.build_site.paper_authors(repo), "P. Paper, Third")
            self.assertEqual(pc.paper_identity(repo), ('T with "quotes" and é', "2610.31263"))
            cited = (repo / "CITATION.cff").read_text(encoding="utf-8")
            write(repo, "CITATION.cff", cited.replace(" and é", "\n    and é").replace("2610.31263", "math/0309285"))
            self.assertEqual(pc.paper_identity(repo), ('T with "quotes" and é', "math/0309285"))
            write(repo, "CITATION.cff", "authors: [{given-names: \"A.\", family-names: \"Author\"}]\n"
                                        "preferred-citation:\n  authors: [{given-names: \"B.\", family-names: \"Flow\"}]\n"
                                        "  title: 'It''s one'\n")
            self.assertEqual(pc.build_site.paper_authors(repo), "B. Flow")
            self.assertEqual(pc.paper_identity(repo), ("It's one", ""))
            write(repo, "CITATION.cff", 'title: "No paper"\nauthors:\n  - family-names: "Author"\n')
            self.assertEqual(pc.build_site.paper_authors(repo), "")
            self.assertEqual(pc.paper_identity(repo), ("", ""))

    def test_missing_lax_filter_is_not_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp)
            saved = pc.LAX_TEX_FILTER
            pc.LAX_TEX_FILTER = Path(tmp) / "absent.py"
            try:
                checks = [pc.check_tex(repo / "paper"), pc.check_results(repo)]
            finally:
                pc.LAX_TEX_FILTER = saved
            self.assertEqual([check.status for check in checks], ["not_run", "not_run"])

    def test_numbered_results_are_read_as_the_website_reads_them(self):
        lemma = "\\begin{theorem}Unlabelled.\\end{theorem}\n\\end{document}"
        twice = "\\begin{theorem}\\label{thm:main}Twice.\\end{theorem}\n\\end{document}"
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp)
            self.assertEqual(pc.check_results(repo), pc.Check("numbered_results", "pass", "1 numbered results"))
            write(repo, "paper/paper.tex", TEX.replace("\\end{document}", lemma))
            self.assertEqual(pc.check_results(repo), pc.Check(
                "numbered_results", "warn", "2 numbered results; paper.tex:9: a theorem without \\label"))
            write(repo, "paper/paper.tex", TEX.replace("\\end{document}", twice))
            self.assertEqual(pc.check_results(repo).status, "fail")
            self.assertIn("label thm:main is used twice", pc.check_results(repo).detail)

    @unittest.skipIf(sys.version_info >= pc.build_site.SCRIPTS_PYTHON, "this Python runs the scripts")
    def test_an_old_python_reports_the_scripts_as_not_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run("check", "--repo", str(make_repo(tmp)))
        self.assertEqual((code, out["status"]), (0, "incomplete"), out)
        self.assertIn("need Python 3.11", checks_by_name(out)["check_inventory.py"]["detail"])

    @needs_tomllib
    def test_ready_leaves_to_a_person_what_no_script_can_judge(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run("ready", "--repo", str(make_repo(tmp)))
            self.assertEqual((code, out["status"]), (1, "not_ready"))
            self.assertEqual(checks_by_name(out)["check"]["status"], "pass")
            self.assertEqual([c["name"] for c in out["checks"]], ["check", *pc.BY_HAND])
            self.assertTrue(all(c["status"] == "not_run" and c["detail"].startswith("look by hand: ")
                                for c in out["checks"][1:]))
            (Path(tmp) / "repo/LICENSE").unlink()
            code, out = run("ready", "--repo", str(Path(tmp) / "repo"))
            self.assertEqual((code, checks_by_name(out)["check"]["status"]), (1, "fail"))

    def test_preview_refuses_bad_arguments_before_building(self):
        with tempfile.TemporaryDirectory() as tmp:
            common = ["--results", tmp, "--node-modules", tmp]
            code, out = run("preview", "--repo", str(Path(tmp) / "absent"), "--out", str(Path(tmp) / "o"), *common)
            self.assertEqual((code, out["status"]), (2, "usage_error"))
            code, out = run("preview", "--repo", tmp, "--out", tmp, *common)
            self.assertEqual((code, out["status"]), (2, "usage_error"))
            self.assertIn("exists", out["checks"][0]["detail"])
            code, out = run("preview", "--repo", tmp, "--out", str(Path(tmp) / "o"), "--results",
                            str(Path(tmp) / "none"), "--node-modules", tmp)
            self.assertEqual((code, out["status"]), (2, "usage_error"))
            self.assertIn("give the files that the Verify workflow saved", out["checks"][0]["detail"])
            self.assertFalse((Path(tmp) / "o").exists())

    def test_missing_repository_is_a_usage_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            for command in ("check", "ready"):
                code, out = run(command, "--repo", str(Path(tmp) / "absent"))
                self.assertEqual((code, out["status"]), (2, "usage_error"))


def statement(kind: str, label: str) -> str:
    return f"\\begin{{{kind}}}\\label{{{label}}}\nText.\n\\end{{{kind}}}\n"


@needs_tomllib
class ScriptTests(unittest.TestCase):
    """The template's own checks, which need no Lean: what they accept and what they must refuse."""

    def changed(self, repo: Path, name: str, old: str, new: str):
        """Change one file; the result undoes it."""
        text = (repo / name).read_text(encoding="utf-8")
        self.assertIn(old, text, name)
        write(repo, name, text.replace(old, new, 1))
        return lambda: write(repo, name, text)

    def test_each_script_refuses_what_it_is_for(self):
        cases = [
            ("check_axioms.py", ["--scan"], "ExamplePaper/Main.lean", "fun _ => trivial", "sorry", "forbidden token sorry"),
            ("check_axioms.py", ["--scan"], "ExamplePaper/Main.lean", "end ExamplePaper",
             "#print axioms mainTheorem\nend ExamplePaper", "put #print axioms only"),
            ("check_axioms.py", ["--scan"], "ExamplePaper/Defs.lean", "/-- An example", "axiom bad : False\n/-- An example",
             "forbidden token axiom"),
            ("check_axioms.py", ["--scan"], "ExamplePaper/Main.lean", "fun _ => trivial", "by native_decide",
             "forbidden token native_decide"),
            ("check_axioms.py", ["--scan"], "Challenge.lean", "by\n  sorry", "fun _ => trivial", "single `by sorry` proof"),
            ("check_axioms.py", ["--scan"], "Challenge.lean", "theorem mainTheorem", "theorem other", "expected the public theorems"),
            ("check_axioms.py", ["--scan"], "Challenge.lean", "import Challenge.Defs\n", "import Challenge.Defs\n#eval 1\n",
             "unexpected command"),
            ("check_axioms.py", ["--scan"], "comparator.json", '"propext",\n', "", "three standard axioms"),
            ("check_axioms.py", ["--scan"], "Meta/AxiomsAudit.lean", "#print axioms ExamplePaper.mainTheorem", "",
             "missing ExamplePaper.mainTheorem"),
            ("check_axioms.py", ["--scan"], "paper/paper.tex", "ExamplePaper.mainTheorem", "ExamplePaper.Works",
             "no mark names the main theorems ExamplePaper.mainTheorem"),
            ("check_axioms.py", ["--scan"], "comparator.json", '"ExamplePaper.Main"', '"ExamplePaper"',
             "ExamplePaper.lean does not itself declare ExamplePaper.mainTheorem"),
            ("check_inventory.py", [], "ExamplePaper.lean", "import ExamplePaper.Main\n", "", "Unreached Lean files"),
            ("check_inventory.py", [], "lakefile.toml", 'name = "Challenge"', 'name = "Challenge"\nsrcDir = "bad"',
             "unsupported srcDir or roots"),
            ("check_inventory.py", [], "lakefile.toml", 'name = "Challenge"', 'name = "Challenge"\nroots = ["Foo"]',
             "unsupported srcDir or roots"),
            # lake check does not see a module that only the audit imports.
            ("check_inventory.py", [], "ExamplePaper.lean", "import ExamplePaper.Main\n", "import ExamplePaper.Defs\n",
             f"Unreached Lean files: {Path('ExamplePaper/Main.lean')}"),
            ("check_inventory.py", [], "Challenge/Defs.lean", "import Mathlib\n", "import ExamplePaper.Defs\n", "forbidden import"),
            ("check_inventory.py", [], "ExamplePaper/Main.lean", "import ExamplePaper.Defs\n",
             "import ExamplePaper.Defs\nimport Challenge.Defs\n", "across the challenge boundary"),
            ("check_inventory.py", [], "lakefile.toml", 'defaultTargets = ["ExamplePaper"]', 'defaultTargets = ["Meta"]',
             "defaultTargets must be"),
            ("gen_correspondence.py", ["--check"], "paper/paper.tex", "ExamplePaper.mainTheorem", "ExamplePaper.absent",
             "not declared in the libraries"),
            ("gen_correspondence.py", ["--check"], "paper/paper.tex", "\\label{thm:main}", "\\label{thm:new}", "the list has"),
            ("gen_correspondence.py", ["--check"], "ExamplePaper/Main.lean", "namespace ExamplePaper\n", "\nnamespace ExamplePaper\n",
             "CORRESPONDENCE.md is stale"),
            ("gen_correspondence.py", ["--check"], "paper/paper.tex", "Every example works.", "Some example works.",
             "the docstring does not quote thm:main as paper/paper.tex, lines 7–7, has it now"),
            ("gen_correspondence.py", ["--check"], "paper/paper.tex", "\\begin{document}\n",
             "\\newtheorem{claim}{Claim}\n\\begin{document}\n\\begin{claim}No label.\\end{claim}\n",
             "the numbered environment claim is not in KINDS"),
            ("gen_correspondence.py", ["--check"], "paper/paper.tex", "% lax end\n", "% lax ends\n", "cannot read this mark"),
            ("gen_correspondence.py", ["--check"], "scripts/gen_correspondence.py", 'HYPOTHESES = {"thm:main": "None"',
             'HYPOTHESES = {"thm:main": "None", "thm:gone": "A result"',
             "HYPOTHESES and NOTES name labels of no numbered statement: thm:gone"),
            ("gen_correspondence.py", ["--check"], "scripts/gen_correspondence.py", '"thm:main": "None"', "",
             "HYPOTHESES needs an entry for the main result thm:main"),
            ("gen_correspondence.py", ["--check"], "scripts/gen_correspondence.py", "NOTES = {}",
             'NOTES = {"thm:main": "The order |G| counts."}', "a | ends a cell of the table"),
            ("gen_correspondence.py", ["--check"], "scripts/gen_correspondence.py", "NOTES = {}",
             'NOTES = {"thm:main": "Two\\nlines."}', "a line break ends the row of the table"),
            *(("gen_correspondence.py", ["--check"], "scripts/gen_correspondence.py", f"{name} = {{}}",
               f'{name} = {{"ExamplePaper.Works": "The order |G| counts."}}', message)
              # An entry of BEYOND must be a main theorem without a mark, which is checked first.
              for name, message in (("PASSAGES", "a | ends a cell of the table"), ("BEYOND", "BEYOND names what the paper marks"))),
            ("gen_correspondence.py", ["--check"], "paper/paper.tex", "\\begin{document}\n", "\\begin{document}\n\\subfile{paper}\n",
             "paper/paper.tex:5: the script follows \\input and \\include, not \\subfile{paper}"),
            ("gen_correspondence.py", ["--check"], "paper/paper.tex", "\\begin{document}\n",
             "\\begin{document}\n\\begin{restatable*}{theorem}{more}\\label{thm:more}Text.\\end{restatable*}\n",
             "the script reads restatable, not restatable*"),
            ("gen_correspondence.py", ["--check"], "scripts/gen_correspondence.py", "BEYOND = {}",
             'BEYOND = {"ExamplePaper.mainTheorem": "A result"}', "BEYOND names what the paper marks"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp)
            write(repo, "Meta/AxiomsAudit.lean", "import ExamplePaper.Main\n"
                  + (repo / "Meta/AxiomsAudit.lean").read_text(encoding="utf-8"))
            for name, options, file, old, new, message in cases:
                with self.subTest(script=name, message=message):
                    self.assertEqual(script(repo, name, *options)[0], 0)
                    restore = self.changed(repo, file, old, new)
                    code, said = script(repo, name, *options)
                    restore()
                    self.assertNotEqual(code, 0, said)
                    self.assertIn(message, said)

    def test_all_public_audit_is_distinct_from_the_site_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp)
            path = repo / "ExamplePaper/Main.lean"
            path.write_text(path.read_text(encoding="utf-8") +
                            "\ntheorem extra : True := trivial\nprivate theorem hidden : True := trivial\n",
                            encoding="utf-8")
            self.assertEqual(script(repo, "check_axioms.py", "--scan")[0], 0)
            self.changed(repo, "scripts/check_axioms.py", 'AUDIT_MODE = "marked"', 'AUDIT_MODE = "all_public"')
            self.assertIn("missing extra", script(repo, "check_axioms.py", "--scan")[1])
            self.changed(repo, "paper/paper.tex", "\\end{document}",
                         "% lax begin ExamplePaper.Works\nExample.\n% lax end\n\\end{document}")
            self.assertEqual(script(repo, "check_axioms.py", "--write-audit")[0], 0)
            audit = (repo / "Meta/AxiomsAudit.lean").read_text(encoding="utf-8")
            self.assertIn("#print axioms extra", audit)
            self.assertIn("#print axioms ExamplePaper.Works", audit)
            self.assertNotIn("hidden", audit)
            self.assertNotIn("extra", script(repo, "gen_correspondence.py", "--names")[1])
            self.assertEqual(script(repo, "check_axioms.py", "--scan")[0], 0)
            self.changed(repo, "scripts/check_axioms.py", "EXACT_AXIOMS = ()", 'EXACT_AXIOMS = ("extra",)')
            log = ("'ExamplePaper.mainTheorem' depends on axioms: [propext, Quot.sound, Classical.choice]\n"
                   "'ExamplePaper.Works' does not depend on any axioms\n'extra' does not depend on any axioms\n")
            self.assertIn("extra: unexpected axiom set", script(repo, "check_axioms.py", stdin=log)[1])

    def test_restricted_scan_does_not_run_on_site_facts(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp)
            self.changed(repo, "scripts/check_axioms.py", "STRICT_SCAN = False", "STRICT_SCAN = True")
            code, said = script(repo, "check_axioms.py", "--scan")
            self.assertEqual(code, 0, said)
            self.changed(repo, "ExamplePaper/Defs.lean", "def Works", "#eval 1\ndef Works")
            self.assertIn("Restricted source check failed", script(repo, "check_axioms.py", "--scan")[1])

    def test_field_table_checks_source_statement_proof_and_label(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp)
            tex = TEX.replace(r"\section{Results}", r"\section{Results}\label{sec:all}")
            write(repo, "paper/paper.tex", tex)
            path = "ExamplePaper/Main.lean"
            self.changed(repo, path, "end ExamplePaper",
                         "/-- Theorem 1.1 (thm:main), line 7. -/\ndef Fact : Prop := True\n"
                         "theorem ok : Fact := trivial\nstructure Claims : Prop where\n  one : Fact\n"
                         "theorem claims : Claims where\n  one := ok\nend ExamplePaper")
            gen = "scripts/gen_correspondence.py"
            self.changed(repo, gen, "FIELD_GROUPS = ()",
                         'FIELD_GROUPS = [("ExamplePaper/Main.lean", "Claims", "claims")]')
            self.changed(repo, gen, 'FIELD_PREFIX = ""', 'FIELD_PREFIX = "ExamplePaper."')
            self.changed(repo, gen, 'FIELD_SHA256 = ""', f'FIELD_SHA256 = "{hashlib.sha256(tex.encode()).hexdigest()}"')
            self.changed(repo, gen, "FIELD_LABELS = {}",
                         'FIELD_LABELS = {"sec:all": ("section", "1"), "thm:main": ("theorem", "1.1")}')
            doc = "CORRESPONDENCE.md"
            row = "| Theorem 1.1 (`thm:main`) | [7](paper/paper.tex#L7) | [`Fact`](x) | — | A fact. |"
            write(repo, doc, (repo / doc).read_text(encoding="utf-8") +
                  "\n<!-- field index: begin -->\n" + row + "\n<!-- field index: end -->\n")
            code, said = script(repo, "gen_correspondence.py")
            self.assertEqual(code, 0, said)
            self.assertIn("[`ok`](ExamplePaper/Main.lean#L10)", (repo / doc).read_text(encoding="utf-8"))
            self.assertEqual(script(repo, "gen_correspondence.py", "--check")[0], 0)
            for file, old, new, error in [
                (path, "one := ok", "wrong := ok", "fields of claims"),
                (path, "one := ok", "one := Fact", "not a theorem"),
                (doc, "[`Fact`]", "[`Removed`]", "Field index: missing"),
                (doc, "[7](paper/paper.tex", "[8](paper/paper.tex", "line 8"),
                ("paper/paper.tex", "Results}", "Claims}", "paper.tex changed"),
                (gen, '("section", "1")', '("section", "2")', "FIELD_LABELS"),
            ]:
                with self.subTest(file=file, old=old):
                    undo = self.changed(repo, file, old, new)
                    code, said = script(repo, "gen_correspondence.py", "--check")
                    self.assertNotEqual(code, 0)
                    self.assertIn(error, said)
                    undo()

    def test_the_audit_reads_wrapped_results_and_refuses_bad_ones(self):
        name = "ExamplePaper.mainTheorem"
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp)
            full = f"info: M.lean:1:0: '{name}' depends on axioms: [propext, Classical.choice, Quot.sound]\n"
            for text in (full, full.replace(", ", ",\n ") + "Build completed\n"):
                self.assertEqual(script(repo, "check_axioms.py", stdin=text)[0], 0, text)
            for text, message in ((f"'{name}' depends on axioms: [propext, sorryAx]\n", "unexpected axiom set"),
                                  (f"'{name}' depends on axioms: [propext, Quot.sound]\n", "unexpected axiom set"),
                                  (f"'{name}' does not depend on any axioms\n", "unexpected axiom set"),
                                  (f"'{name}' depends on axioms: [propext,\n", "cannot read 1 of the 1"),
                                  ("", f"missing {name}"),
                                  (full * 2, f"duplicate {name}")):
                code, said = script(repo, "check_axioms.py", stdin=text)
                self.assertNotEqual(code, 0, text)
                self.assertIn(message, said)
            # The audit covers every marked name. Only a main theorem must use exactly the three axioms.
            self.changed(repo, "paper/paper.tex", "% lax begin", "% lax begin ExamplePaper.Works\n% lax end\n% lax begin")
            self.assertIn("missing ExamplePaper.Works", script(repo, "check_axioms.py", stdin=full)[1])
            self.changed(repo, "Meta/AxiomsAudit.lean", f"#print axioms {name}",
                         f"#print axioms ExamplePaper.Works\n#print axioms {name}")
            for text in ("does not depend on any axioms\n", "depends on axioms: [propext]\n"):
                self.assertEqual(script(repo, "check_axioms.py", stdin=f"{full}'ExamplePaper.Works' {text}"),
                                 (0, "Axioms OK: 2/2 unique results, 1 main results exact, 1 subsets.\n"))
            self.assertIn("unexpected axiom set", script(
                repo, "check_axioms.py", stdin=f"{full}'ExamplePaper.Works' depends on axioms: [sorryAx]\n")[1])

    def test_the_index_follows_inputs_restatements_and_notes(self):
        tex = TEX.replace("\\begin{document}", "\\newtheorem{lemma}[theorem]{Lemma}\\begin{document}").replace(
            "% lax begin", "\\input{more}\n% lax begin").replace(
            "\\begin{theorem}\\label{thm:main}Every example works.\\end{theorem}",
            "\\begin{restatable}[Main]{theorem}{mainthm}\\label{thm:main}\nEvery example works.\n\\end{restatable}").replace(
            "\\end{document}", "% lax begin ExamplePaper.Works\nAn example works.\n% lax end\n\\end{document}")
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp)
            write(repo, "paper/paper.tex", tex)
            write(repo, "paper/more.tex", "\\begin{lemma}\\label{lem:a}Text. % \\end{lemma}\n\\end{lemma}\n")

            def refused(message: str) -> None:
                code, said = script(repo, "gen_correspondence.py")
                self.assertEqual(code, 1)
                self.assertIn(message, said)

            refused("the paper has ['lemma', '1.1', 'lem:a'], the list has ['theorem', '1.1', 'thm:main', 'page 1']")
            write(repo, "scripts/expected_paper_labels.tsv", "lemma\t1.1\tlem:a\tpage 1\n")
            refused("expected_paper_labels.tsv:2: the list ends before these statements; compare each number with the "
                    "PDF, and give the page:\ntheorem\t1.2\tthm:main\tpage N\n")
            write(repo, "scripts/expected_paper_labels.tsv", "lemma\t1.1\tlem:a\tpage 1\ntheorem\t1.2\tthm:main\tpage 2\n")
            refused("these statements have neither a mark nor a note in NOTES: lem:a")
            self.changed(repo, "scripts/gen_correspondence.py", "NOTES = {}", 'NOTES = {"lem:a": "See `ExamplePaper.gone`."}')
            refused("PASSAGES must name the first Lean name of each marked passage outside the numbered statements, and "
                    "no other: ExamplePaper.Works")
            self.changed(repo, "scripts/gen_correspondence.py", "PASSAGES = {}",
                         'PASSAGES = {"ExamplePaper.Works": "What an example is"}')
            refused("the note for lem:a names ExamplePaper.gone, which the libraries do not declare")
            self.changed(repo, "scripts/gen_correspondence.py", "See `ExamplePaper.gone`.", "Folklore.")
            self.changed(repo, "scripts/gen_correspondence.py", '"thm:main": "None"', '"thm:main": "A result"')
            self.assertEqual(script(repo, "gen_correspondence.py"), (
                0, "Generated the index of CORRESPONDENCE.md (2 statements, 1 of them without a mark, 2 declarations).\n"))
            index = (repo / "CORRESPONDENCE.md").read_text(encoding="utf-8")
            main, defs = "ExamplePaper/Main.lean", "ExamplePaper/Defs.lean"
            for part in (
                    "The paper has 2 numbered statements. Lean declarations are marked at 1 of them, and a note says why "
                    "the other one has none.\n",
                    "| Lemma 1.1 | `lem:a` | page 1 | [more.tex, 1–2](paper/more.tex#L1-L2) | [Text](#lemma-11) | — | — "
                    "| — | Folklore. |\n",
                    f"| Theorem 1.2 | `thm:main` | page 2 | [8–10](paper/paper.tex#L8-L10) | [Text](#theorem-12) | "
                    f"[`ExamplePaper.mainTheorem`]({main}#L6) | [{main}]({main}) | A result | — |\n",
                    f"| What an example is | [12–14](paper/paper.tex#L12-L14) | [`ExamplePaper.Works`]({defs}#L4) | "
                    f"[{defs}]({defs}) |\n",
                    "### Lemma 1.1\n\n```tex\nText.\n```\n", "### Theorem 1.2\n\n```tex\nEvery example works.\n```\n"):
                self.assertIn(part, index)
            self.assertIn(DIFFERENCES, index, "the paragraphs above the index stay")
            self.assertEqual(script(repo, "gen_correspondence.py", "--names"),
                             (0, "ExamplePaper.Works\nExamplePaper.mainTheorem\n"))
            self.changed(repo, "scripts/expected_paper_labels.tsv", "lem:a\tpage 1", "lem:a\tpage 3")
            refused("expected_paper_labels.tsv:2: thm:main on page 2 follows page 3")

    def test_each_mark_and_label_belongs_to_the_statement_around_it(self):
        tex = TEX.replace(
            "\\newtheorem{theorem}{Theorem}[section]", "\\newtheorem{thm}{Main Theorem}[section]").replace(
            "\\begin{theorem}\\label{thm:main}Every example works.\\end{theorem}",
            "% lax begin ExamplePaper.Outer\n\\begin{thm}\\label[theorem]{thm:main}\nEvery example works.\n"
            "% lax begin ExamplePaper.Works\n\\begin{equation}\\label{eq:x}x\\end{equation}\n% lax end\n\\end{thm}\n% lax end")
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp)
            write(repo, "paper/paper.tex", tex)
            with open(repo / "ExamplePaper/Defs.lean", "a", encoding="utf-8") as handle:
                handle.write("\ntheorem ExamplePaper.Outer : True := trivial\n")
            self.changed(repo, "scripts/gen_correspondence.py", 'KINDS = ("theorem", ', 'KINDS = ("thm", ')
            write(repo, "scripts/expected_paper_labels.tsv", "thm\t1.1\tthm:main\tpage 1\n")
            self.changed(repo, "Challenge.lean", "works.” -/", "works.\n\\begin{equation}\\label{eq:x}x\\end{equation}” -/")
            code, said = script(repo, "gen_correspondence.py")
            self.assertEqual(code, 0, said)
            index = (repo / "CORRESPONDENCE.md").read_text(encoding="utf-8")
            row = next(line for line in index.splitlines() if "`thm:main`" in line)
            # The heading is the word that the paper prints.
            self.assertTrue(row.startswith("| Main Theorem 1.1 | `thm:main` | page 1 | [8–13](paper/paper.tex#L8-L13) | "
                                           "[Text](#main-theorem-11) | "), row)
            self.assertEqual(re.findall(r"\[`(\w+\.\w+)`\]", row),
                             ["ExamplePaper.mainTheorem", "ExamplePaper.Outer", "ExamplePaper.Works"])
            code = ("import sys; sys.path.insert(0, 'scripts'); import gen_correspondence as g; "
                    "print([(p.name, p.first, p.last) for p in g.read_paper()[1]])")
            proc = subprocess.run([sys.executable, "-B", "-c", code], cwd=repo, capture_output=True, text=True,
                                  encoding="utf-8", timeout=60, check=True)
            self.assertEqual(proc.stdout.strip(), "[('ExamplePaper.mainTheorem', 6, 15), ('ExamplePaper.Outer', 7, 14), "
                                                  "('ExamplePaper.Works', 10, 12)]")

    def test_a_main_result_may_stand_outside_the_numbered_statements_or_beyond_the_paper(self):
        note, bound = "ExamplePaper.note", "ExamplePaper.bound"
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp)
            for name, statement_of in (("ExamplePaper/Main.lean", " := trivial"), ("Challenge.lean", " := by\n  sorry")):
                self.changed(repo, name, "end ExamplePaper\n", "".join(
                    f"/-- {doc} -/\ntheorem {theorem} : True{statement_of}\n\n" for theorem, doc in
                    (("note", "The footnote says “examples are easy”."), ("bound", "A bound."))) + "end ExamplePaper\n")
            self.changed(repo, "comparator.json", '"ExamplePaper.mainTheorem"',
                         f'"ExamplePaper.mainTheorem",\n    "{note}",\n    "{bound}"')

            def refused(message: str) -> None:
                code, said = script(repo, "gen_correspondence.py")
                self.assertEqual(code, 1, said)
                self.assertIn(message, said)

            refused(f"the paper has no mark for {note}; when it is no result of the paper, say in BEYOND")
            self.changed(repo, "paper/paper.tex", "\\end{document}",
                         f"% lax begin {note}\nHere, examples are hard.\n% lax end\n\\end{{document}}")
            self.changed(repo, "scripts/gen_correspondence.py", "PASSAGES = {}", f'PASSAGES = {{"{note}": "The footnote"}}')
            refused("the docstring quotes no words of paper/paper.tex, lines 9–11, in “…”")
            self.changed(repo, "paper/paper.tex", "examples are hard", "examples are\neasy")
            refused(f"HYPOTHESES needs an entry for the main result {note}")
            self.changed(repo, "scripts/gen_correspondence.py", '"thm:main": "None"',
                         f'"thm:main": "None", "{note}": "None", "{bound}": "A conjecture"')
            refused(f"the paper has no mark for {bound}")
            self.changed(repo, "scripts/gen_correspondence.py", "BEYOND = {}", f'BEYOND = {{"{bound}": "A better bound"}}')
            code, said = script(repo, "gen_correspondence.py")
            self.assertEqual(code, 0, said)
            index = (repo / "CORRESPONDENCE.md").read_text(encoding="utf-8")
            for part in ("| Passage | Lines | Lean names | Files | External hypotheses |\n",
                         f"| The footnote | [9–12](paper/paper.tex#L9-L12) | [`{note}`](ExamplePaper/Main.lean#L9) | "
                         "[ExamplePaper/Main.lean](ExamplePaper/Main.lean) | None |\n",
                         "## Results beyond the paper\n", f"| A better bound | [`{bound}`](ExamplePaper/Main.lean#L12) | "
                         "[ExamplePaper/Main.lean](ExamplePaper/Main.lean) | A conjecture |\n"):
                self.assertIn(part, index)
            # The audit covers them as well.
            self.assertEqual(script(repo, "gen_correspondence.py", "--names"),
                             (0, f"{bound}\nExamplePaper.mainTheorem\n{note}\n"))

    def numbers(self, repo: Path, preamble: str, body: str) -> str:
        """What the script counts for a paper, as "label=number ..." or its message."""
        write(repo, "paper/paper.tex", f"\\documentclass{{article}}\n{preamble}\n\\begin{{document}}\n{body}"
                                       "\\end{document}\n" + statement("lemma", "after"))
        code = ("import sys; sys.path.insert(0, 'scripts'); import gen_correspondence as g; "
                "print(' '.join(f'{s.label}={s.number}' for s in g.read_paper()[0]))")
        proc = subprocess.run([sys.executable, "-B", "-c", code], cwd=repo, capture_output=True, text=True,
                              encoding="utf-8", timeout=60, env={**os.environ, "PYTHONUTF8": "1"})
        return (proc.stdout or proc.stderr).strip()

    def test_statements_have_the_numbers_that_latex_prints(self):
        body = ("\\section{One}\n" + statement("theorem", "a") + statement("lemma", "b") + statement("theorem", "c")
                + "\\section*{No number}\n\\subsection{Sub}\n" + statement("lemma", "d") + statement("definition", "e")
                + "\\section[short]{Two}\n" + statement("lemma", "f") + statement("definition", "g")
                + "\\appendix\n\\section{Proofs}\n" + statement("lemma", "h") + statement("theorem", "i")
                + "\\section{More}\n" + statement("lemma", "j"))
        theorem, lemma, definition = "\\newtheorem{theorem}{Theorem}", "\\newtheorem{lemma}[theorem]{Lemma}", "\\newtheorem{definition}{Definition}"
        both = f"{theorem}[section]{lemma}"
        late = body.replace("\\appendix\n", "\\appendix\n\\counterwithin{theorem}{section}\n")
        one, two = "\\section{One}\n" + statement("theorem", "a"), statement("lemma", "b")
        thmtools = "\\usepackage{amsthm,thmtools}\n"
        # The numbers are those that pdfLaTeX (TeX Live 2023) wrote into the .aux file of the same papers.
        for preamble, text, numbers in (
                (f"{both}\\newtheorem{{definition}}[theorem]{{Definition}}", body,
                 "a=1.1 b=1.2 c=1.3 d=1.4 e=1.5 f=2.1 g=2.2 h=A.1 i=A.2 j=B.1"),
                (f"{theorem}[section]\\newtheorem{{lemma}}{{Lemma}}[section]{definition}", body,
                 "a=1.1 b=1.1 c=1.2 d=1.2 e=1 f=2.1 g=2 h=A.1 i=A.1 j=B.1"),
                (f"{theorem}{lemma}{definition}[subsection]", body,
                 "a=1 b=2 c=3 d=4 e=1.1.1 f=5 g=2.0.1 h=6 i=7 j=8"),
                (f"\\usepackage{{amsmath}}\n{theorem}{lemma}{definition}\\numberwithin{{theorem}}{{section}}", body,
                 "a=1.1 b=1.2 c=1.3 d=1.4 e=1 f=2.1 g=2 h=A.1 i=A.2 j=B.1"),
                (f"{theorem}{lemma}{definition}", late,
                 "a=1 b=2 c=3 d=4 e=1 f=5 g=2 h=A.1 i=A.2 j=B.1"),
                (f"{both}{definition}\\counterwithout{{theorem}}{{section}}", body,
                 "a=1 b=2 c=3 d=4 e=1 f=5 g=2 h=6 i=7 j=8"),
                (f"\\usepackage{{aliascnt}}\n{theorem}[section]\\newaliascnt{{lemma}}{{theorem}}"
                 f"\\newtheorem{{lemma}}[lemma]{{Lemma}}\\aliascntresetthe{{lemma}}{definition}[theorem]", body,
                 "a=1.1 b=1.2 c=1.3 d=1.4 e=1.4.1 f=2.1 g=2.1.1 h=A.1 i=A.2 j=B.1"),
                (f"{thmtools}\\declaretheorem[\n  name=Theorem, % a comment\n  numberwithin=section\n]{{theorem}}\n"
                 "\\declaretheorem[sibling=theorem]{lemma}\\declaretheorem[name={A definition}, parent=section]{definition}", body,
                 "a=1.1 b=1.2 c=1.3 d=1.4 e=1.1 f=2.1 g=2.1 h=A.1 i=A.2 j=B.1"),
                # A statement may share the counter of one that shares it itself.
                (f"{thmtools}\\declaretheorem[numberwithin=section]{{theorem}}\\declaretheorem[sibling=theorem]{{lemma}}"
                 "\\declaretheorem[sibling=lemma]{definition}", body,
                 "a=1.1 b=1.2 c=1.3 d=1.4 e=1.5 f=2.1 g=2.2 h=A.1 i=A.2 j=B.1"),
                (f"\\usepackage{{amsthm,thm-restate}}\n{both}\\newtheorem{{definition}}[lemma]{{Definition}}", body,
                 "a=1.1 b=1.2 c=1.3 d=1.4 e=1.5 f=2.1 g=2.2 h=A.1 i=A.2 j=B.1"),
                (f"{thmtools}\\declaretheorem[within=section]{{theorem, definition}}\n\\declaretheorem[numberlike={{theorem}}]{{lemma}}"
                 "\\declaretheorem[numbered=no]{claim}", body + "\\begin{claim}Text.\\end{claim}\n",
                 "a=1.1 b=1.2 c=1.3 d=1.4 e=1.1 f=2.1 g=2.1 h=A.1 i=A.2 j=B.1"),
                # Headings need no line of their own, and a preamble that only mentions \appendix does not begin one.
                (f"{both}\n\\let\\oldappendix\\appendix\n\\renewcommand{{\\appendix}}{{\\oldappendix\\small}}",
                 f"{one}\\newpage\\section{{Two}}\n{two}", "a=1.1 b=2.1"),
                (both, f"{one}\\appendix\\section{{Proofs}}\n{two}", "a=1.1 b=A.1"),
                (both, f"{one}\\begin{{appendix}}\n\\section{{Proofs}}\n{two}\\end{{appendix}}\n", "a=1.1 b=A.1"),
                (f"{both}\\usepackage{{appendix}}", f"{one}\\begin{{appendices}}\n\\section{{Proofs}}\n{two}\\end{{appendices}}\n",
                 "a=1.1 b=A.1"),
                # What LaTeX does not print has no number, and a file is read where it stands in the line.
                (f"{both}\\usepackage{{comment}}", f"{one}\\begin{{comment}}\n{statement('lemma', 'old')}\\end{{comment}}\n{two}",
                 "a=1.1 b=1.2"),
                (both, f"{one}\\newpage\\input{{more}}\n{two}", "a=1.1 m=1.2 b=1.3")):
            with self.subTest(preamble=preamble, body=text), tempfile.TemporaryDirectory() as tmp:
                repo = Path(tmp)
                shutil.copytree(pc.TEMPLATE_DIR / "scripts", repo / "scripts")
                write(repo, "paper/more.tex", statement("lemma", "m"))
                self.assertEqual(self.numbers(repo, preamble, text), numbers)

    def test_a_number_that_the_script_cannot_count_is_refused(self):
        body = "\\section{One}\n" + statement("lemma", "a")
        lemma = "\\newtheorem{lemma}{Lemma}"
        nowhere = "cannot count this lemma, because no .tex file declares it with a number; see KINDS and COUNTED"
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            shutil.copytree(pc.TEMPLATE_DIR / "scripts", repo / "scripts")
            for preamble, text, message in (
                    ("\\newtheorem{lemma}[equation]{Lemma}", body,
                     "paper/paper.tex:5: cannot count this lemma, because it uses the counter equation"),
                    ("", body, nowhere), ("\\newtheorem*{lemma}{Lemma}", body, nowhere),
                    ("\\declaretheorem[numbered=no]{lemma}", body, nowhere),
                    ("\\newcommand{\\new}[2]{\\newtheorem{#1}{#2}}\\new{lemma}{Lemma}", body, "cannot read this \\newtheorem"),
                    (f"{lemma}\\numberwithin[\\alph]{{lemma}}{{section}}", body, "cannot read this \\numberwithin"),
                    # A copy of how the counter was printed before does not follow.
                    (f"\\newtheorem{{theorem}}{{Theorem}}\\newaliascnt{{lemma}}{{theorem}}\\newtheorem{{lemma}}[lemma]{{Lemma}}"
                     "\\numberwithin{theorem}{section}", body, "cannot read this \\numberwithin; see COUNTED"),
                    (lemma, body.replace("\\begin", "\\setcounter{lemma}{4}\n\\begin"), "paper.tex:5 has \\setcounter{lemma}"),
                    (f"{lemma}[section]\\renewcommand{{\\thesection}}{{\\Roman{{section}}}}", body,
                     "paper.tex:2 has \\renewcommand{\\thesection}"),
                    (f"{lemma}\\counterwithin*{{lemma}}{{section}}", body, "has \\counterwithin*{lemma}"),
                    (f"{lemma}[section]", f"\\begin{{appendices}}\n\\end{{appendices}}\n{body}", "has \\end{appendices}"),
                    (f"{lemma}[section]", f"\\chapter{{C}}\n{body}", "has \\chapter")):
                with self.subTest(preamble=preamble, body=text):
                    self.assertIn(message, self.numbers(repo, preamble, text))

    def test_the_list_gives_the_numbers_that_the_script_cannot_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp)
            self.changed(repo, "paper/paper.tex", "\\newtheorem{theorem}{Theorem}[section]\n", "")
            self.assertIn("see KINDS and COUNTED", script(repo, "gen_correspondence.py")[1])
            self.changed(repo, "scripts/gen_correspondence.py", "COUNTED = True", "COUNTED = False")
            undo = self.changed(repo, "paper/paper.tex", "\\begin{document}\n",
                                "\\newtheorem{claim}[equation]{Claim}\n\\begin{document}\n\\begin{claim}One.\\end{claim}\n")
            self.assertIn("the numbered environment claim is not in KINDS", script(repo, "gen_correspondence.py")[1])
            undo()
            write(repo, "scripts/expected_paper_labels.tsv", "")
            self.assertIn("theorem\tNUMBER\tthm:main\tpage N", script(repo, "gen_correspondence.py")[1])
            for row in ("theorem\t\tthm:main\tpage 1\n", "lemma\tI.1\tthm:main\tpage 1\n", "theorem\tI.1\tthm:main\t1\n"):
                write(repo, "scripts/expected_paper_labels.tsv", row)
                self.assertIn("the list has", script(repo, "gen_correspondence.py")[1])
            write(repo, "scripts/expected_paper_labels.tsv", "theorem\tI.1\tthm:main\tpage 1\n")
            self.assertEqual(script(repo, "gen_correspondence.py")[0], 0)
            self.assertIn("| Theorem I.1 | `thm:main` | page 1 |", (repo / "CORRESPONDENCE.md").read_text(encoding="utf-8"))


class SavedResults:
    """A committed repository, and the files that Verify saves about it."""

    STEPS = {k: "success" for k in ("checkout", "cleanup", "sandbox", "lean", "lake_check", "comparator", "axioms",
                                    "facts", "inventory", "forbidden_tokens", "correspondence")}
    SCRIPT_NAMES = [" ".join(script) for script in pc.build_site.SCRIPTS.values()]
    SCRIPTS = [pc.Check(name, "pass", "") for name in SCRIPT_NAMES]

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = make_repo(self.tmp.name)
        git("init", "-q", cwd=self.repo)
        self.commit_all()
        self.results = Path(self.tmp.name) / "results"
        self.results.mkdir()

    def commit_all(self) -> None:
        git("add", "-A", cwd=self.repo)
        git("commit", "-q", "-m", "text", cwd=self.repo)
        self.commit = git("rev-parse", "HEAD", cwd=self.repo)

    def save(self, steps: dict | None = None, commit: str = "") -> None:
        record = {"commit": commit or self.commit, "steps": {**self.STEPS, **(steps or {})}, "source_sha256": "0" * 64}
        (self.results / "verification.json").write_text(json.dumps(record), encoding="utf-8")
        (self.results / "axioms.txt").write_text(
            "info: Meta/AxiomsAudit.lean:9:0: 'ExamplePaper.mainTheorem' depends on axioms: [propext,\n Quot.sound]\n",
            encoding="utf-8")
        fact = {"name": "ExamplePaper.mainTheorem", "kind": "theorem", "signature": "ExamplePaper.mainTheorem (n : ℕ) : Works n",
                "doc": "The main theorem. ", "module": "ExamplePaper.Main", "start_line": 6, "end_line": 6}
        (self.results / "facts.jsonl").write_text(json.dumps(fact) + "\n", encoding="utf-8")


@unittest.skipUnless(shutil.which("git"), "results are tied to a commit")
class VerifyResultsTests(SavedResults, unittest.TestCase):
    """How the files that Verify saved become the record and the facts of the pages."""

    def test_recorded_run_wins_over_the_legacy_file_and_keeps_failures_visible(self):
        write(self.results, "run-id", "123")
        for outcome, expected in (("success", "passed"), ("failure", "failed"), ("skipped", "incomplete")):
            self.save({"comparator": outcome})
            path = self.results / "verification.json"
            data = json.loads(path.read_text(encoding="utf-8"))
            path.write_text(json.dumps({**data, "run_id": "37", "run_attempt": "2"}), encoding="utf-8")
            record, _ = pc.build_site.verify_results(self.repo, self.results, [], self.SCRIPTS)
            self.assertEqual(record["sources"][0], {"workflow": "Verify", "commit": self.commit,
                                                     "run_id": "37", "run_attempt": "2", "status": expected})

    def test_every_step_becomes_a_check_of_the_names_it_covers(self):
        self.save()
        (self.results / "run-id").write_text("7\n", encoding="utf-8")
        record, facts = pc.build_site.verify_results(self.repo, self.results, ["ExamplePaper.Works"], self.SCRIPTS)
        library = [{"check": c, "result": "passed"} for c in
                   ("lake check", "module inventory", "source scan", "correspondence", "axiom audit")]
        self.assertEqual(record["sources"], [{"workflow": "Verify", "commit": self.commit, "run_id": "7"}])
        self.assertEqual(record["theorems"], [{"lean_name": "ExamplePaper.mainTheorem", "axioms": ["propext", "Quot.sound"],
                                               "checks": [*library, {"check": "comparator", "result": "accepted"}]}])
        self.assertEqual(record["declarations"], [{"lean_name": "ExamplePaper.Works", "checks": library}])
        self.assertEqual(facts["ExamplePaper.mainTheorem"]["kind"], "theorem")

    def test_a_step_that_failed_or_did_not_run_is_never_shown_as_passed(self):
        self.save({"comparator": "failure", "axioms": "skipped", "lake_check": "not_run", "correspondence": "failure"})
        # A local success cannot replace a failure in the workflow report, or vice versa.
        scripts = [pc.Check(name, status, "") for name, status in zip(self.SCRIPT_NAMES, ("not_run", "fail", "pass"))]
        record, _ = pc.build_site.verify_results(self.repo, self.results, [], scripts)
        self.assertEqual({c["check"]: c["result"] for c in record["theorems"][0]["checks"]},
                         {"lake check": "not run", "module inventory": "passed", "source scan": "passed",
                          "correspondence": "failed", "axiom audit": "not run", "comparator": "failed"})
        self.assertEqual([c["result"] for c in record["reruns"]], ["not run", "failed", "passed"])
        for outcome, label in (("skipped", "not run"), ("failure", "failed")):
            self.save({"correspondence": outcome})
            record, _ = pc.build_site.verify_results(self.repo, self.results, [], self.SCRIPTS)
            self.assertIn({"check": "correspondence", "result": label}, record["theorems"][0]["checks"])
            self.assertIn({"check": "correspondence", "result": "passed"}, record["reruns"])
        for step, shown in (("axioms", "axiom audit"), ("lake_check", "lake check")):
            self.save({step: "failure"})
            record, _ = pc.build_site.verify_results(self.repo, self.results, [], self.SCRIPTS)
            self.assertEqual([c["check"] for c in record["theorems"][0]["checks"] if c["result"] == "failed"], [shown])

    def test_results_hold_while_the_lean_files_stay_the_same(self):
        self.save()
        (self.repo / "README.md").write_text("changed\n", encoding="utf-8")
        git("commit", "-q", "-am", "text only", cwd=self.repo)
        pc.build_site.verify_results(self.repo, self.results, [], self.SCRIPTS)
        for name, text in (("ExamplePaper/Main.lean", "-- changed\n"), ("comparator.json", "{}\n"), ("lean-toolchain", "x\n"),
                           ("lakefile.toml", "# changed\n"), ("lake-manifest.json", '{"version": 7}\n')):
            before = (self.repo / name).read_bytes()
            (self.repo / name).write_text(text, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "have changed since commit"):
                pc.build_site.verify_results(self.repo, self.results, [], self.SCRIPTS)
            (self.repo / name).write_bytes(before)
        (self.repo / "New.lean").write_text("", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "not committed"):
            pc.build_site.verify_results(self.repo, self.results, [], self.SCRIPTS)

    def test_unreadable_or_foreign_results_are_refused(self):
        self.save(commit="f" * 40)
        with self.assertRaisesRegex(ValueError, "has no commit"):
            pc.build_site.verify_results(self.repo, self.results, [], self.SCRIPTS)
        self.save()
        (self.results / "facts.jsonl").unlink()
        with self.assertRaisesRegex(ValueError, "only when lake check passes"):
            pc.build_site.verify_results(self.repo, self.results, [], self.SCRIPTS)
        for text in ("{", "[]", '{"commit": 3, "steps": {}}'):
            self.save()
            (self.results / "verification.json").write_text(text, encoding="utf-8")
            with self.assertRaises(ValueError):
                pc.build_site.verify_results(self.repo, self.results, [], self.SCRIPTS)

    @needs_tomllib
    def test_preview_reports_bad_results_before_it_builds(self):
        self.save(commit="f" * 40)
        modules = Path(self.tmp.name) / "node_modules"
        for name in ("shiki", "pdfjs-dist", "katex"):
            (modules / name).mkdir(parents=True)
        if not (shutil.which("pandoc") and shutil.which("dot")):
            self.skipTest("preview looks for pandoc and Graphviz first")
        code, out = run("preview", "--repo", str(self.repo), "--results", str(self.results), "--node-modules", str(modules),
                        "--out", str(Path(self.tmp.name) / "site"))
        self.assertEqual((code, out["status"]), (1, "fail"), out)
        self.assertEqual([c["name"] for c in out["checks"]], [*self.SCRIPT_NAMES, "verify_results"])
        # The scripts also read paper/, which the results of Verify do not cover.
        (self.repo / "scripts/check_inventory.py").unlink()
        code, out = run("preview", "--repo", str(self.repo), "--results", str(self.results), "--node-modules", str(modules),
                        "--out", str(Path(self.tmp.name) / "site"))
        self.assertEqual((code, out["status"]), (1, "fail"), out)
        self.assertEqual([c["name"] for c in out["checks"]], self.SCRIPT_NAMES)

    @needs_tomllib
    def test_preview_refuses_a_wrong_configuration_and_a_commit_with_other_files(self):
        self.save()
        modules = Path(self.tmp.name) / "node_modules"
        for name in ("shiki", "pdfjs-dist", "katex"):
            (modules / name).mkdir(parents=True)
        if not (shutil.which("pandoc") and shutil.which("dot")):
            self.skipTest("preview looks for pandoc and Graphviz first")

        def refused(message: str, *more: str) -> None:
            code, out = run("preview", "--repo", str(self.repo), "--results", str(self.results), "--node-modules",
                            str(modules), "--out", str(Path(self.tmp.name) / "site"), *more)
            self.assertEqual((code, out["status"]), (2, "usage_error"), out)
            self.assertIn(message, out["checks"][0]["detail"])

        refused(f"--commit: the repository has no commit {'f' * 40}", "--commit", "f" * 40)
        text = (self.repo / "CORRESPONDENCE.md").read_text(encoding="utf-8")
        write(self.repo, "CORRESPONDENCE.md", text + "\nMore.\n")
        refused(f"--commit: the work tree differs from commit {self.commit}", "--commit", self.commit)
        config = json.loads((self.repo / "comparator.json").read_text(encoding="utf-8"))
        for change, why in (({"permitted_axioms": ["sorryAx"]}, "comparator.json may permit only"),
                            ({"theorem_names": []}, "comparator.json names no main theorem")):
            write(self.repo, "comparator.json", json.dumps({**config, **change}))
            refused(why)

    def test_pages_name_a_commit_only_when_it_holds_their_files(self):
        self.assertEqual(pc.build_site.other_content(self.repo, self.commit), "")
        write(self.repo, "paper/new.tex", "x\n")
        self.assertEqual(pc.build_site.other_content(self.repo, self.commit), "the work tree has files that are not committed")
        first = self.commit
        self.commit_all()
        self.assertEqual(pc.build_site.other_content(self.repo, self.commit), "")
        self.assertEqual(pc.build_site.other_content(self.repo, first), f"the work tree differs from commit {first}")
        self.assertEqual(pc.build_site.other_content(self.repo, "f" * 40), f"the repository has no commit {'f' * 40}")

    def test_a_marked_name_must_name_one_thing(self):
        facts = {"A": {"kind": "theorem"}, "B": {"kind": "ambiguous"}, "C": {"kind": "missing"}}
        self.assertEqual(pc.build_site.unresolved(["A"], facts), "")
        self.assertEqual(pc.build_site.unresolved(["A", "B", "C", "D"], facts),
                         "names that Verify did not find, or that were marked after it ran: ['C', 'D']; "
                         "names of both a module and a declaration: ['B']")


# A stand-in for Node.js: it writes what highlight.mjs and katex.mjs would write, without colours and formulas.
NODE = """#!PYTHON
import html, json, sys
script, _, source, target = sys.argv[1:]
with open(source, encoding="utf-8") as handle:
    given = json.load(handle)
if script.endswith("katex.mjs"):
    made = {key: {"html": "<math><mtext>" + html.escape(item["tex"]) + "</mtext></math>"} for key, item in given.items()}
else:
    made = {key: '<pre class="shiki" style="color:#24292e"><code>' + html.escape(text) + "</code></pre>" for key, text in given.items()}
with open(target, "w", encoding="utf-8") as handle:
    json.dump(made, handle)
"""


def can_build() -> bool:
    """Whether preview can run here; the stand-in for Node.js needs the first line of a script."""
    if os.name != "posix" or not all(map(shutil.which, (
            "git", "pdflatex", "kpsewhich", "pdftotext", "pdftoppm", "pdfinfo", "pandoc", "dot"))):
        return False
    return all(subprocess.run(["kpsewhich", name], capture_output=True, timeout=60).returncode == 0
               for name in ("zref-savepos.sty", "hyperref.sty"))


@needs_tomllib
@unittest.skipUnless(can_build(), "needs git, pdflatex with zref and hyperref, poppler, pandoc and Graphviz")
class PreviewTests(SavedResults, unittest.TestCase):
    """The whole of preview on a small paper, with a stand-in for Node.js."""

    BODY = ("\\begin{lemma}\\label{lem:a}A lemma with $x = x$.\\end{lemma}\n\\begin{proof}By \\ref{thm:main}.\\end{proof}\n"
            "\\end{document}")

    def setUp(self):
        super().setUp()
        self.folder = Path(self.tmp.name)
        write(self.repo, "paper/paper.tex", TEX.replace("\\begin{document}", (
            "\\newtheorem{lemma}[theorem]{Lemma}\n\\usepackage{hyperref}\n\\begin{document}")).replace("\\end{document}", self.BODY))
        write(self.repo, "scripts/expected_paper_labels.tsv", "theorem\t1.1\tthm:main\tpage 1\nlemma\t1.2\tlem:a\tpage 1\n")
        generator = (self.repo / "scripts/gen_correspondence.py").read_text(encoding="utf-8")
        write(self.repo, "scripts/gen_correspondence.py", generator.replace("NOTES = {}", 'NOTES = {"lem:a": "Not formalized."}'))
        write(self.repo, "paper/CHANGES.md", "# Changes in the paper\n\n## Version 2\n\nVersion 2 differs from [version 1]("
              "https://arxiv.org/abs/2610.31263v1) in one place.\n\nIt has one more lemma.\n")
        for name in ("README.md", "formalization.yaml"):
            text = (self.repo / name).read_text(encoding="utf-8").replace("version 1 of the paper", "version 2 of the paper")
            write(self.repo, name, text.replace("is compiled from it.", "is compiled from it. See [CHANGES.md](paper/CHANGES.md)."))
        cited = (self.repo / "CITATION.cff").read_text(encoding="utf-8")
        head, _, tail = cited.partition("preferred-citation:")
        write(self.repo, "CITATION.cff", "preferred-citation:".join(
            part.replace('names: "Example"', f'names: "{name}"') for part, name in ((head, "Formal"), (tail, "Paper"))))
        code, said = script(self.repo, "gen_correspondence.py")
        self.assertEqual(code, 0, said)
        self.commit_all()
        self.save()
        self.modules, self.site = self.folder / "node_modules", self.folder / "site"
        for name in ("shiki", "katex"):
            (self.modules / name).mkdir(parents=True)
        for name, text in {"legacy/build/pdf.min.mjs": "", "legacy/build/pdf.worker.min.mjs": "", "LICENSE": "Apache-2.0\n",
                           "package.json": '{"version": "6.5.438"}'}.items():
            write(self.modules / "pdfjs-dist", name, text)
        shutil.copy(pc.SITE_DIR / "package-lock.json", self.folder)
        write(self.folder / "bin", "node", NODE.replace("PYTHON", sys.executable))
        (self.folder / "bin/node").chmod(0o755)
        self.env = {**os.environ, "PATH": f"{self.folder / 'bin'}{os.pathsep}{os.environ['PATH']}"}
        self.args = ["preview", "--repo", str(self.repo), "--results", str(self.results), "--node-modules", str(self.modules),
                     "--out", str(self.site), "--repository-url", "https://github.com/example-owner/Example-Companion"]

    def page(self, name: str) -> str:
        return (self.site / name).read_text(encoding="utf-8")

    def test_a_small_site_is_built_to_the_end(self):
        code, out = run(*self.args, env=self.env)
        self.assertEqual((code, out["status"]), (0, "pass"), out)
        self.assertEqual([c["name"] for c in out["checks"] if c["status"] != "pass"], [])
        for name in ("source_commit", "tex_filter", "positions", "marks_change_nothing", "public_matches_author", "lean_facts",
                     "changes", "visual_fragments", "pages_match_records", "links"):
            self.assertIn(name, checks_by_name(out))
        home = self.page("index.html")
        self.assertIn('<p class="facts">Paper Paper · <a href="https://arxiv.org/abs/2610.31263">arXiv:2610.31263</a> · '
                      "version 2 of the paper</p>", home)
        self.assertNotIn("Formal", home)
        self.assertIn("1 main theorem. The comparator accepted 1 of 1.", home)
        self.assertIn("It has one more lemma.", self.page("changes.html"))
        self.assertIn(f"/blob/{self.commit}/ExamplePaper/Main.lean#L6", self.page("lean/index.html"))
        self.assertIn("Every example works.", self.page("visual/r/thm~3a~main/index.html"))
        self.assertIn("By <a", self.page("visual/r/lem~3a~a/index.html"))

    def test_a_text_that_the_tex_filter_refuses_reaches_no_page(self):
        paper = (self.repo / "paper/paper.tex").read_text(encoding="utf-8")
        write(self.repo, "paper/paper.tex", paper.replace("\\end{document}", "\\iffalse a private remark\\fi\n\\end{document}"))
        self.commit_all()
        code, out = run(*self.args, env=self.env)
        self.assertEqual((code, out["status"]), (1, "fail"), out)
        self.assertEqual((out["checks"][-1]["name"], out["checks"][-1]["status"]), ("tex_filter", "fail"))
        self.assertFalse(self.site.exists())

    def test_what_differs_or_is_missing_fails_the_build(self):
        # A failed comparator is no accepted result, a name without facts is missing, and a changed file has no commit.
        self.save({"comparator": "failure"})
        write(self.repo, "README.md", (self.repo / "README.md").read_text(encoding="utf-8") + "\nMore.\n")
        (self.results / "facts.jsonl").write_text("", encoding="utf-8")
        import site_lean
        # Each build gets other images of its pages.
        with (mock.patch.object(site_lean, "page_digests", side_effect=lambda pdf, work, build, words: [build]),
              mock.patch.dict(os.environ, self.env), redirect_stdout(StringIO()) as printed):
            code = pc.main(self.args)
        checks = checks_by_name(json.loads(printed.getvalue()))
        self.assertEqual(code, 1)
        self.assertEqual(sorted(name for name, check in checks.items() if check["status"] == "fail"),
                         ["lean_facts", "links", "marks_change_nothing", "public_matches_author"])
        self.assertIn("lean/decl/ExamplePaper.mainTheorem.html does not exist", checks["links"]["detail"])
        self.assertEqual(checks["source_commit"]["status"], "warn")
        self.assertIn("so the pages name no commit", checks["source_commit"]["detail"])
        self.assertIn("1 main theorem. The comparator accepted 0 of 1.", self.page("index.html"))
        self.assertNotIn(f"/blob/{self.commit}", self.page("lean/index.html"))


class SchemaTests(unittest.TestCase):
    def test_the_verification_schema_accepts_what_verify_writes(self):
        try:
            from jsonschema import Draft202012Validator
        except ImportError:
            self.skipTest("optional schema test dependency unavailable")
        schema = json.loads((RUNTIME / "schemas/verification.v1.schema.json").read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema)
        record = {"commit": "a" * 40, "steps": SavedResults.STEPS, "source_sha256": None}
        validator.validate(record)
        for bad in ({**record, "commit": "a"}, {**record, "steps": {"lean": "success"}}):
            self.assertTrue(list(validator.iter_errors(bad)))


class PreviewInputTests(unittest.TestCase):
    """What preview refuses before it builds anything, and what its build copies leave out."""

    def test_a_used_work_directory_and_a_short_commit_are_refused_with_a_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            work = Path(tmp) / "work"
            (work / "public").mkdir(parents=True)
            base = ["preview", "--repo", str(repo), "--out", str(Path(tmp) / "out"), "--node-modules", tmp, "--results", tmp]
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
            for name in ("paper.tex", "paper.aux", "paper.log", "paper.pdf", "paper.bbl", "paper.synctex.gz",
                         "figures/plot.pdf", "figures/old.aux", "sec.tex"):
                (paper / name).write_text("x\n", encoding="utf-8")
            self.assertEqual(pc.build_outputs(paper), ["figures/old.aux", "paper.aux", "paper.log", "paper.pdf",
                                                       "paper.synctex.gz"])
            pc.build_site.copy_for_build(paper, Path(tmp) / "copy")
            copied = sorted(p.relative_to(Path(tmp) / "copy").as_posix() for p in (Path(tmp) / "copy").rglob("*")
                            if p.is_file())
        self.assertEqual(copied, ["figures/plot.pdf", "paper.bbl", "paper.tex", "sec.tex"])

    def test_the_build_date_is_the_commit_time_and_is_restored(self):
        saved = {name: os.environ.pop(name, None) for name in ("SOURCE_DATE_EPOCH", "FORCE_SOURCE_DATE")}
        try:
            with tempfile.TemporaryDirectory() as tmp:
                repo = Path(tmp)
                with pc.build_site.source_date(repo) as epoch:
                    self.assertEqual(epoch, "")
                    self.assertNotIn("SOURCE_DATE_EPOCH", os.environ)
                git("init", "-q", cwd=repo)
                (repo / "a.txt").write_text("a\n", encoding="utf-8")
                git("add", "a.txt", cwd=repo)
                git("commit", "-q", "-m", "x", cwd=repo)
                with pc.build_site.source_date(repo) as epoch:
                    self.assertEqual(epoch, pc.build_site.commit_time(repo))
                    self.assertTrue(epoch.isdigit())
                    self.assertEqual((os.environ["SOURCE_DATE_EPOCH"], os.environ["FORCE_SOURCE_DATE"]), (epoch, "1"))
                self.assertNotIn("SOURCE_DATE_EPOCH", os.environ)
                self.assertNotIn("FORCE_SOURCE_DATE", os.environ)
                os.environ["SOURCE_DATE_EPOCH"] = "12345"
                with pc.build_site.source_date(repo) as epoch:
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
