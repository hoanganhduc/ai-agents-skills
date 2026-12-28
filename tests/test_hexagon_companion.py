"""Offline export and revision tests. Every mutation is local to a temporary directory or a fake server."""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

from tests import runner_child_env
from tests.test_hexagon_submit import Backend, META, TOKEN, hx, SOURCE

PAPER = SOURCE.parent.parent / "paper-companion" / "paper_companion.py"
DECISIONS = {name: META[name] for name in hx.DECISIONS}
TEX = r"""\documentclass{article}
\usepackage{local}
\graphicspath{{figures/}}
\hypersetup{pdfkeywords={finite sums, graphs}}
% \input{private}
\begin{document}
\begin{abstract}
A sum of {two} terms. % editor's note
It takes 10\% less time.
\end{abstract}
\input{part}
\bibliography{refs}
\end{document}
"""


class ExportTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.repo = self.root / "companion"
        self.src = self.repo / "paper"
        self.dest = self.root / "deposit"
        (self.src / "figures").mkdir(parents=True)
        self.citation = {"title": "The software", "license": "Apache-2.0", "authors": [{"name": "Developer"}],
                         "preferred-citation": {"title": "Finite sums", "url": "https://arxiv.org/abs/2401.12345v2",
                                                "authors": [{"given-names": "Example", "family-names": "Author"}]}}
        self.formal = {"sources": [{"relationship": "adapts", "title": "Another paper"},
                                    {"relationship": "formalizes", "title": "Finite sums",
                                     "id": "arXiv:2401.12345v2", "license": "CC-BY-SA-4.0"}],
                       "classification": {"arxiv": ["math.CO", "cs.DM"], "msc2020": ["05A10"]},
                       "automation": {"notes": "Only the Lean code was generated."}}
        self.save()
        for name, body in {"paper.tex": TEX, "local.sty": "% style", "part.tex": r"\includegraphics{diagram}",
                           "figures/diagram.pdf": "paper diagram", "private.tex": "editor's notes",
                           "CHANGES.md": "changes", "refs.bib": "% references", ".env": "secret=example"}.items():
            (self.src / name).write_text(body, encoding="utf-8")
        stack.enter_context(mock.patch.object(hx.http.client, "HTTPSConnection", side_effect=AssertionError("network")))

    def save(self):
        (self.repo / "CITATION.cff").write_text(json.dumps(self.citation), encoding="utf-8")
        (self.repo / "formalization.yaml").write_text(json.dumps(self.formal), encoding="utf-8")

    def export(self, *args, answers=None):
        opts = ["from-companion", "--repo", str(self.repo), *map(str, args)]
        if answers is not None:
            file = self.root / "answers.json"
            file.write_text(json.dumps(answers), encoding="utf-8")
            opts.extend(["--answers", str(file)])
        return hx.run(hx.parser().parse_args(opts), "")

    def test_preview_reads_only_paper_metadata_and_has_no_side_effects(self):
        before = sorted(self.root.rglob("*"))
        result = self.export()
        self.assertEqual(before, sorted(self.root.rglob("*")))
        m = result["metadata"]
        self.assertEqual(m["authors"], [{"name": "Example Author"}])
        self.assertEqual(m["title"], "Finite sums")
        self.assertIn("10\\%", m["abstract"])
        self.assertNotIn("editor", m["abstract"])
        self.assertEqual((m["subject"], m["crossListSubjects"], m["mscCodes"]), ("math.CO", ["cs.DM"], ["05A10"]))
        self.assertEqual(m["tags"], ["finite sums", "graphs"])
        self.assertEqual(m["arxivId"], "2401.12345v2")
        self.assertEqual(result["suggestions"]["paper_license"], "CC BY-SA 4.0")
        self.assertEqual(set(result["missing"]), set(DECISIONS))
        self.assertTrue(all(m[k] is None for k in DECISIONS))
        self.assertNotIn("provenance", m)
        self.assertFalse(result["network_required"])

    def test_real_yaml_with_explicit_submitter_and_orcid(self):
        if not importlib.util.find_spec("yaml"):
            self.skipTest("PyYAML unavailable")
        (self.repo / "CITATION.cff").write_text(
            'preferred-citation:\n  title: "Finite sums"\n  authors:\n    - name: First\n'
            '    - given-names: "Duc A."\n      family-names: Hoang\n'
            '      orcid: "https://orcid.org/0000-0000-0000-000X"\n', encoding="utf-8")
        self.assertIn("submittingContributorIndex", self.export()["missing"])
        result = self.export(answers={**DECISIONS, "submittingContributorIndex": 1})
        self.assertEqual(result["metadata"]["sponsorName"], "Duc A. Hoang")
        self.assertEqual(result["metadata"]["authors"][1]["orcid"], "0000-0000-0000-000X")
        self.assertEqual(len(result["choices"]["submittingContributorIndex"]["options"]), 2)

    def test_archive_roundtrip_is_reproducible_without_incidental_files(self):
        first = self.export("--out", self.dest, answers=DECISIONS)
        second = self.export("--out", self.root / "again", answers=DECISIONS)
        self.assertEqual(first["zip_sha256"], second["zip_sha256"])
        package = hx.Package(self.dest, TOKEN)
        self.assertEqual(package.main, "paper.tex")
        self.assertEqual({m["path"] for m in package.members},
                         {"paper.tex", "part.tex", "refs.bib", "local.sty", "figures/diagram.pdf"})
        self.assertEqual(first["zip_sha256"], hashlib.sha256((self.dest / "paper.zip").read_bytes()).hexdigest())
        self.assertEqual(first["status"], "ready_for_plan")
        self.assertEqual(set(p.name for p in self.dest.iterdir()), {"paper.zip", "hexagon.json"})
        plan = hx.run(hx.parser().parse_args(["plan", str(self.dest)]), TOKEN)
        self.assertEqual(plan["plan_sha256"], package.sha)
        self.assertEqual(plan["choices"], first["choices"])

    def test_no_default_consent_and_no_revision_arxiv_edit(self):
        report = self.export("--out", self.dest, "--revise-of", "parent-1")
        self.assertEqual(report["status"], "needs_answers")
        self.assertEqual(report["reviseOf"], "parent-1")
        self.assertNotIn("arxivId", report["metadata"])
        with self.assertRaises(hx.Refused):
            hx.Package(self.dest, TOKEN)
        result = hx.run(hx.parser().parse_args(["choices", str(self.dest)]), TOKEN)
        self.assertEqual(result["choices"], report["choices"])
        self.assertEqual([len(result["choices"][k]["options"]) for k in DECISIONS], [3, 3, 6, 2, 2, 2, 2])
        result = self.export(answers={**DECISIONS, "humanUnderstanding": "some"})
        self.assertIn("provenance", result["missing"])
        result = self.export(answers={**DECISIONS, "rightsConfirmed": False})
        self.assertEqual(result["status"], "private_only")
        self.assertEqual(result["blocks_final"], ["rightsConfirmed"])
        self.assertEqual(self.export(answers={**DECISIONS, "citationsConfirmed": False})["blocks_upload"],
                         ["citationsConfirmed"])

    def test_interactive_choices_never_accept_silently(self):
        out = io.StringIO()
        with contextlib.redirect_stderr(out), mock.patch("builtins.input", side_effect=[
                "2", "2", "Only the bound was checked.", "4", "1", "1", "1", "2"]):
            result = self.export("--ask")
        self.assertEqual(result["metadata"]["authorshipMode"], "mixed")
        self.assertEqual(result["metadata"]["humanUnderstanding"], "some")
        self.assertEqual(result["metadata"]["license"], "CC BY-SA 4.0")
        self.assertFalse(result["metadata"]["rightsConfirmed"])
        self.assertIn("HEX NOAI", out.getvalue())
        self.assertIn("Có", out.getvalue())
        self.assertIn("Không", out.getvalue())

    def test_optional_lean_sources_and_verification_fields_only(self):
        if sys.version_info < (3, 11):
            self.skipTest("Lean attachments use tomllib")
        for name, raw in {"lakefile.toml": '[[lean_lib]]\nname="Example"\n[[lean_lib]]\nname="Challenge"\n',
                          "Example.lean": "theorem ok : True := trivial", "Challenge.lean": "example : True := by sorry",
                          "lean-toolchain": "leanprover/lean4:v4.37.0", "lake-manifest.json": "{}"}.items():
            (self.repo / name).write_text(raw, encoding="utf-8")
        report = {"steps": dict.fromkeys(("checkout", "lean", "lake_check", "comparator", "axioms",
                                           "inventory", "forbidden_tokens", "correspondence"), "success"),
                  "commit": "a" * 40, "source_sha256": "b" * 64, "private_log": "not for upload"}
        evidence = self.root / "report.json"
        evidence.write_text(json.dumps(report), encoding="utf-8")
        self.export("--out", self.dest, "--include-lean", "--evidence", evidence)
        with zipfile.ZipFile(self.dest / "paper.zip") as archive:
            self.assertIn("anc/lean/Example.lean", archive.namelist())
            self.assertNotIn("anc/lean/Challenge.lean", archive.namelist())
            self.assertNotIn("private_log", json.loads(archive.read("anc/verification.json")))

    def test_missing_or_unresolved_dependencies_and_unsafe_output_fail_closed(self):
        for path in (self.repo / "new", self.root, self.src / "other"):
            with self.assertRaises(hx.Refused):
                self.export("--out", path)
        for ref in ("../outside", "missing", ".env", r"\foo"):
            (self.src / "part.tex").write_text("\\input{" + ref + "}", encoding="utf-8")
            with self.assertRaises(hx.Refused):
                self.export("--out", self.dest)
            self.assertFalse(self.dest.exists())

    def test_source_cannot_add_ancillary_files(self):
        (self.src / "anc").mkdir()
        (self.src / "anc/internal.tex").write_text("private", encoding="utf-8")
        (self.src / "part.tex").write_text(r"\input{anc/internal.tex}", encoding="utf-8")
        with self.assertRaises(hx.Refused):
            self.export()

    def test_submitter_is_not_reused_when_author_list_changed(self):
        result = self.export(answers={**DECISIONS, "authors": [{"name": "A"}, {"name": "B"}]})
        self.assertIn("submittingContributorIndex", result["missing"])

    def test_ignore_literal_trailing_and_commented_includes(self):
        (self.src / "part.tex").write_text(
            r"\begin{verbatim}\input{private}\end{verbatim}" + "\n"
            + r"\verb|\input{private}|" + "\n% " + r"\input{private}", encoding="utf-8")
        (self.src / "paper.tex").write_text(TEX + r"\input{private}", encoding="utf-8")
        self.assertNotIn("private.tex", [x["path"] for x in self.export()["members"]])
        (self.src / "part.tex").write_text(r"\input{\path{private}}", encoding="utf-8")
        with self.assertRaises(hx.Refused):
            self.export()

    def test_choices_show_orcid_and_sanitize_terminal_text(self):
        options = hx.choices({"authors": [{"name": "A. Xu", "orcid": "0000-0000-0000-000X"},
                                          {"name": "A. Xu", "orcid": "0000-0000-0000-0001"}]})
        labels = [r["label"] for r in options["submittingContributorIndex"]["options"]]
        self.assertNotEqual(*labels)
        self.assertIn("0000-0000-0000-0001", labels[1])
        self.assertNotIn("\x1b", hx.choices({"authors": [{"name": "a\x1b[2J"}]})
                         ["submittingContributorIndex"]["options"][0]["label"])

    def test_companion_revision_checks_unversioned_parent_id(self):
        self.export("--out", self.dest, "--revise-of", "parent-1", answers=DECISIONS)
        package = hx.Package(self.dest, TOKEN)
        server = RevisionBackend()
        original = server.request
        def wrong_record(method, path, *args, **kwargs):
            result = original(method, path, *args, **kwargs)
            if path == server.parent:
                result["draft"]["arxivId"] = "2301.99999"
            return result
        request = hx.parser().parse_args(["revise", str(self.dest), "--confirm-revise", "--confirm-upload",
                                          "--plan-sha256", package.sha])
        with mock.patch.object(hx, "private_root", return_value=self.root), contextlib.redirect_stderr(io.StringIO()):
            with mock.patch.object(hx.Client, "request", side_effect=wrong_record), self.assertRaises(hx.Refused):
                hx.run(request, TOKEN)
            self.assertEqual(server.open_calls, 0)
            with mock.patch.object(hx.Client, "request", side_effect=original):
                self.assertEqual(hx.run(request, TOKEN)["phase"], "staged")
            self.assertNotIn("arxivId", server.meta)

    def test_paper_companion_invokes_only_export(self):
        cmd = [sys.executable, "-IB", str(PAPER), "hexagon", "--repo", str(self.repo)]
        env = runner_child_env()
        proc = subprocess.run(cmd, check=True, capture_output=True, encoding="utf-8", timeout=15, env=env)
        self.assertEqual(json.loads(proc.stdout)["zip_sha256"], self.export()["zip_sha256"])
        refused = subprocess.run(cmd + ["--confirm-submit"], capture_output=True, timeout=15, env=env)
        self.assertNotEqual(refused.returncode, 0)


