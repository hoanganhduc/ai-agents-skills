"""No account, HTTP traffic, persistent receipt or real submission."""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import zipfile

from installer.ai_agents_skills.runtime import RUNTIME_SOURCE_ROOT

SOURCE = RUNTIME_SOURCE_ROOT / "skills/hexagon-submit/hexagon_submit.py"
SPEC = importlib.util.spec_from_file_location("hexagon_submit", SOURCE)
hx = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hx)
TOKEN = "fixture-credential-only"
META = dict(title="Finite sums", abstract="An example.", subject="math.CO", mscCodes=["05A10"],
            authorshipMode="human", authors=[{"name": "Example Author"}], submittingContributorIndex=0,
            sponsorName="Example Author", humanUnderstanding="all", correctnessConfirmed=True,
            communityInterestConfirmed=True, citationsConfirmed=True, license="CC BY 4.0", rightsConfirmed=True)


class Backend:
    def __init__(self):
        self.trace = []
        self.rows = []
        self.meta = {}
        self.parts = {}
        self.fail = None
        self.entry = None
        self.keys = []

    def request(self, method, path, body=None, *, key=None, expected=(200,)):
        self.trace.append((method, path))
        if self.fail and path.endswith(self.fail[0]):
            _, error = self.fail
            self.fail = None
            raise error
        if key:
            self.keys.append(key)
            self.meta = json.loads(json.dumps(body))
            return {"draftId": "draft1"}
        if method == "GET":
            return {"draft": {"id": "draft1", "metadataJson": json.dumps(self.meta),
                              "entryPoint": self.entry}, "uploads": self.rows}
        if path.endswith("/uploads"):
            uid = f"up{len(self.rows) + 1}"
            self.rows.append({**body, "uploadId": uid})
            return {"upload": {"id": uid, "partSizeBytes": 64}}
        if method == "PUT":
            self.parts[path] = body
            return {}
        if path.endswith("/complete"):
            base = path.removesuffix("/complete")
            raw = b"".join(data for part, data in self.parts.items() if part.startswith(base + "/parts/"))
            self.rows[-1]["sha256"] = hashlib.sha256(raw).hexdigest()
            return {"sha256": self.rows[-1]["sha256"]}
        if path.endswith("/entry-point"):
            self.entry = body["relativePath"]
        if path.endswith("/commit"):
            return {"identifier": "2612.00123", "status": "queued"}
        return {}


class HexagonSubmissionTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.token = TOKEN
        self.remote = Backend()
        stack.enter_context(mock.patch.object(hx, "private_root", return_value=self.root))
        stack.enter_context(mock.patch.object(hx.http.client, "HTTPSConnection", side_effect=AssertionError("network")))
        self.spec = {"source": "paper.tex", "assets": ["refs.bib"], "metadata": json.loads(json.dumps(META))}
        self.manifest()
        (self.root / "paper.tex").write_bytes(b"T" * 166)
        (self.root / "refs.bib").write_bytes(b"example")

    def manifest(self):
        (self.root / "hexagon.json").write_text(json.dumps(self.spec), encoding="utf-8")

    def package(self):
        return hx.Package(self.root, self.token)

    def invoke(self, command, digest=None):
        args = [command, str(self.root)]
        if command != "plan":
            args += ["--plan-sha256", digest or self.package().sha]
        if command in ("stage", "submit"):
            args.append("--confirm-upload")
        if command in ("commit", "submit"):
            args.append("--confirm-submit")
        if command == "commit":
            args.extend(["--draft-id", "draft1"])
        with mock.patch.object(hx.Client, "request", side_effect=self.remote.request):
            return hx.run(hx.parser().parse_args(args), self.token)

    def test_explicit_uploads_and_offline_plan(self):
        (self.root / "other.tex").write_bytes(b"never upload")
        result = self.invoke("plan")
        self.assertNotIn(TOKEN, str(result))
        self.assertEqual([f["relativePath"] for f in result["plan"]["uploads"]], ["paper.tex", "refs.bib"])
        self.assertFalse(self.remote.trace)

    def test_metadata_confirmation(self):
        for key, value in (("subject", "bogus"), ("license", "unspecified"), ("mscCodes", ["999"]),
                           ("submittingContributorIndex", True), ("correctnessConfirmed", False),
                           ("humanUnderstanding", "some"), ("authors", []), ("crossListSubjects", ["math.CO"])):
            with self.subTest(key=key), self.assertRaises(hx.Refused):
                hx.validate({**META, key: value})

    def test_explicit_consent_required(self):
        for command in ("stage", "submit", "preview", "commit"):
            with self.subTest(command=command), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                hx.parser().parse_args([command, "package", "--confirm-u"])
        self.token = ""
        with self.assertRaises(hx.Refused):
            self.invoke("submit")
        self.assertFalse(self.remote.trace)

    def test_no_final_deposit_without_rights(self):
        self.spec["metadata"]["rightsConfirmed"] = False
        self.manifest()
        with self.assertRaises(hx.Refused):
            self.invoke("submit")
        self.assertFalse(self.remote.trace)
        self.assertEqual(self.invoke("stage")["phase"], "staged")

    def test_snapshot_and_identity_binding(self):
        approved = self.package().sha
        self.token = TOKEN + "-different"
        with self.assertRaises(hx.Refused):
            self.invoke("stage", approved)
        self.token = TOKEN
        (self.root / "refs.bib").write_bytes(b"modified")
        with self.assertRaises(hx.Refused):
            self.invoke("submit", approved)
        self.assertFalse(self.remote.trace)

    def test_submit_once_and_respect_part_numbering(self):
        result = self.invoke("submit")
        self.assertEqual(result["receipt"]["status"], "queued")
        self.assertEqual(self.remote.keys, [self.package().sha])
        self.assertEqual(len(self.remote.parts), 4)
        self.assertTrue(any(path.endswith("up1/parts/3") for path in self.remote.parts))
        before = list(self.remote.trace)
        self.assertEqual(self.invoke("submit"), result)
        self.assertEqual(self.remote.trace, before)
        self.assertNotIn(TOKEN, (self.root / (self.package().sha + ".json")).read_text(encoding="utf-8"))

    def test_resume_only_missing_parts(self):
        self.remote.fail = ("/parts/2", TimeoutError("interrupted"))
        with self.assertRaises(TimeoutError):
            self.invoke("stage")
        self.assertEqual(self.invoke("stage")["phase"], "staged")
        self.assertEqual(len(self.remote.keys), 1)
        self.assertEqual(sum(p.endswith("up1/parts/1") for _, p in self.remote.trace), 1)
        self.assertFalse(any(p.endswith("/commit") for _, p in self.remote.trace))

    def test_changed_draft_cannot_be_committed(self):
        self.invoke("stage")
        self.remote.meta["title"] = "remote edit"
        with self.assertRaises(hx.Refused):
            self.invoke("commit")
        self.remote.meta["title"] = META["title"]
        self.remote.rows[0]["sha256"] = "0" * 64
        with self.assertRaises(hx.Refused):
            self.invoke("commit")
        self.assertFalse(any(p.endswith("/commit") for _, p in self.remote.trace))

    def test_lost_commit_cannot_resubmit(self):
        self.remote.fail = ("/commit", TimeoutError())
        with self.assertRaises(TimeoutError):
            self.invoke("submit")
        with self.assertRaisesRegex(hx.Refused, "uncertain"):
            self.invoke("submit")
        self.assertEqual(sum(p.endswith("/commit") for _, p in self.remote.trace), 1)

    def test_missing_remote_checksums_require_another_proof(self):
        self.invoke("stage")
        self.remote.rows[0].pop("sha256")
        path = self.root / (self.package().sha + ".json")
        state = json.loads(path.read_bytes())
        state["files"]["paper.tex"].pop("sha256")
        hx.save(path, state)
        with self.assertRaisesRegex(hx.Refused, "digest"):
            self.invoke("commit")
        self.assertFalse(any(p.endswith("/commit") for _, p in self.remote.trace))

    def test_idempotent_upload_creation_after_lost_response(self):
        original = self.remote.request
        accepted = {}
        def create(method, path, body=None, **options):
            if path.endswith("/uploads"):
                key = body["relativePath"]
                if key in accepted:
                    return accepted[key]
                accepted[key] = original(method, path, body, **options)
                if key == "paper.tex":
                    raise TimeoutError()
                return accepted[key]
            return original(method, path, body, **options)
        with mock.patch.object(self.remote, "request", side_effect=create):
            with self.assertRaises(TimeoutError):
                self.invoke("submit")
            self.assertEqual(self.invoke("submit")["phase"], "committed")
        self.assertEqual(len(self.remote.rows), 2)
        self.assertEqual(len(self.remote.keys), 1)

    def test_individual_approval_flags_required(self):
        args = ["submit", "package", "--plan-sha256", "a" * 64, "--confirm-upload", "--confirm-submit"]
        hx.parser().parse_args(args)
        for flag in args[-2:]:
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                hx.parser().parse_args([arg for arg in args if arg != flag])
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                hx.parser().parse_args([arg[:11] if arg == flag else arg for arg in args])

    def test_auth_headers_and_escaped_secret_redaction(self):
        with mock.patch.object(hx.http.client, "HTTPSConnection") as https:
            response = https.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{}'
            response.getheader.return_value = '"etag-1"'
            client = hx.Client(TOKEN)
            client.request("POST", hx.BASE, META, key="a" * 64)
            client.request("GET", hx.BASE + "/d")
            client.request("POST", hx.BASE + "/d/commit")
            calls = https.return_value.request.call_args_list
            self.assertEqual(calls[0].kwargs["headers"]["Idempotency-Key"], "a" * 64)
            self.assertEqual(calls[2].kwargs["headers"]["If-Match"], '"etag-1"')
            response.read.return_value = json.dumps({"identifier": TOKEN}).replace("fixture", r"\u0066ixture").encode()
            with self.assertRaises(hx.Refused):
                client.request("GET", hx.BASE + "/d")

    def test_quota_response_keeps_staging(self):
        self.remote.fail = ("/commit", hx.ApiError(429, "3600"))
        with self.assertRaisesRegex(hx.ApiError, "Retry-After 3600"):
            self.invoke("submit")
        self.assertEqual(self.invoke("commit")["phase"], "committed")
        self.assertEqual(len(self.remote.keys), 1)

    def test_zip_entry_and_expansion(self):
        self.spec.update(source="archive.zip", assets=[], main="work/paper.tex")
        self.manifest()
        with zipfile.ZipFile(self.root / "archive.zip", "w") as archive:
            archive.writestr("work/paper.tex", "main")
            archive.writestr("work/figure.png", b"sample")
        self.invoke("stage")
        self.assertEqual(self.remote.entry, self.spec["main"])
        self.assertTrue(any(path.endswith("/expand") for _, path in self.remote.trace))
        self.remote.entry = "work/other.tex"
        with self.assertRaises(hx.Refused):
            self.invoke("commit")

    def test_reject_unsafe_and_oversized_archive_members(self):
        self.spec.update(source="archive.zip", assets=[], main="paper.tex")
        self.manifest()
        for name, value in (("../outside", b"x"), ("client.json", b"x"), ("nested.zip", b"x"),
                            ("big.csv", b"a" * (hx.MAX_TEXT + 1)), ("keys.txt", TOKEN.encode())):
            with zipfile.ZipFile(self.root / "archive.zip", "w", zipfile.ZIP_DEFLATED) as archive:
                archive.writestr("paper.tex", "main")
                archive.writestr(name, value)
            with self.subTest(name=name), self.assertRaises(hx.Refused):
                self.package()

    def test_hidden_archive_and_nested_credentials(self):
        self.spec["assets"] = ["figure.png"]
        self.manifest()
        with zipfile.ZipFile(self.root / "figure.png", "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("something", TOKEN)
        with self.assertRaises(hx.Refused):
            self.package()
        self.spec["assets"] = []
        self.spec["metadata"]["authors"][0]["access_token"] = "synthetic"
        self.manifest()
        with self.assertRaises(hx.Refused):
            self.package()

    def test_paths_and_identifier_safety(self):
        for value in ("../outside", "absolute/../input", "/x", "a\\b", ".env", "private.key", "hexagon.json"):
            with self.subTest(path=value), self.assertRaises(hx.Refused):
                hx.relative(value)
        for value in ("../x", "a?b", "foo/bar", "https://other.invalid", "%2f"):
            with self.assertRaises(hx.Refused):
                hx.identifier(value)

    def test_fixed_host_no_redirect_or_error_leak(self):
        with mock.patch.object(hx.http.client, "HTTPSConnection") as https:
            response = https.return_value.getresponse.return_value
            response.status = 302
            response.getheader.return_value = "https://else.invalid"
            with self.assertRaises(hx.ApiError) as error:
                hx.Client(TOKEN).request("POST", hx.BASE, META, key="a" * 64)
            https.assert_called_once_with("hexagonmath.org", timeout=90)
            self.assertNotIn(TOKEN, str(error.exception))
            response.read.assert_not_called()
