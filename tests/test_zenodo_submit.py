"""Synthetic InvenioRDM deposits. No network, agent state or operator credentials."""
from __future__ import annotations

import contextlib
import copy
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

from installer.ai_agents_skills.runtime import RUNTIME_SOURCE_ROOT
from tests import runner_child_env

SOURCE = RUNTIME_SOURCE_ROOT / "skills/zenodo-submit/zenodo_submit.py"
SPEC = importlib.util.spec_from_file_location("zenodo_submit", SOURCE)
cli = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cli)
api, pkg = cli.api, cli.package
TOKEN = "fixture-authority-only"
META = {"upload_type": "software", "title": "Synthetic archive", "version": "1.0", "license": "Apache-2.0",
        "publication_date": "2026-01-01", "description": "Synthetic test data",
        "creators": [{"name": "Example, Researcher", "orcid": "0000-0002-1825-0097"}]}


def write(path, obj):
    path.write_text(json.dumps(obj), encoding="utf-8")


class Zenodo:
    """Model the public API at the transport boundary with no external requests."""
    def __init__(self):
        self.drafts, self.published, self.contents = {}, {}, {}
        self.trace, self.lost = [], None
        self.fail = None
        self.next_id = 100
        self.bad_checksum = False

    def create(self, body, original=None, edit=False):
        rid = original["id"] if edit else str(self.next_id)
        self.next_id += 1
        doc = copy.deepcopy(body)
        doc.update(id=rid, revision_id=1, is_draft=True, is_published=edit,
                   status="published" if edit else "draft",
                   versions={"index": 1 if not original else original["versions"]["index"] + int(not edit)},
                   parent=original["parent"] if original else {"id": "90", "pids": {"doi": {"identifier": "10.5072/example.90"}}})
        if not edit:
            doc["files"] = {"enabled": True, "entries": {}}
        self.drafts[rid] = doc
        return doc

    def call(self, method, path, body=None, *, status=(200,), etag=None, public=False):
        self.trace.append((method, path))
        if self.fail and self.fail[0] == (method, path):
            raise api.APIError(self.fail[1], "60")
        if path == "/api/records":
            assert method == "POST"
            result = self.create(body)
        else:
            _, _, _, rid, *tail = path.split("/")
            route = "/".join(tail)
            if method == "GET" and route == "versions/latest":
                raise api.APIError(301)
            if method == "GET" and not route:
                if rid not in self.published:
                    raise api.APIError(404)
                result = self.published[rid]
            elif route == "files":
                result = {"entries": list(self.public_inventory.values())}
            elif route == "versions":
                result = self.create({"access": pkg.PUBLIC, "metadata": {}}, self.published[rid])
            elif method == "POST" and route == "draft":
                result = self.create(self.published[rid], self.published[rid], edit=True)
            elif rid not in self.drafts:
                raise api.APIError(404)
            else:
                d = self.drafts[rid]
                entries = d["files"]["entries"]
                if method == "GET" and route == "draft":
                    result = d
                elif method == "PUT" and route == "draft":
                    d.update({k: v for k, v in body.items() if k != "files"})
                    d["revision_id"] += 1
                    result = d
                elif route == "draft/pids/doi":
                    d["pids"] = {"doi": {"identifier": "10.5072/example." + rid, "provider": "datacite"}}
                    result = d
                elif route == "draft/files" and method == "GET":
                    result = {"entries": list(entries.values())}
                elif route == "draft/files" and method == "POST":
                    key = body[0]["key"]
                    assert key not in entries
                    entries[key] = {"key": key, "status": "pending"}
                    result = {"entries": [entries[key]]}
                elif route.endswith("/content") and method == "PUT":
                    name = tail[-2]
                    assert hasattr(body, "fileno")
                    raw = body.read()
                    self.contents[(rid, name)] = raw
                    entries[name].update(size=len(raw), checksum="md5:" + hashlib.md5(raw, usedforsecurity=False).hexdigest())
                    result = entries[name]
                elif route.endswith("/commit") and method == "POST":
                    name = tail[-2]
                    result = entries[name]
                    result["status"] = "completed"
                    if self.bad_checksum:
                        result["checksum"] = "md5:" + "a" * 32
                elif route == "draft/actions/publish":
                    assert method == "POST"
                    d.setdefault("pids", {"doi": {"identifier": "10.5072/example." + rid, "provider": "datacite"}})
                    d.update(is_published=True, is_draft=False, status="published")
                    d["versions"]["is_latest"] = True
                    self.published[rid] = self.drafts.pop(rid)
                    result = d
                else:
                    raise AssertionError((method, path))
        if self.lost == (method, path):
            self.lost = None
            raise TimeoutError("simulated lost response")
        return copy.deepcopy(result)


class SubmissionTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.home = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.remote = Zenodo()
        stack.enter_context(mock.patch.object(api.Client, "call", side_effect=self.remote.call))
        stack.enter_context(mock.patch.object(api.http.client, "HTTPSConnection", side_effect=AssertionError("network")))
        stack.enter_context(mock.patch.object(Path, "home", return_value=self.home))
        self.source = self.home / "source"
        self.source.mkdir()
        (self.source / "main.txt").write_bytes(b"synthetic data")
        self.base = self.make()

    def cmd(self, *args, token=TOKEN):
        return cli.run(cli.parser().parse_args(list(map(str, args))), token)

    def make(self, name="package", **updates):
        path = self.home / name
        spec = {"metadata": META, "files": ["main.txt"], "rights_confirmed": True, **updates}
        write(self.source / "input.json", spec)
        self.cmd("prepare", "--manifest", self.source / "input.json", "--out", path)
        return path

    def stage(self, path=None, draft=None):
        path = path or self.base
        flags = ["--draft-id", draft] if draft else []
        plan = self.cmd("plan", path, *flags)
        return self.cmd("stage", path, *flags, "--plan-sha256", plan["plan_sha256"], "--confirm-upload")

    def publish(self, row):
        return self.cmd("publish", row["id"], "--review-sha256", row["review_sha256"], "--confirm-publish")

    def test_api_lifecycle_and_deduplication(self):
        staged = self.stage()
        self.assertEqual(staged["phase"], "verified")
        self.assertFalse(self.remote.published)
        self.assertEqual(self.remote.contents[("100", "main.txt")], b"synthetic data")
        self.assertEqual(self.stage()["id"], "100")
        self.assertEqual(self.cmd("verify", "100")["review_sha256"], staged["review_sha256"])
        result = self.publish(staged)
        self.assertEqual(result["phase"], "published")
        self.assertEqual(result["doi"], "10.5072/example.100")
        self.assertEqual(result["concept_doi"], "10.5072/example.90")
        self.assertEqual(self.publish(staged), result)
        self.assertEqual(self.cmd("receipt", "100"), result)
        self.assertEqual(self.remote.trace.count(("POST", api.RECORDS)), 1)
        self.assertEqual(self.remote.trace.count(("POST", api.RECORDS + "/100/draft/actions/publish")), 1)
        for file in self.home.rglob("*.json"):
            self.assertNotIn(TOKEN, file.read_text(encoding="utf-8"))

    def test_reject_stale_hash_no_token_or_wrong_environment(self):
        original = self.cmd("plan", self.base)["plan_sha256"]
        args = ["stage", self.base, "--plan-sha256", original, "--confirm-upload"]
        for token in ("", "other"):
            with self.assertRaises(pkg.Refused):
                self.cmd(*args, token=token)
        with self.assertRaises(pkg.Refused):
            self.cmd("--production", *args)
        (self.base / "files/main.txt").write_bytes(b"changed")
        with self.assertRaises(pkg.Refused):
            self.cmd(*args)
        self.assertFalse(self.remote.trace)

    def test_two_separate_confirmations_and_distribution_rights(self):
        for args in (["stage", self.base, "--plan-sha256", "a" * 64],
                     ["publish", "100", "--review-sha256", "a" * 64],
                     ["stage", self.base, "--confirm-upload", "--plan-sha256", "a" * 64, "--confirm-publish"],
                     ["publish", "100", "--review-sha256", "a" * 64, "--confirm-p"]):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                self.cmd(*args)
        unconfirmed = self.make("unconfirmed", rights_confirmed=False)
        with self.assertRaises(pkg.Refused):
            self.stage(unconfirmed)
        self.assertEqual(self.remote.trace, [])

    def test_changed_draft_blocks_publication(self):
        staged = self.stage()
        original = self.remote.drafts["100"]
        for key, value in [("metadata", {**original["metadata"], "title": "edited"}),
                           ("access", {"files": "restricted", "record": "public"}),
                           ("revision_id", 9), ("parent", {"id": "other"}),
                           ("pids", {"doi": {"identifier": "10.5072/different"}})]:
            self.remote.drafts["100"] = {**original, key: value}
            with self.subTest(key=key), self.assertRaises(pkg.Refused):
                self.publish(staged)
        self.assertFalse(self.remote.published)

    def test_checksum_mismatch_or_unexpected_file_blocks(self):
        self.remote.bad_checksum = True
        with self.assertRaisesRegex(pkg.Refused, "checksum"):
            self.stage()
        self.remote.drafts["100"]["files"]["entries"]["unexpected.txt"] = {"key": "unexpected.txt"}
        with self.assertRaisesRegex(pkg.Refused, "unexpected"):
            self.cmd("verify", "100")
        self.assertFalse(self.remote.published)

    def test_reservation_before_upload_and_replan(self):
        path = self.make("reserve", doi={"mode": "reserve"})
        draft = self.stage(path)
        self.assertEqual(draft["phase"], "doi_reserved")
        self.assertEqual(draft["doi"], "10.5072/example.100")
        self.assertFalse(self.remote.contents)
        (self.source / "main.txt").write_bytes(draft["doi"].encode())
        updated = self.make("with-doi", doi={"mode": "reserve"})
        staged = self.stage(updated, draft["id"])
        self.assertEqual(self.publish(staged)["doi"], draft["doi"])
        self.assertEqual(self.remote.trace.count(("POST", api.RECORDS)), 1)

    def test_new_version_then_edit_metadata_only(self):
        first = self.publish(self.stage())
        v2 = self.make("v2", metadata={**META, "version": "2.0"})
        opts = ("new-version", first["id"], "--package", v2)
        plan = self.cmd(*opts)
        staged = self.cmd(*opts, "--confirm-upload", "--plan-sha256", plan["plan_sha256"])
        second = self.publish(staged)
        self.assertEqual(second["parent_id"], first["parent_id"])
        self.assertNotEqual(second["doi"], first["doi"])
        self.assertEqual(second["concept_doi"], first["concept_doi"])
        sent = dict(self.remote.contents)
        write(self.home / "changes.json", {"title": "Corrected archive"})
        opts = ("edit-metadata", second["id"], "--metadata", self.home / "changes.json")
        plan = self.cmd(*opts)
        staged = self.cmd(*opts, "--confirm-upload", "--plan-sha256", plan["plan_sha256"])
        draft = self.remote.drafts[second["id"]]
        self.assertTrue(draft["is_draft"] and draft["is_published"])
        self.assertEqual(self.remote.published[second["id"]]["metadata"]["title"], META["title"])
        draft["is_draft"] = False
        with self.assertRaisesRegex(pkg.Refused, "draft"):
            self.publish(staged)
        draft["is_draft"] = True
        edited = self.publish(staged)
        self.assertEqual(edited["doi"], second["doi"])
        self.assertEqual(sent, self.remote.contents)

    def test_no_blind_retry_after_unknown_create(self):
        self.remote.lost = ("POST", api.RECORDS)
        with self.assertRaises(TimeoutError):
            self.stage()
        with self.assertRaises(pkg.Refused):
            self.stage()
        self.assertEqual(self.remote.trace.count(self.remote.trace[0]), 1)

    def test_resume_after_lost_file_completion(self):
        route = ("POST", api.RECORDS + "/100/draft/files/main.txt/commit")
        self.remote.lost = route
        with self.assertRaises(TimeoutError):
            self.stage()
        self.assertEqual(self.stage()["phase"], "verified")
        self.assertEqual(self.remote.trace.count(route), 1)
        self.assertEqual(sum(m == "PUT" for m, _ in self.remote.trace), 1)

    def test_lost_publish_reconciles_using_published_record(self):
        staged = self.stage()
        route = ("POST", api.RECORDS + "/100/draft/actions/publish")
        self.remote.lost = route
        with self.assertRaises(TimeoutError):
            self.publish(staged)
        self.assertEqual(self.cmd("status", "100")["phase"], "published")
        self.assertEqual(self.publish(staged)["phase"], "published")
        self.assertEqual(self.remote.trace.count(route), 1)

    def test_interrupted_commit_pending_is_not_replayed(self):
        route = ("POST", api.RECORDS + "/100/draft/files/main.txt/commit")
        self.remote.lost = route
        with self.assertRaises(TimeoutError):
            self.stage()
        self.remote.drafts["100"]["files"]["entries"]["main.txt"]["status"] = "pending"
        with self.assertRaisesRegex(pkg.Refused, "uncertain"):
            self.stage()
        self.assertEqual(self.remote.trace.count(route), 1)

    def test_unknown_metadata_write_is_not_replayed(self):
        first = self.publish(self.stage())
        changes = self.home / "changes.json"
        write(changes, {"title": "Corrected archive"})
        opts = ("edit-metadata", first["id"], "--metadata", changes)
        args = (*opts, "--confirm-upload", "--plan-sha256", self.cmd(*opts)["plan_sha256"])
        route = ("PUT", api.RECORDS + "/100/draft")
        self.remote.lost = route
        with self.assertRaises(TimeoutError):
            self.cmd(*args)
        edited = self.remote.drafts["100"]
        edited.update(metadata=copy.deepcopy(self.remote.published["100"]["metadata"]), revision_id=1)
        with self.assertRaisesRegex(pkg.Refused, "uncertain"):
            self.cmd(*args)
        self.assertEqual(self.remote.trace.count(route), 1)

    def test_changed_custom_fields_hold_publication_pending(self):
        staged = self.stage()
        self.remote.lost = ("POST", api.RECORDS + "/100/draft/actions/publish")
        with self.assertRaises(TimeoutError):
            self.publish(staged)
        self.remote.published["100"]["custom_fields"] = {"new": "unexpected"}
        self.assertEqual(self.cmd("status", "100")["phase"], "publish_pending")

    def test_rate_limit_requires_another_review(self):
        staged = self.stage()
        self.remote.fail = (("POST", api.RECORDS + "/100/draft/actions/publish"), 429)
        with self.assertRaisesRegex(api.APIError, "Retry-After 60"):
            self.publish(staged)
        self.assertEqual(self.cmd("receipt", "100")["phase"], "needs_review")
        with self.assertRaises(pkg.Refused):
            self.publish(staged)

    def test_ambiguous_names_require_person_or_organization(self):
        with self.assertRaises(pkg.Refused):
            self.make("ambiguous", metadata={**META, "creators": [{"name": "A Person"}]})
        org = pkg.person({"type": "organizational", "name": "Group, Inc."})
        self.assertEqual(org["person_or_org"]["type"], "organizational")

    def test_explicit_files_and_freeform_dataset(self):
        (self.source / "ignored.txt").write_bytes(b"not included")
        path = self.make("dataset", metadata={**META, "upload_type": "dataset"})
        checked = self.cmd("plan", path)
        self.assertEqual(checked["plan"]["package"]["metadata"]["resource_type"]["id"], "dataset")
        self.assertEqual(len(checked["plan"]["package"]["files"]), 1)
        self.assertFalse(self.remote.trace)

    def test_input_traversal_links_and_secrets(self):
        for i, path in enumerate(["../x.txt", "/etc/passwd", ".git/config", "oauth.json", ".env"]):
            with self.assertRaises((pkg.Refused, OSError)):
                self.make(f"bad{i}", files=[path])
        (self.source / "main.txt").write_bytes(TOKEN.encode())
        with self.assertRaises(pkg.Refused):
            self.make("secret")
        if os.name == "posix":
            (self.source / "main.txt").unlink()
            (self.source / "main.txt").symlink_to(self.source / "input.json")
            with self.assertRaises(pkg.Refused):
                self.make("link")

    def test_unsafe_zip_member_and_nested_zip(self):
        for i, name in enumerate(["../escape", ".git/private", "credentials.json", "sub/file.key", "nested.zip"]):
            with zipfile.ZipFile(self.source / "private.zip", "w") as archive:
                archive.writestr(name, "synthetic")
            with self.assertRaises(pkg.Refused):
                self.make(f"unsafe{i}", files=["private.zip"])


    def test_artifact_snapshot_preserves_closure_and_pending_semantics(self):
        from tests import test_zenodo_artifact
        source = self.home / "artifact"
        source.mkdir()
        test_zenodo_artifact.MetadataTests().bundle(source)
        answers = self.home / "answers.json"
        write(answers, {"metadata": {"publication_date": "2026-01-02"}, "rights_confirmed": True})
        target = self.home / "deposit"
        self.cmd("from-artifact", "--bundle", source, "--answers", answers, "--out", target)
        result = self.cmd("plan", target)
        self.assertEqual(result["plan"]["package"]["evidence"]["semantic_status"], "pending")
        self.assertEqual((target / "files/source.zip").read_bytes(), (source / "source.zip").read_bytes())
        spec_path = target / "zenodo-submit.json"
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        spec["evidence"]["semantic_status"] = "passed"
        write(spec_path, spec)
        with self.assertRaisesRegex(pkg.Refused, "artifact evidence changed"):
            self.cmd("plan", target)
        (source / "verification-summary.json").write_bytes(b"{}")
        with self.assertRaises(pkg.Refused):
            self.cmd("from-artifact", "--bundle", source, "--out", self.home / "invalid")
        self.assertFalse(self.remote.trace)

    def test_software_and_paper_have_separate_credit(self):
        if sys.version_info < (3, 11):
            self.skipTest("TOML support requires Python 3.11")
        root = self.home / "repo"
        (root / "paper").mkdir(parents=True)
        for name, value in {"Example.lean": b"example : True := trivial\n", "lean-toolchain": b"leanprover/lean4:v4.37.0",
                            "lakefile.toml": b'[[lean_lib]]\nname="Example"\n', "lake-manifest.json": b"{}",
                            "LICENSE": b"test license", "paper/paper.pdf": b"%PDF-1.6",
                            "paper/paper.tex": b"\\begin{abstract}Offline\\end{abstract}"}.items():
            (root / name).write_bytes(value)
        write(root / "CITATION.cff", {"title": "Code", "license": "Apache-2.0", "version": "1.0",
                                      "authors": [{"family-names": "Programmer"}],
                                      "preferred-citation": {"title": "Paper", "authors": [{"family-names": "Author"}],
                                                             "doi": "10.1234/original"}})
        write(root / "formalization.yaml", {"project": {"description": "Code description"}})
        code = self.cmd("from-companion", "--repo", root, "--out", self.home / "code")
        self.assertEqual(code["metadata"]["creators"][0]["person_or_org"]["family_name"], "Programmer")
        self.assertEqual(code["evidence"]["status"], "unverified")
        self.assertIn("**unverified**", (self.home / "code/files/REPRODUCE.md").read_text(encoding="utf-8"))
        self.cmd("plan", self.home / "code")
        spec_path = self.home / "code/zenodo-submit.json"
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        spec["evidence"]["status"] = "verified"
        write(spec_path, spec)
        with self.assertRaisesRegex(pkg.Refused, "verification claim"):
            self.cmd("plan", self.home / "code")
        self.assertEqual(code["metadata"]["related_identifiers"][0]["identifier"], "10.1234/original")
        with zipfile.ZipFile(self.home / "code/files/source.zip") as archive:
            self.assertIn("Example.lean", archive.namelist())
            self.assertFalse(any(n.startswith("paper/") for n in archive.namelist()))
        paper = self.cmd("from-companion", "--repo", root, "--type", "publication-preprint",
                         "--out", self.home / "paper")
        self.assertEqual(paper["metadata"]["creators"][0]["person_or_org"]["family_name"], "Author")
        self.assertNotIn("rights", paper["metadata"])
        self.assertEqual([x["key"] for x in paper["files"]], ["paper.pdf"])
        self.assertFalse(self.remote.trace)

    def test_companion_delegates_only_local_export(self):
        write(self.source / "CITATION.cff", {"title": "Synthetic repository"})
        write(self.source / "formalization.yaml", {})
        helper = SOURCE.parent.parent / "paper-companion" / "paper_companion.py"
        command = [sys.executable, "-IB", str(helper), "zenodo", "--repo", str(self.source),
                   "--type", "dataset", "--file", "main.txt", "--out", str(self.home / "example")]
        env = runner_child_env()
        denied = subprocess.run(command + ["--confirm-upload"], env=env, capture_output=True, timeout=15)
        self.assertNotEqual(denied.returncode, 0)
        self.assertFalse((self.home / "example").exists())
        proc = subprocess.run(command, env=env, check=True, capture_output=True, timeout=15)
        result = json.loads(proc.stdout)
        self.assertFalse(result["network_required"])
        self.assertFalse(result["rights_confirmed"])
        self.assertEqual(result["status"], "needs_answers")
        self.assertEqual([x["key"] for x in result["files"]], ["main.txt"])

    def test_reservation_rate_limit_and_lost_response(self):
        path = self.make("pre", doi={"mode": "reserve"})
        route = ("POST", api.RECORDS + "/100/draft/pids/doi")
        self.remote.fail = (route, 429)
        with self.assertRaises(api.APIError):
            self.stage(path)
        self.remote.fail = None
        self.remote.lost = route
        with self.assertRaises(TimeoutError):
            self.stage(path)
        self.assertEqual(self.stage(path)["phase"], "doi_reserved")
        self.assertEqual(self.remote.trace.count(route), 2)
        self.assertEqual(self.remote.trace.count(("POST", api.RECORDS)), 1)

    def test_version_reservation_reuses_one_child(self):
        first = self.publish(self.stage())
        path = self.make("pre", doi={"mode": "reserve"}, metadata={**META, "version": "2.0"})
        opts = ("new-version", first["id"], "--package", path)
        def run(*extra):
            args = (*opts, *extra)
            approved = self.cmd(*args)["plan_sha256"]
            return self.cmd(*args, "--confirm-upload", "--plan-sha256", approved)

        reserved = run()
        self.assertEqual(reserved["phase"], "doi_reserved")
        staged = run("--draft-id", reserved["id"])
        self.assertEqual(self.publish(staged)["doi"], reserved["doi"])
        self.assertEqual(self.remote.trace.count(("POST", api.RECORDS + "/100/versions")), 1)

    def test_evidence_matches_exact_commit_and_tree(self):
        data = (self.source / "main.txt").read_bytes()
        source_digest = hashlib.sha256(b"main.txt\0" + hashlib.sha256(data).digest()).hexdigest()
        proof = self.home / "verify.json"
        commit = "b" * 40
        row = dict(commit=commit, source_sha256=source_digest, steps=dict.fromkeys(
            ("checkout", "lean", "lake_check", "comparator", "axioms", "inventory", "forbidden_tokens",
             "correspondence"), "success"))
        write(proof, row)
        paths = {Path("main.txt")}
        self.assertEqual(pkg.evidence_status(self.source, proof, commit, paths)[0], "verified")
        row["steps"]["comparator"] = "failure"
        write(proof, row)
        self.assertEqual(pkg.evidence_status(self.source, proof, commit, paths)[0], "failed")
        with self.assertRaises(pkg.Refused):
            pkg.evidence_status(self.source, proof, "c" * 40, paths)
        (self.source / "main.txt").write_bytes(b"changed")
        with self.assertRaises(pkg.Refused):
            pkg.evidence_status(self.source, proof, commit, paths)

    def test_stale_parent_and_restricted_record_blocked(self):
        record = self.publish(self.stage())
        rid = record["id"]
        opts = ("new-version", rid, "--package", self.make("update", metadata={**META, "version": "2.0"}))
        plan = self.cmd(*opts)
        self.remote.published[rid]["revision_id"] += 1
        with self.assertRaises(pkg.Refused):
            self.cmd(*opts, "--confirm-upload", "--plan-sha256", plan["plan_sha256"])
        self.remote.published[rid]["versions"]["is_latest"] = False
        with self.assertRaisesRegex(pkg.Refused, "latest"):
            self.cmd(*opts)
        self.remote.published[rid]["versions"]["is_latest"] = True
        self.remote.published[rid]["access"]["files"] = "restricted"
        with self.assertRaises(pkg.Refused):
            self.cmd(*opts)
        self.assertNotIn(("POST", api.RECORDS + "/" + rid + "/versions"), self.remote.trace)

    def test_preexisting_draft_is_left_alone(self):
        row = self.publish(self.stage())
        rid = row["id"]
        path = self.home / "edit.json"
        write(path, {"title": "another title"})
        opts = ("edit-metadata", rid, "--metadata", path)
        plan = self.cmd(*opts)
        self.remote.drafts[rid] = self.remote.published[rid]
        with self.assertRaisesRegex(pkg.Refused, "draft already exists"):
            self.cmd(*opts, "--confirm-upload", "--plan-sha256", plan["plan_sha256"])
        self.assertNotIn(("POST", api.RECORDS + "/" + rid + "/draft"), self.remote.trace)

    def test_publisher_is_in_the_reviewed_package_before_upload(self):
        plan = self.cmd("plan", self.base)["plan"]
        self.assertEqual(api.payload(plan)["metadata"]["publisher"], "Zenodo")
        for i, overrides in enumerate((
                {"metadata": {**META, "publisher": "  "}},
                {"metadata": {**META, "upload_type": "publication", "publication_type": "article"}},
                {"doi": {"mode": "existing", "identifier": "10.1234/previous"}})):
            path = self.make(f"missing-publisher-{i}", **overrides)
            with self.assertRaisesRegex(pkg.Refused, "publisher"):
                self.cmd("plan", path)
        self.assertFalse(self.remote.trace)

    def test_external_doi_preserved_and_no_new_version(self):
        path = self.make("paper", metadata={**META, "upload_type": "publication", "publisher": "Example Press"},
                         doi={"mode": "existing", "identifier": "10.1234/test-paper"})
        ready = self.stage(path)
        self.assertEqual(ready["review"]["metadata"]["publisher"], "Example Press")
        self.assertEqual(self.publish(ready)["doi"], "10.1234/test-paper")
        edit = self.home / "edit.json"
        write(edit, {"title": "Revised title"})
        plan = self.cmd("edit-metadata", ready["id"], "--metadata", edit)["plan"]
        self.assertEqual(api.payload(plan)["pids"]["doi"], {"provider": "external", "identifier": "10.1234/test-paper"})
        with self.assertRaises(pkg.Refused):
            self.cmd("new-version", ready["id"], "--package", self.make(
                "updated", metadata={**META, "upload_type": "publication", "version": "2.0"}))

    def test_published_inventory_fallback_and_reused_doi(self):
        first = self.publish(self.stage())
        original = self.remote.published[first["id"]]
        self.remote.public_inventory = original["files"].pop("entries")
        opts = ("new-version", first["id"], "--package", self.make("next", metadata={**META, "version": "2.0"}))
        plan = self.cmd(*opts)
        staged = self.cmd(*opts, "--confirm-upload", "--plan-sha256", plan["plan_sha256"])
        self.remote.drafts[staged["id"]]["pids"] = original["pids"]
        with self.assertRaisesRegex(pkg.Refused, "reused"):
            self.cmd("verify", staged["id"])
        self.assertIn(("GET", api.RECORDS + "/100/files"), self.remote.trace)

    def test_uncertain_second_transfer_cannot_be_repeated(self):
        (self.source / "second.dat").write_bytes(b"x")
        path = self.make("pair", files=["main.txt", "second.dat"])
        route = ("PUT", api.RECORDS + "/100/draft/files/second.dat/content")
        self.remote.lost = route
        with self.assertRaises(TimeoutError):
            self.stage(path)
        self.remote.drafts["100"]["files"]["entries"]["second.dat"] = {"key": "second.dat", "status": "pending"}
        with self.assertRaises(pkg.Refused):
            self.stage(path)
        self.assertEqual(self.remote.trace.count(route), 1)

    def test_rejected_create_can_be_reauthorized(self):
        for attempt, error in enumerate((429, 415), start=1):
            self.remote.fail = (("POST", api.RECORDS), error)
            with self.assertRaises(api.APIError):
                self.stage()
            self.assertEqual(self.remote.trace.count(("POST", api.RECORDS)), attempt)
        self.remote.fail = None
        self.assertEqual(self.stage()["phase"], "verified")

    def test_offline_doctor_and_parse(self):
        self.assertFalse(self.cmd("doctor", token="")["network_required"])
        self.assertFalse(self.cmd("doctor", token="")["credential_present"])
        self.assertEqual(self.cmd("choices", self.base)["choices"]["access"], ["public"])
        self.assertFalse(self.remote.trace)