class RevisionBackend(Backend):
    def __init__(self):
        super().__init__()
        self.parent_status = "published"
        self.child_status = "uploading"
        self.parent = hx.BASE + "/parent-1"
        self.work = "2612.00123"
        self.open_calls = 0

    def request(self, method, path, body=None, *, key=None, expected=(200,)):
        if method == "GET" and path == self.parent:
            self.trace.append((method, path))
            return {"draft": {"id": "parent-1", "status": self.parent_status, "arxivId": "2401.12345",
                              "identifier": "2612.00123v1", "metadataJson": json.dumps(META)}}
        if method == "POST" and path == self.parent + "/revise":
            self.trace.append((method, path))
            self.open_calls += 1
            return {"draftId": "revision-2"}
        if method == "PATCH":
            assert path == hx.BASE + "/revision-2" and "arxivId" not in body
            self.trace.append((method, path))
            self.meta = json.loads(json.dumps(body))
            return {}
        result = super().request(method, path, body, key=key, expected=expected)
        if method == "GET":
            result["draft"].update(id="revision-2", status=self.child_status, arxivId="2401.12345",
                                   identifier=self.work)
        return result


class RevisionTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        (self.root / "paper.tex").write_bytes(b"Revision text")
        spec = {"source": "paper.tex", "metadata": {**META, "comments": "Proof corrected."}}
        (self.root / "hexagon.json").write_text(json.dumps(spec), encoding="utf-8")
        self.remote = RevisionBackend()
        stack.enter_context(mock.patch.object(hx.Client, "request", side_effect=self.remote.request))
        stack.enter_context(mock.patch.object(hx, "private_root", return_value=self.root))
        stack.enter_context(mock.patch.object(hx.http.client, "HTTPSConnection", side_effect=AssertionError("network")))
        self.flags = ["--revise-of", "parent-1"]
        self.sha = self.command("plan", *self.flags)["plan_sha256"]
        self.revise = [*self.flags, "--plan-sha256", self.sha, "--confirm-upload", "--confirm-revise"]
        self.commit = [*self.flags, "--plan-sha256", self.sha, "--draft-id", "revision-2", "--confirm-submit"]

    def command(self, name, *args):
        with contextlib.redirect_stderr(io.StringIO()):
            return hx.run(hx.parser().parse_args([name, str(self.root), *args]), TOKEN)

    def test_revision_and_original_have_disjoint_approvals(self):
        self.assertNotEqual(self.command("plan")["plan_sha256"], self.sha)
        for args in (self.revise[:-1], [arg for arg in self.revise if arg != "--confirm-upload"]):
            with self.assertRaises(SystemExit):
                self.command("revise", *args)
        with self.assertRaises(hx.Refused):
            self.command("revise", "--revise-of", "another-parent", *self.revise[2:])
        with self.assertRaises(hx.Refused):
            self.command("submit", "--confirm-upload", "--confirm-submit", "--plan-sha256", self.sha)
        self.assertFalse(self.remote.trace)

    def test_stage_revision_then_confirm_only_the_child(self):
        result = self.command("revise", *self.revise)
        self.assertEqual((result["phase"], result["draftId"], result["reviseOf"]),
                         ("staged", "revision-2", "parent-1"))
        self.assertEqual(self.remote.meta["comments"], "Proof corrected.")
        self.assertFalse(any(path.endswith("/commit") for _, path in self.remote.trace))
        self.assertEqual(self.command("revise", *self.revise), result)
        self.assertEqual(self.remote.open_calls, 1)
        with self.assertRaises(hx.Refused):
            self.command("commit", *[arg if arg != "revision-2" else "parent-1" for arg in self.commit])
        self.assertEqual(self.command("commit", *self.commit)["phase"], "committed")
        self.command("commit", *self.commit)
        self.assertEqual(self.remote.trace.count(("POST", hx.BASE + "/revision-2/commit")), 1)
        self.assertNotIn(("POST", hx.BASE), self.remote.trace)

    def test_correctable_hold_and_interrupted_upload(self):
        self.remote.parent_status = "compilation_hold"
        self.remote.fail = ("/parts/1", TimeoutError())
        with self.assertRaises(TimeoutError):
            self.command("revise", *self.revise)
        self.command("revise", *self.revise)
        self.assertEqual(self.remote.open_calls, 1)
        self.assertEqual(sum(m == "PATCH" for m, _ in self.remote.trace), 1)
        self.assertNotIn(("POST", hx.BASE), self.remote.trace)

    def test_wrong_state_and_file_conflicts_do_not_patch_or_commit(self):
        for state in ("rejected", "canceled", "under_review"):
            self.remote.parent_status = state
            with self.assertRaises(hx.Refused):
                self.command("revise", *self.revise)
        self.assertEqual(self.remote.open_calls, 0)
        self.remote.parent_status = "changes_requested"
        self.remote.rows.append({"relativePath": "other.tex"})
        with self.assertRaises(hx.Refused):
            self.command("revise", *self.revise)
        self.assertFalse(any(method in ("DELETE", "PATCH", "PUT") for method, _ in self.remote.trace))

    def test_wrong_record_arxiv_id_stops_before_revision(self):
        path = self.root / "hexagon.json"
        data = json.loads(path.read_bytes())
        data["metadata"]["arxivId"] = "2301.99999"
        path.write_text(json.dumps(data), encoding="utf-8")
        self.revise[3] = self.command("plan", *self.flags)["plan_sha256"]
        with self.assertRaises(hx.Refused):
            self.command("revise", *self.revise)
        self.assertEqual(self.remote.open_calls, 0)

    def test_unrelated_child_does_not_get_edited(self):
        self.remote.work = "2612.00125v1"
        with self.assertRaises(hx.Refused):
            self.command("revise", *self.revise)
        self.assertNotIn("PATCH", [method for method, _ in self.remote.trace])

    def test_closed_revision_cannot_be_submitted_again(self):
        self.command("revise", *self.revise)
        self.remote.child_status = "processing"
        with self.assertRaises(hx.Refused):
            self.command("commit", *self.commit)
        self.assertFalse(any(path.endswith("/commit") for _, path in self.remote.trace))

    def test_intervening_edit_is_not_overwritten_on_retry(self):
        self.remote.fail = ("/parts/1", TimeoutError())
        with self.assertRaises(TimeoutError):
            self.command("revise", *self.revise)
        self.remote.meta["title"] = "Human edit"
        with self.assertRaises(hx.Refused):
            self.command("revise", *self.revise)
        self.assertEqual(self.remote.meta["title"], "Human edit")

    def test_lost_open_response_stops_second_post(self):
        original = self.remote.request
        def lose_response(method, path, *args, **kwargs):
            result = original(method, path, *args, **kwargs)
            if path.endswith("/revise"):
                raise TimeoutError()
            return result
        with mock.patch.object(hx.Client, "request", side_effect=lose_response):
            with self.assertRaises(TimeoutError):
                self.command("revise", *self.revise)
        with self.assertRaises(hx.Refused):
            self.command("revise", *self.revise)
        self.assertEqual(self.remote.open_calls, 1)

    def test_lost_upload_creation_reuses_existing_remote_part(self):
        original = self.remote.request
        def lost(method, path, *args, **kwargs):
            result = original(method, path, *args, **kwargs)
            if path.endswith("/uploads"):
                raise TimeoutError()
            return result
        with mock.patch.object(hx.Client, "request", side_effect=lost), self.assertRaises(TimeoutError):
            self.command("revise", *self.revise)
        def resume(method, path, *args, **kwargs):
            if path.endswith("/uploads"):
                return {"upload": {"id": self.remote.rows[0]["uploadId"], "partSizeBytes": 64}}
            return original(method, path, *args, **kwargs)
        with mock.patch.object(hx.Client, "request", side_effect=resume):
            self.assertEqual(self.command("revise", *self.revise)["phase"], "staged")
        self.assertEqual(len(self.remote.rows), 1)
        self.assertEqual(self.remote.open_calls, 1)
        self.assertEqual(sum(m == "PATCH" for m, _ in self.remote.trace), 1)