class TransportTests(unittest.TestCase):
    def test_fixed_https_origins_no_redirect_or_echo(self):
        for env, host in api.HOSTS.items():
            with mock.patch.object(api.http.client, "HTTPSConnection") as factory:
                conn = factory.return_value
                response = conn.getresponse.return_value
                response.status = 302
                response.getheader.return_value = "https://other.invalid"
                with self.assertRaises(api.APIError) as caught:
                    api.Client(env, TOKEN).call("POST", api.RECORDS, {})
                self.assertNotIn(TOKEN, str(caught.exception))
                factory.assert_called_once_with(host, timeout=90, blocksize=pkg.MIB)
                conn.request.assert_called_once()
                self.assertEqual(conn.request.call_args.kwargs["headers"]["Authorization"], "Bearer " + TOKEN)
                self.assertEqual(conn.request.call_args.kwargs["headers"]["Content-Type"], "application/json")
                self.assertEqual(conn.request.call_args.kwargs["headers"]["Accept"], api.MEDIA)
                self.assertNotIn(TOKEN, conn.request.call_args.args[1])
                response.read.assert_not_called()
                response.status = 200
                response.read.return_value = json.dumps({"error": TOKEN}).encode()
                with self.assertRaisesRegex(pkg.Refused, "echoed"):
                    api.Client(env, TOKEN).call("GET", api.RECORDS)

    def test_zenodo_record_and_file_media_types(self):
        with mock.patch.object(api.http.client, "HTTPSConnection") as factory:
            conn = factory.return_value
            response = conn.getresponse.return_value
            response.status = 200
            response.getheader.return_value = None
            response.read.return_value = b"{}"
            client = api.Client("sandbox", TOKEN)
            base = "/api/records/100"
            client.call("PUT", base + "/draft", {"metadata": {}}, etag='"5"')
            self.assertEqual(conn.request.call_args.kwargs["headers"]["If-Match"], "5")
            with self.assertRaises(pkg.Refused):
                client.call("PUT", base + "/draft", {"metadata": {}}, etag='"not-a-revision"')
            self.assertEqual(conn.request.call_args.kwargs["headers"]["Content-Type"], "application/json")
            self.assertEqual(conn.request.call_args.kwargs["headers"]["Accept"], api.MEDIA)
            for suffix in ("", "/draft", "/files", "/draft/files", "/draft/files/file.txt/commit"):
                client.call("POST" if suffix.endswith("/commit") else "GET", base + suffix)
                expected = "application/json" if "/files" in suffix else api.MEDIA
                self.assertEqual(conn.request.call_args.kwargs["headers"]["Accept"], expected)

    def test_stream_binary_and_no_public_credentials(self):
        with mock.patch.object(api.http.client, "HTTPSConnection") as factory, tempfile.TemporaryFile() as f:
            conn = factory.return_value
            response = conn.getresponse.return_value
            response.status = 200
            response.getheader.return_value = None
            response.read.return_value = b"{}"
            client = api.Client("sandbox", TOKEN)
            f.write(b"x" * 1024)
            f.seek(0)
            client.call("PUT", "/api/records/1/draft/files/data.csv/content", f)
            self.assertIs(conn.request.call_args.kwargs["body"], f)
            self.assertEqual(conn.request.call_args.kwargs["headers"]["Content-Length"], "1024")
            client.call("GET", "/api/vocabularies/licenses", public=True)
            self.assertNotIn("Authorization", conn.request.call_args.kwargs["headers"])

    def test_interactive_rights_are_never_silently_granted(self):
        with mock.patch("builtins.input", side_effect=["", "auto", "no"]), contextlib.redirect_stderr(io.StringIO()):
            data = pkg.decisions({"metadata": META, "rights_confirmed": True}, None, True)
        self.assertFalse(data["rights_confirmed"])
