"""Offline Colab contract tests. No provider, real account, service or channel."""
from __future__ import annotations

import ast
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock
import zipfile

from installer.ai_agents_skills.runtime import RUNTIME_SOURCE_ROOT

sys.dont_write_bytecode = True
WORKSPACE = RUNTIME_SOURCE_ROOT / "workspace"
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from research_compute import cli, colab_backend as backend, colab_driver as driver, colab_remote as remote
from research_compute import colab_service as service, config, fanout, kaggle_backend, planner, state
from research_compute.portable_bundle import Bundle, BundleError

CPU = {"variant": "VARIANT_CPU", "shape": "SHAPE_STANDARD", "accelerator": "NONE"}
GPU = {"variant": "VARIANT_GPU", "shape": "SHAPE_STANDARD", "accelerator": "T4"}
SCRIPT = r"""set -eu
test "$CHUNK_IDX/$NUM_CHUNKS/$CORES" = 0/1/1
test -z "$(printenv KAGGLE_API_TOKEN || true)"
hash=$(sha256sum manifest.json | cut -d' ' -f1)
echo "run"
echo "diagnostic" >&2
echo "{\"manifest_sha256\":\"$hash\",\"unit\":0,\"status\":\"PASS\",\"prime_count\":4}" > "$OUT/unit-0000.json"
echo "{\"manifest_sha256\":\"$hash\",\"units\":1,\"verified\":true,\"status\":\"PASS\",\"prime_count\":4}" > "$OUT/result.json"
printf '\x00\xff\x01' > "$OUT/result.bin"
"""


class FakeColab:
    def __init__(self, path):
        self.home = path
        self.content = self.home / "content"
        self.content.mkdir()
        self.owner = "a" * 64
        self.client = {"project_id": "test-project"}
        self.tier = "SUBSCRIPTION_TIER_FREE"
        self.specs = [CPU, GPU]
        self.vm = None
        self.calls = []
        self.codes = []
        self.errors = {}
        self.hardware = {"cores": 2, "memory_mb": 8192, "disk_mb": 20000, "gpu": "Tesla T4"}

    def discover(self):
        self.calls.append("discover")
        return {"owner": self.owner, "project": self.client["project_id"], "tier": self.tier, "specs": self.specs}

    def call(self, tool, **args):
        self.calls.append(tool)
        if tool in self.errors:
            raise backend.ColabError(self.errors.pop(tool))
        if tool == "create_runtime":
            self.vm = {"name": "runtimes/" + args["runtimeId"], **args["runtime"]}
            return self.vm
        if tool == "get_runtime":
            if self.vm is None:
                raise backend.ColabError("NOT_FOUND")
            return self.vm
        if tool == "create_session":
            return {"name": args["parent"] + "/sessions/" + args["sessionId"]}
        if tool == "execute_code":
            if "print(json.dumps(hardware()))" in args["code"]:
                return {"stdout": json.dumps(self.hardware)}
            self.codes.append(args)
            options = ast.literal_eval(args["code"].splitlines()[-1][8:-1])
            remote.execute(options, root=self.content)
            return {}
        if tool == "delete_runtime":
            self.vm = None
        elif tool != "delete_session":
            raise AssertionError(tool)
        return {}

    def files(self, name, path, *, data=None, sink=None):
        target = self.home / path
        if data is not None:
            self.calls.append("upload")
            target.write_bytes(data)
        elif target.is_file():
            sink(target.read_bytes())
        else:
            raise backend.ColabError("NOT_FOUND")


def portable_inputs(count, script=SCRIPT, **fields):
    """Include both required root files in the requested file count."""
    data = {f"inputs/{i:04d}.txt": f"{i}\n".encode() for i in range(count - 2)}
    manifest = {"job_id": "example", "upload_files": ["manifest.json", "run.sh", *data], **fields}
    return {"manifest.json": json.dumps(manifest).encode(), "run.sh": script.encode(), **data}


def write_input_zip(path, members):
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, payload in members.items():
            archive.writestr(name, payload)


class PortableInputLimits(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.job = Path(temp.name).resolve() / "job"
        self.zip_path = self.job.with_suffix(".zip")
        (self.job / "inputs").mkdir(parents=True)

    def input_paths(self, members):
        for name, payload in members.items():
            (self.job / name).write_bytes(payload)
        write_input_zip(self.zip_path, members)
        return self.job, self.zip_path

    def test_explicit_colab_and_generic_file_count_boundaries(self):
        for count, backends, accepted in (
                (256, (None, "kaggle", "colab"), True),
                (257, (None, "kaggle"), False),
                (2048, ("colab",), True),
                (2049, ("colab",), False)):
            digests = set()
            for path in self.input_paths(portable_inputs(count)):
                for lane in backends:
                    with self.subTest(count=count, path=path.name, lane=lane):
                        if accepted:
                            bundle = Bundle(path, lane)
                            self.assertEqual(len(bundle.manifest["upload_files"]), count)
                            digests.add(bundle.sha256)
                        else:
                            with self.assertRaises(BundleError):
                                Bundle(path, lane)
            if accepted:
                self.assertEqual(len(digests), 1)

    def test_manifest_cannot_raise_the_automatic_route_limit(self):
        for policy in ({"backend": "colab"}, {"backends": ["colab"]}):
            for path in self.input_paths(portable_inputs(257, policy=policy)):
                with self.subTest(policy=policy, path=path.name), self.assertRaises(BundleError):
                    Bundle(path)

    def test_zip_entry_limit_includes_directory_markers(self):
        for lane, max_entries in ((None, 512), ("kaggle", 512), ("colab", 4096)):
            with self.subTest(lane=lane):
                members = portable_inputs(2)
                write_input_zip(self.zip_path, members)
                with zipfile.ZipFile(self.zip_path, "a") as archive:
                    for i in range(max_entries - len(members)):
                        archive.writestr(f"dir-{i}/", b"")
                self.assertEqual(Bundle(self.zip_path, lane).manifest["upload_files"], list(members))
                with zipfile.ZipFile(self.zip_path, "a") as archive:
                    archive.writestr("last-dir/", b"")
                with self.assertRaises(BundleError):
                    Bundle(self.zip_path, lane)

    def test_colab_aggregate_input_byte_limit(self):
        members = portable_inputs(4)
        name = "inputs/0000.txt"
        other_bytes = sum(len(payload) for key, payload in members.items() if key != name)
        members[name] = bytes(16 * 1024**2 - other_bytes)
        for path in self.input_paths(members):
            with self.subTest(path=path.name):
                self.assertEqual(len(Bundle(path, "colab").manifest["upload_files"]), 4)
        members[name] += b"x"
        for path in self.input_paths(members):
            with self.subTest(path=path.name), self.assertRaises(BundleError):
                Bundle(path, "colab")

    def test_larger_colab_input_keeps_secret_path_and_output_checks(self):
        outputs = [f"out/file-{i}.txt" for i in range(256)]
        members = portable_inputs(257, output_files=outputs)
        write_input_zip(self.zip_path, members)
        self.assertTrue(set(outputs) <= set(Bundle(self.zip_path, "colab").outputs))
        with zipfile.ZipFile(self.zip_path, "a") as archive:
            archive.writestr("../escape/", b"")
        with self.assertRaises(BundleError):
            Bundle(self.zip_path, "colab")

        members["inputs/0254.txt"] = b"api_key=synthetic-fixture"
        for path in self.input_paths(members):
            with self.subTest(path=path.name), self.assertRaisesRegex(BundleError, "sensitive"):
                Bundle(path, "colab")
        write_input_zip(self.zip_path, portable_inputs(257, output_files=outputs + ["out/extra.txt"]))
        with self.assertRaisesRegex(BundleError, "output_files"):
            Bundle(self.zip_path, "colab")


@unittest.skipUnless(sys.platform == "linux", "the Colab controller is Linux-only")
class ProviderErrorCodes(unittest.TestCase):
    def test_plain_not_found_result_counts_as_not_found(self):
        # A missing runtime comes back as HTTP 200 with a JSON-RPC result marked isError.
        raw = json.dumps({"jsonrpc": "2.0", "id": "x", "result": {"isError": True, "content": [
            {"type": "text", "text": "Requested entity was not found."}]}}).encode()
        self.assertEqual(backend._error_code(raw, 200), "NOT_FOUND")
        self.assertEqual(backend._error_code(b'{"result": {"isError": true}}', 200), "PROVIDER_ERROR")


class ColabCase(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.home = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.root = state.ensure_root(self.home / "state")
        self.job = self.home / "job"
        self.job.mkdir()
        self.api = FakeColab(self.home)
        stack.enter_context(mock.patch.object(backend, "auth_root", return_value=self.home / "test-auth"))
        self.cfg = config.load_config(config.example_config_path(WORKSPACE))
        self.cfg.colab.enabled = True
        self.cfg.broker_state_root = str(self.root)
        stack.enter_context(mock.patch.object(backend, "Colab", return_value=self.api))
        stack.enter_context(mock.patch.object(service, "active", return_value=True))
        self.notify = stack.enter_context(mock.patch.object(service, "notify", return_value=True))
        stack.enter_context(mock.patch.object(kaggle_backend, "token_present", return_value=False))
        stack.enter_context(mock.patch.object(backend, "_request", side_effect=AssertionError("network")))
        self.bundle = self.make()

    def make(self, backend_name="colab", **fields):
        manifest = {"job_id": "example", "upload_files": ["manifest.json", "run.sh"], "output_files": ["out/result.bin"],
                    "verify": {"expected_prime_count": 4}, **fields}
        (self.job / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        (self.job / "run.sh").write_text(SCRIPT, encoding="utf-8")
        return Bundle(self.job, backend_name)

    def plan(self, bundle):
        job = planner.normalize_job(bundle.job, config=self.cfg)
        return planner.plan_job(job, config=self.cfg, resources={}, state_root=self.root, bundle=bundle)

    def submit(self, bundle=None, **kw):
        bundle = bundle or self.bundle
        plan = self.plan(bundle)
        self.assertTrue(plan["accepted"], plan)
        opts = {"confirm": True, "digest": bundle.sha256, "allow_network": True, "allow_compute_units": True,
                "plan_digest": driver.review(bundle, plan, self.cfg)["plan_sha256"]}
        return driver.submit(self.root, bundle, plan, self.cfg, **{**opts, **kw})

    def run_job(self):
        return driver.process(self.root, "example", self.cfg)

    def test_local_fit_and_old_order_never_contact_colab(self):
        bundle = self.make(None, output_files=[])
        job = planner.normalize_job(bundle.job, config=self.cfg)
        result = planner.plan_job(job, config=self.cfg,
                                  resources={"cpu": {"logical_cores": 8}, "load": {"load_1m": 0}},
                                  state_root=self.root, bundle=bundle)
        self.assertEqual(result["backend"], "local")
        self.cfg.routing_order = ["local", "kaggle"]
        self.assertFalse(self.plan(self.make(None, gpu=True))["accepted"])
        self.assertFalse(self.api.calls)

    def test_auto_gpu_skips_planning_only_kaggle(self):
        bundle = self.make(None, gpu=True, output_files=[])
        with mock.patch.object(kaggle_backend, "probe", side_effect=AssertionError("Kaggle GPU is disabled")):
            result = self.plan(bundle)
        self.assertEqual(result["decision"], "colab_gpu")
        self.assertEqual([x["backend"] for x in result["routing_trail"]], ["local", "kaggle", "colab"])

    def test_binary_and_csv_match_local_input(self):
        import struct
        payload = self.job / "input.npz"
        header = b"{'descr': '|u1', 'fortran_order': False, 'shape': (3,), }"
        header += b" " * ((-len(header) - 11) % 64) + b"\n"
        with zipfile.ZipFile(payload, "w") as archive:
            archive.writestr("data.npy", b"\x93NUMPY\x01\x00" + struct.pack("<H", len(header)) + header + b"abc")
        self.make(upload_files=["manifest.json", "run.sh", "input.npz"],
                  output_files=["out/result.bin", "out/sample.npz", "out/counts.csv"])
        (self.job / "run.sh").write_text(SCRIPT + """
cp input.npz "$OUT/sample.npz"
printf 'a,b\\n1,2\\n' > "$OUT/counts.csv"
""", encoding="utf-8")
        self.submit(Bundle(self.job, "colab"))
        result = self.run_job()
        self.assertEqual(result["status"], "completed", result)
        out = Path(result["materialized_to"]) / "out"
        self.assertEqual((out / "sample.npz").read_bytes(), payload.read_bytes())
        self.assertEqual((out / "counts.csv").read_bytes(), b"a,b\n1,2\n")

    def test_kaggle_precedence_uses_guarded_account(self):
        self.cfg.kaggle_enabled = True
        with mock.patch.object(kaggle_backend, "bundle_account_ready", return_value=True) as ready:
            result = self.plan(self.make(None, output_files=[], policy={"backends": ["kaggle", "colab"]}))
        self.assertEqual(result["decision"], "kaggle")
        ready.assert_called_once()
        self.assertFalse(self.api.calls)

    def test_oversized_kaggle_source_skips_lane_before_probe(self):
        self.bundle = self.make(None, output_files=[])
        self.bundle.data = b"x" * 749900
        self.assertEqual(self.bundle.kaggle_barrier(self.cfg, False), "kaggle_source_too_large")

    def test_exact_snapshot_and_zip(self):
        path = self.home / "in.zip"
        path.write_bytes(self.bundle.data)
        self.assertEqual(Bundle(path).sha256, self.bundle.sha256)
        with zipfile.ZipFile(path, "a") as z:
            z.writestr("../escape", "x")
        with self.assertRaises(BundleError):
            Bundle(path)
        self.assertFalse((self.home / "escape").exists())

    def test_sensitive_inputs_and_paths(self):
        for name in (".netrc", "secrets/data.txt", ".ssh/key", ".env.local", "a/../data", "a//b", "id_ed25519"):
            if ".." not in name:
                (self.job / name).parent.mkdir(parents=True, exist_ok=True)
                (self.job / name).write_bytes(b"sample")
            with self.subTest(name=name), self.assertRaises(BundleError):
                self.make(upload_files=["manifest.json", "run.sh", name])
        self.make()
        for content in ("HCLOUD_TOKEN=dummy", "KAGGLE_API_TOKEN=dummy", '{"refresh_token":"dummy"}'):
            (self.job / "run.sh").write_text(content, encoding="utf-8")
            with self.assertRaises(BundleError):
                Bundle(self.job)
        (self.job / "run.sh").unlink()
        (self.job / "run.sh").symlink_to(self.job / "manifest.json")
        with self.assertRaises(BundleError):
            Bundle(self.job)

    def test_block_invalid_or_prohibited_policies_before_discovery(self):
        for fields in ({"allow_remote": False}, {"data_locality": "secret"}, {"require_network_isolation": True},
                       {"timeout_sec": 900, "core_hours": 9}):
            self.assertFalse(self.plan(self.make(**fields))["accepted"])
        for fields in ({"total_units": 2}, {"cores": True}, {"enable_internet": "false"},
                       {"policy": {"backends": ["modal"]}}, {"output_files": ["out/../x"]}):
            with self.assertRaises(BundleError):
                self.make(**fields)
        self.cfg.colab.enabled = False
        self.assertFalse(self.plan(self.bundle)["accepted"])
        self.assertFalse(self.api.calls)

    def test_cpu_gpu_and_fallback_order(self):
        self.assertEqual(self.plan(self.bundle)["decision"], "colab_cpu")
        allow = {"backends": ["kaggle", "colab"]}
        with mock.patch.object(kaggle_backend, "probe", return_value={
                "available": True, "adequate": True, "reason": "ok", "est_kernels": 1}) as probe:
            self.assertEqual(self.plan(self.make(None, policy=allow, output_files=[]))["decision"], "kaggle")
            self.assertEqual(self.plan(self.make(None, policy=allow))["decision"], "colab_cpu")
            plan = self.plan(self.make(None, gpu=True, policy=allow, output_files=[]))
            self.assertEqual(plan["decision"], "colab_gpu")
            self.assertIsNone(plan["estimated_cost_usd"])
            self.assertFalse(plan["within_auto_approve"])
            self.assertEqual(plan["runtime_spec"], GPU)
            self.assertEqual(probe.call_count, 1)
        self.api.specs = [CPU]
        self.assertFalse(self.plan(self.make(gpu=True))["accepted"])

    def test_no_service_no_provision(self):
        with mock.patch.object(service, "active", return_value=False), \
                self.assertRaisesRegex(backend.ColabError, "colab_controller_not_active"):
            self.submit()
        self.assertNotIn("create_runtime", self.api.calls)

    def test_snapshot_tampering_blocks_provisioning(self):
        record = self.submit()
        file = driver._attempt(self.root, record) / "bundle.zip"
        (self.job / "run.sh").write_text("exit 0\n", encoding="utf-8")
        file.write_bytes(Bundle(self.job).data)
        result = self.run_job()
        self.assertEqual(result["reason"], "snapshot_changed")
        self.assertNotIn("create_runtime", self.api.calls)

    def test_auto_routed_and_legacy_colab_records_reopen_generic_snapshots(self):
        for job_id in ("auto-colab", "legacy-colab"):
            members = portable_inputs(256, job_id=job_id, policy={"backends": ["colab"]},
                                      output_files=["out/result.bin"])
            path = self.home / f"{job_id}.zip"
            write_input_zip(path, members)
            record = self.submit(Bundle(path))
            self.assertEqual(record["backend"], "colab")
            self.assertIsNone(record.get("bundle_backend_pin"))
            if job_id == "legacy-colab":
                record.pop("bundle_backend_pin", None)
                state.write_json(driver.record_path(self.root, job_id), record)
            with self.subTest(job_id=job_id):
                result = driver.process(self.root, job_id, self.cfg)
                self.assertEqual(result["status"], "completed", result)
                self.assertTrue(result["verified"])

    def auto_setup(self):
        self.api.hardware["gpu"] = ""
        home = mock.patch.object(Path, "home", return_value=self.home)
        home.start()
        self.addCleanup(home.stop)
        self.run_dir = self.home / "loop"
        self.run_dir.mkdir(mode=0o700)
        self.project = self.home / "project"
        self.project.mkdir()
        self.active_row = self.home / ".local/share/ai-agents-skills/autoloop/active.d/trial.json"
        state.write_json(self.active_row, {"run_id": "trial", "loop_dir": str(self.run_dir),
                         "project_root": str(self.project), "driver": True, "pid": os.getpid(),
                         "registration_id": "abc"})
        self.write_policy()
        self.pin_loop()
        self.api.usage = lambda: {"available": True, "scope": "account", "time": time.time(),
                                  "balance_cu": 3.0, "cu_per_hour": 0.08 if self.api.vm else 0,
                                  "active_assignments": int(self.api.vm is not None)}
        state.write_json(backend._profile_path(self.api.discover(), CPU),
                         {"cu_per_hour": 0.08, "time": time.time(), "runtime_spec": CPU,
                          "elapsed_seconds": 30, "hardware": self.api.hardware, "bundle_sha256": "prior"})

    def pin_loop(self, lanes=None, **options):
        state.write_json(self.run_dir / "loop_state.json", {"status": "running", "run_id": "trial",
                                                            "created_at": "2026-03-01T10:00:00Z"})
        state.write_json(self.run_dir / "budget.json", {"max_wall_time_seconds": 0})
        state.write_json(self.run_dir / "compute_policy.json", {"allowed_services": ["colab"]})
        state.write_json(self.run_dir / "current_plan.json", {"state": "active", "plan_revision": 1, "compute_policy": {
            "allowed_services": ["colab"], "user_allowed_services": ["colab"] if lanes is None else lanes, **options}})

    def write_policy(self, **kw):
        self.policy_file = backend.auth_root() / "arl-default.json"
        state.write_json(self.policy_file, {
            "schema": "colab-arl.v1", "enabled": True, "network": True, "compute_units": True,
            "owner": self.api.owner, "project": self.api.client["project_id"], "tier": self.api.tier,
            "state_root": str(self.root), "max_job_seconds": 3600, "max_seconds_24h": 21600, **kw})

    def auto_command(self, command, *args):
        output = io.StringIO()
        path = self.project / "job.zip"
        path.write_bytes(Bundle(self.job).data)
        with contextlib.redirect_stdout(output), mock.patch.object(cli, "load_config", return_value=self.cfg), \
                mock.patch.object(cli, "load_local_resources", return_value={}), \
                mock.patch.object(cli, "modal_ready_summary", return_value={"modal_ready": False}):
            code = cli.main([command, "--bundle", str(path), "--backend", "colab",
                             "--arl-run", str(self.run_dir), *args])
        return code, json.loads(output.getvalue())

    def auto_plan(self, **fields):
        self.make(timeout_sec=fields.pop("timeout_sec", 600), allow_remote=fields.pop("allow_remote", True),
                  data_locality=fields.pop("data_locality", "public"), **fields)
        return self.auto_command("plan")

    def auto_submit(self, plan):
        return self.auto_command("submit", "--bundle-sha256", plan["bundle_sha256"],
                                 "--plan-sha256", plan["plan_sha256"])

    def test_colab_standing_policy_runs_one_bound_job_without_manual_flags(self):
        self.auto_setup()
        code, plan = self.auto_plan()
        self.assertEqual(code, 0, plan)
        self.assertTrue(plan["plan"]["within_auto_approve"])
        self.assertFalse(plan["plan"]["forecast"]["approval_required"])
        self.assertFalse(plan["notify_zulip"])
        self.assertFalse(self.auto_command("submit")[1]["ok"])
        self.assertFalse(self.auto_command("submit", "--confirm", "--allow-compute-units", "--allow-network",
                         "--bundle-sha256", plan["bundle_sha256"], "--plan-sha256", plan["plan_sha256"])[1]["ok"])
        code, record = self.auto_submit(plan)
        self.assertEqual(code, 0, record)
        self.assertEqual(record["arl_default"]["run_id"], "trial")
        self.assertEqual(self.api.calls.count("create_runtime"), 0)
        self.assertNotEqual(self.auto_plan(job_id="second")[0], 0)
        result = self.run_job()
        self.assertEqual(result["status"], "completed", result.get("reason"))
        self.assertEqual(self.api.calls.count("create_runtime"), 1)
        options = ast.literal_eval(self.api.codes[0]["code"].splitlines()[-1][8:-1])
        self.assertEqual(options["deadline"], result["deadline"])
        self.assertLess(options["timeout_sec"], 600)
        self.assertIn("delete_runtime", self.api.calls)
        self.notify.assert_not_called()
        self.assertEqual(self.auto_plan(job_id="next")[0], 0)
        with self.assertRaises(backend.ColabError):
            driver.fetch(self.root, "example", self.home)
        driver.fetch(self.root, "example", self.project)
        exported = self.project / "results/example"
        self.assertEqual((exported / "out/result.bin").read_bytes(), b"\x00\xff\x01")
        summary = json.loads((exported / "status.json").read_text(encoding="utf-8"))
        self.assertFalse({"usage", "dispatch_forecast", "owner", "project", "arl_default"} & set(summary))

    def test_colab_standing_policy_requires_host_and_loop_authority(self):
        self.auto_setup()
        for overrides in ({"enabled": False}, {"network": False}, {"compute_units": False},
                          {"max_job_seconds": 3601}, {"max_seconds_24h": 21601},
                          {"owner": "wrong"}, {"project": "wrong"}, {"tier": "wrong"}, {"state_root": "wrong"}):
            self.write_policy(**overrides)
            self.assertNotEqual(self.auto_plan()[0], 0, overrides)
        self.write_policy()
        self.policy_file.chmod(0o644)
        self.assertNotEqual(self.auto_plan()[0], 0)
        self.policy_file.chmod(0o600)
        for lanes in ([], ["local"], ["modal"]):
            self.pin_loop(lanes)
            self.assertNotEqual(self.auto_plan()[0], 0)
        self.pin_loop(forbidden_services=["colab"])
        self.assertNotEqual(self.auto_plan()[0], 0)
        self.pin_loop()
        state.write_json(self.run_dir / "compute_policy.json", {"allowed_services": []})
        self.assertNotEqual(self.auto_plan()[0], 0)
        self.assertNotIn("create_runtime", self.api.calls)

    def test_colab_standing_policy_checks_resources_forecast_and_balance(self):
        self.auto_setup()
        for overrides in ({"gpu": True}, {"timeout_sec": 3601}, {"data_locality": "secret"},
                          {"data_locality": "private"}, {"allow_remote": False},
                          {"require_network_isolation": True}):
            self.assertNotEqual(self.auto_plan(**overrides)[0], 0, overrides)
        original = self.api.usage()
        for fields in ({"available": False}, {"active_assignments": 1}, {"balance_cu": 0.01}):
            self.api.usage = lambda: {**original, **fields}
            self.assertNotEqual(self.auto_plan(timeout_sec=3600, estimated_runtime_sec=10)[0], 0, fields)
        self.api.usage = lambda: original
        backend._profile_path(self.api.discover(), CPU).unlink()
        self.assertNotEqual(self.auto_plan()[0], 0)
        self.assertNotIn("create_runtime", self.api.calls)

    def test_colab_standing_policy_rechecks_before_provision(self):
        for stop in ("STOP_REQUESTED", "disable", "balance", "revision"):
            with self.subTest(stop):
                if not hasattr(self, "run_dir"):
                    self.auto_setup()
                code, plan = self.auto_plan(job_id=stop)
                self.assertEqual(code, 0, plan)
                self.assertEqual(self.auto_submit(plan)[0], 0)
                previous = self.api.usage
                if stop == "disable":
                    self.write_policy(enabled=False)
                elif stop == "balance":
                    self.api.usage = lambda: {"available": False}
                elif stop == "revision":
                    self.pin_loop(["colab", "local"])
                else:
                    (self.run_dir / stop).touch()
                result = driver.process(self.root, stop, self.cfg)
                self.assertEqual(result["status"], "failed")
                self.assertNotIn("create_runtime", self.api.calls)
                self.write_policy()
                self.pin_loop()
                self.api.usage = previous
                (self.run_dir / "STOP_REQUESTED").unlink(missing_ok=True)

    def test_colab_standing_policy_does_not_transfer_to_manual_or_other_runs(self):
        self.auto_setup()
        original = self.auto_plan()[1]
        self.make(timeout_sec=600, data_locality="public", allow_remote=True, job_id="substituted")
        self.assertNotEqual(self.auto_submit(original)[0], 0)
        code, plan = self.auto_plan()
        self.assertEqual(code, 0)
        self.pin_loop(["colab", "local"])
        self.assertNotEqual(self.auto_submit(plan)[0], 0)
        self.pin_loop()
        self.assertEqual(self.auto_submit(plan)[0], 0)
        self.policy_file.unlink()
        self.assertEqual(self.run_job()["status"], "failed")
        self.assertNotIn("create_runtime", self.api.calls)

    def test_colab_default_stops_before_upload_if_usage_is_lost(self):
        self.auto_setup()
        code, plan = self.auto_plan()
        self.assertEqual(code, 0)
        self.assertEqual(self.auto_submit(plan)[0], 0)
        previous = self.api.usage
        self.api.usage = lambda: {"available": False} if self.api.vm else previous()
        with mock.patch.object(self.api, "files", wraps=self.api.files) as files:
            record = self.run_job()
        self.assertEqual(record["reason"], "colab_arl_runtime_cost_unconfirmed")
        self.assertIn("delete_runtime", self.api.calls)
        files.assert_not_called()

    def test_colab_default_needs_independent_pin_and_live_registration(self):
        self.auto_setup()
        (self.run_dir / "compute_policy.json").unlink()
        self.assertNotEqual(self.auto_plan()[0], 0)
        self.pin_loop()
        self.active_row.unlink()
        self.assertNotEqual(self.auto_plan()[0], 0)
        self.assertNotIn("create_runtime", self.api.calls)

    def test_colab_default_requires_active_plan_and_unspent_budget(self):
        self.auto_setup()
        for update in ({"state": "terminal"}, {"state": "needs_replan"}, {"valid_through_iteration": 0}):
            self.pin_loop()
            path = self.run_dir / "current_plan.json"
            state.write_json(path, {**state.read_json(path), **update})
            self.assertNotEqual(self.auto_plan()[0], 0)
        self.pin_loop()
        for unit in ("tokens", "iterations", "usd"):
            state.write_json(self.run_dir / "budget.json", {"max_" + unit: 5, "spent_" + unit: 5})
            self.assertNotEqual(self.auto_plan()[0], 0)
        state.write_json(self.run_dir / "budget.json", {"max_wall_time_seconds": 300})
        path = self.run_dir / "loop_state.json"
        state.write_json(path, {**state.read_json(path), "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
        self.assertNotEqual(self.auto_plan(timeout_sec=3600)[0], 0)
        code, plan = self.auto_plan(timeout_sec=200)
        self.assertEqual(code, 0)
        self.assertEqual(self.auto_submit(plan)[0], 0)
        with mock.patch.object(time, "time", return_value=time.time() + 150):
            self.assertEqual(self.run_job()["reason"], "colab_arl_insufficient_loop_time")
        self.assertNotIn("create_runtime", self.api.calls)

    def test_colab_default_recovers_after_conflict_and_rejects_gpu(self):
        self.auto_setup()
        self.assertEqual(self.auto_submit(self.auto_plan()[1])[0], 0)
        self.api.errors["create_session"] = "ALREADY_EXISTS"
        self.assertEqual(self.run_job()["status"], "reconciliation_required")
        self.api.vm = None
        record = driver.resume(self.root, "example")
        self.assertIn("released_at", record)
        self.api.hardware["gpu"] = "Tesla T4"
        code, plan = self.auto_plan(job_id="second")
        self.assertEqual(code, 0)
        self.assertEqual(self.auto_submit(plan)[0], 0)
        record = driver.process(self.root, "second", self.cfg)
        self.assertEqual(record["reason"], "colab_arl_unexpected_gpu")
        self.assertNotIn("upload", self.api.calls)
        self.assertIn("delete_runtime", self.api.calls)

    def test_registered_colab_proxy_end_to_end_offline(self):
        import importlib.util
        import subprocess
        import threading
        self.auto_setup()
        members = portable_inputs(460, SCRIPT + '\ncat inputs/*.txt > "$OUT/result.bin"\n',
                                 timeout_sec=300, allow_remote=True, data_locality="public",
                                 output_files=["out/result.bin"])
        path = self.project / "job.zip"
        write_input_zip(path, members)
        from research_compute import colab_policy
        authority = colab_policy.loop_binding(self.run_dir)
        spec = importlib.util.spec_from_file_location("test_host", RUNTIME_SOURCE_ROOT / "runners/arl_credential_broker.py")
        host = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(host)
        controller = host.CredentialState.__new__(host.CredentialState)
        controller.lock = threading.Lock()
        controller.runtime_root = controller.private_root = self.home
        controller.providers = controller.compute = {}
        controller.capabilities = {"primary": ({"colab"}, self.project)}
        controller.colab_runs = {"primary": (self.run_dir, authority)}
        (self.home / "run_skill.sh").write_bytes(b"fixture")
        (self.home / "run_skill.sh").chmod(0o700)

        def launcher(argv, **kwargs):
            self.assertEqual(argv[1], "skills/colab-research-compute/run_colab_research_compute.sh")
            out = io.StringIO()
            with contextlib.redirect_stdout(out), mock.patch.object(cli, "load_config", return_value=self.cfg), \
                    mock.patch.object(cli, "load_local_resources", return_value={}):
                code = cli.main(argv[2:])
            return subprocess.CompletedProcess(argv, code, out.getvalue(), "")

        def proxy(*args):
            with mock.patch.object(host.subprocess, "run", side_effect=launcher):
                response = controller.compute_run(
                    {"lane": "colab", "cwd": str(self.project), "arguments": list(args)}, "primary")
            self.assertEqual(response["returncode"], 0, response)
            result = json.loads(response["stdout"])
            self.assertFalse({"owner", "tier", "project", "arl_default", "usage", "dispatch_forecast"} & set(result))
            return result

        plan = proxy("plan", "--bundle", str(path))
        self.assertEqual(plan["upload_files"], list(members))
        args = ["submit", "--bundle", str(path), "--bundle-sha256", plan["bundle_sha256"],
                "--plan-sha256", plan["plan_sha256"]]
        approved = proxy(*args)
        self.assertEqual(approved["status"], "approved")
        staged = driver._attempt(self.root, approved) / "bundle.zip"
        self.assertEqual(hashlib.sha256(staged.read_bytes()).hexdigest(), plan["bundle_sha256"])
        with zipfile.ZipFile(staged) as archive:
            self.assertEqual(archive.namelist(), list(members))
        path.write_bytes(b"source replaced after approval")
        self.api.errors["execute_code"] = "UNAVAILABLE"
        paused = self.run_job()
        self.assertEqual(paused["status"], "reconciliation_required", paused)
        self.assertEqual(paused["failed_operation"], "hardware_probe")
        self.assertEqual(driver.resume(self.root, "example")["attempt_id"], approved["attempt_id"])
        self.assertEqual(self.run_job()["status"], "completed")
        self.assertEqual(proxy("status", "example")["status"], "completed")
        fetched = proxy("fetch", "example")
        self.assertEqual(fetched["status"], "completed")
        dest = Path(fetched["materialized_to"])
        self.assertEqual((dest / "manifest.json").read_bytes(), members["manifest.json"])
        self.assertTrue(state.read_json(dest / "verification.json")["verified"])
        self.assertEqual((dest / "out/result.bin").read_bytes(),
                         b"".join(payload for name, payload in members.items() if name.startswith("inputs/")))
        self.assertEqual(self.api.calls.count("upload"), 1)
        self.assertEqual(len(self.api.codes), 1)
        (self.run_dir / "compute_policy.json").unlink()
        with self.assertRaises(ValueError):
            proxy(*args)
        self.assertEqual(self.api.calls.count("create_runtime"), 1)

    def test_colab_standing_policy_rolling_window(self):
        self.auto_setup()
        now = time.time()
        for i in range(6):
            name = f"past-{i}"
            state.write_json(driver.record_path(self.root, name),
                             {"job_id": name, "status": "failed", "arl_default": {"run_id": "older"},
                              "started": now - (i+1)*3600, "released_at": now - i*3600})
        self.assertNotEqual(self.auto_plan(timeout_sec=120)[0], 0)
        oldest = driver.record_path(self.root, "past-5")
        previous = state.read_json(oldest)
        state.write_json(oldest, {**previous, "started": now - 90000, "released_at": now - 86401})
        self.assertEqual(self.auto_plan(timeout_sec=3600)[0], 0)

    def test_approval_is_specific_and_non_reusable(self):
        fingerprint = driver.review(self.bundle, self.plan(self.bundle), self.cfg)["plan_sha256"]
        self.api.owner = "b" * 64
        for fields in ({"digest": "wrong"}, {"plan_digest": fingerprint}, {"allow_network": False},
                       {"confirm": False}, {"allow_compute_units": False}):
            with self.assertRaises(backend.ColabError):
                self.submit(**fields)
        self.assertFalse(driver.record_path(self.root, "example").exists())
        self.submit()
        with self.assertRaises(backend.ColabError):
            self.submit()
        self.assertNotIn("create_runtime", self.api.calls)

    def test_real_worker_and_verified_atomic_fetch(self):
        self.submit(self.make(gpu=True))
        (self.job / "run.sh").write_text("exit 10", encoding="utf-8")
        self.assertTrue(driver.wait(self.root, "example", timeout=0)["wait_timeout"])
        def on_notify(record):
            self.assertTrue((Path(record["materialized_to"]) / "status.json").is_file())
            return True
        self.notify.side_effect = on_notify
        result = self.run_job()
        self.assertEqual(result["status"], "completed", result)
        self.assertTrue(result["verified"])
        self.assertGreater(result["resources"]["largest_child_rss_kib"], 0)
        self.assertGreaterEqual(result["resources"]["cpu_seconds"], 0)
        self.assertIsNone(self.api.vm)
        self.assertEqual(driver.wait(self.root, "example")["status"], "completed")
        fetched = Path(driver.fetch(self.root, "example", self.home / "dest")["materialized_to"])
        self.assertEqual((fetched / "out/result.bin").read_bytes(), b"\0\xff\x01")
        self.assertEqual((fetched / "stdout.txt").read_bytes(), b"run\n")
        self.assertEqual(state.read_json(fetched / "verification.json")["semantic_status"], "not_checked")
        self.run_job()
        self.notify.assert_called_once()
        self.assertEqual(len(self.api.codes), 1)
        (Path(result["materialized_to"]) / "out/result.bin").write_bytes(b"broken")
        with self.assertRaises(backend.ColabError):
            driver.fetch(self.root, "example", self.home / "other")
        self.assertFalse((self.home / "other").exists())

    def test_cancel_before_dispatch(self):
        self.submit()
        driver.cancel(self.root, "example")
        self.assertEqual(self.run_job()["status"], "cancelled")
        self.assertNotIn("create_runtime", self.api.calls)

    def test_lost_create_then_cancel_never_reissues_create(self):
        record = self.submit()
        _, runtime, _ = driver._identity(record)
        self.api.vm = {"name": runtime, "runtimeSpec": CPU}
        self.api.errors["create_runtime"] = "DEADLINE_EXCEEDED"
        self.assertEqual(self.run_job()["status"], "reconciliation_required")
        driver.cancel(self.root, "example")
        self.assertEqual(self.run_job()["status"], "cancelled")
        self.assertEqual(self.api.calls.count("create_runtime"), 1)
        self.assertNotIn("delete_session", self.api.calls)
        self.assertIsNone(self.api.vm)

    def test_persistent_missing_vm_after_lost_create_does_not_block_queue(self):
        self.submit()
        self.api.errors["create_runtime"] = "UNAVAILABLE"
        lost = self.run_job()
        driver.cancel(self.root, "example")
        for i in range(3):
            with mock.patch.object(driver.time, "time", return_value=lost["deadline"] + 700 + i * 120):
                result = self.run_job()
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(self.api.calls.count("create_runtime"), 1)
        self.assertNotIn("delete_runtime", self.api.calls)

    def test_provider_error_opening_session_releases_vm_without_upload(self):
        self.submit()
        self.api.errors["create_session"] = "PROVIDER_ERROR"
        result = self.run_job()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "PROVIDER_ERROR")
        self.assertEqual(driver.status(self.root, "example").get("failed_operation"), "create_session")
        self.assertNotIn("execute_code", self.api.calls)
        self.assertNotIn("upload", self.api.calls)
        self.assertNotIn("delete_session", self.api.calls)
        self.assertEqual(self.api.calls.count("delete_runtime"), 1)
        self.assertIsNone(self.api.vm)
        self.assertFalse(result["owned"] or result["session_owned"])
        with self.assertRaisesRegex(backend.ColabError, "new job_id"):
            driver.resume(self.root, "example")

    def test_hardware_probe_failure_clears_after_reconciliation(self):
        self.submit()
        self.api.errors["execute_code"] = "UNAVAILABLE"
        paused = self.run_job()
        self.assertEqual(paused["status"], "reconciliation_required")
        self.assertEqual(paused.get("failed_operation"), "hardware_probe")
        self.assertNotIn("upload", self.api.calls)
        driver.resume(self.root, "example")
        result = self.run_job()
        self.assertEqual(result["status"], "completed")
        self.assertNotIn("failed_operation", result)
        self.assertEqual(self.api.calls.count("create_session"), 1)
        self.assertEqual(len(self.api.codes), 1)

    def test_upload_failure_distinguished_from_session_failure(self):
        self.submit()
        with mock.patch.object(self.api, "files", side_effect=backend.ColabError("PROVIDER_ERROR")):
            result = self.run_job()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result.get("failed_operation"), "upload_bundle")
        self.assertIn("delete_session", self.api.calls)
        self.assertIsNone(self.api.vm)
        self.assertFalse(self.api.codes)

    def test_identity_conflict_deletes_nothing(self):
        self.submit()
        self.api.errors["create_session"] = "ALREADY_EXISTS"
        self.assertEqual(self.run_job()["status"], "reconciliation_required")
        self.assertNotIn("delete_session", self.api.calls)
        self.assertNotIn("delete_runtime", self.api.calls)
        self.assertNotIn("upload", self.api.calls)

    def test_manual_reconciliation_requires_original_owner_and_confirmed_absence(self):
        self.submit()
        self.api.errors["create_session"] = "ALREADY_EXISTS"
        self.assertEqual(self.run_job()["status"], "reconciliation_required")
        with self.assertRaises(backend.ColabError):
            driver.resume(self.root, "example")
        self.api.vm = None
        self.api.owner = "b" * 64
        with self.assertRaises(backend.ColabError):
            driver.resume(self.root, "example")
        self.api.owner = "a" * 64
        result = driver.resume(self.root, "example")
        self.assertEqual(result["status"], "interrupted")
        self.assertFalse(result["owned"])
        self.assertNotIn("delete_runtime", self.api.calls)
        self.assertNotIn("delete_session", self.api.calls)
        self.assertEqual(self.api.calls.count("create_runtime"), 1)

    def test_retry_release_not_execution(self):
        self.submit()
        self.api.errors["delete_runtime"] = "UNAVAILABLE"
        result = self.run_job()
        self.assertEqual(result["status"], "cleanup_pending", result)
        self.assertLessEqual(result["retry_at"] - time.time(), 60)
        driver.resume(self.root, "example")
        self.assertEqual(self.run_job()["status"], "completed")
        self.assertEqual(self.notify.call_count, 2)
        self.assertEqual(len(self.api.codes), 1)
        self.assertIsNone(self.api.vm)

    def test_invalid_result_is_failed_and_released(self):
        self.submit(self.make(verify={"expected_prime_count": 5}))
        result = self.run_job()
        self.assertEqual(result["status"], "failed", result)
        self.assertIsNone(self.api.vm)
        with self.assertRaises(backend.ColabError):
            driver.fetch(self.root, "example", None)

    def test_hardware_rechecked_before_upload(self):
        self.submit(self.make(gpu=True))
        self.api.hardware["gpu"] = "A100"
        self.assertEqual(self.run_job()["reason"], "colab_gpu_mismatch")
        self.assertNotIn("upload", self.api.calls)
        self.assertIsNone(self.api.vm)

    def test_tightening_limits_blocks_queued_gpu(self):
        self.submit(self.make(gpu=True))
        self.cfg.colab.gpu_families.clear()
        self.assertEqual(self.run_job()["status"], "failed")
        self.assertNotIn("create_runtime", self.api.calls)

    def test_cli_approval_and_control(self):
        def command(*args):
            output = io.StringIO()
            with contextlib.redirect_stdout(output), mock.patch.object(cli, "load_config", return_value=self.cfg), \
                    mock.patch.object(cli, "load_local_resources", return_value={}), \
                    mock.patch.object(cli, "modal_ready_summary", return_value={"modal_ready": False}):
                code = cli.main(list(args))
            return code, json.loads(output.getvalue())
        source = ("--bundle", str(self.job), "--backend", "colab")
        _, plan = command("plan", *source)
        self.assertEqual(command("submit", *source)[0], 1)
        code, result = command("submit", *source, "--confirm", "--allow-compute-units", "--allow-network",
                               "--bundle-sha256", plan["bundle_sha256"], "--plan-sha256", plan["plan_sha256"])
        self.assertEqual(code, 0, result)
        self.assertEqual(command("status", "example")[1]["status"], "approved")
        self.assertEqual(command("wait", "example", "--timeout", "0")[0], 1)
        self.assertTrue(command("cancel", "example")[1]["cancel_requested"])

    def test_transient_execution_reuses_all_arguments_and_lost_reply_uses_receipt(self):
        original = self.api.call
        payloads = []

        def lost_reply(tool, **kw):
            if tool == "execute_code" and "print(json.dumps(hardware()))" not in kw["code"]:
                payloads.append(kw)
                if len(payloads) == 1:
                    raise backend.ColabError("DEADLINE_EXCEEDED")
                original(tool, **kw)
                raise backend.ColabError("UNAVAILABLE")
            return original(tool, **kw)

        self.submit()
        with mock.patch.object(self.api, "call", side_effect=lost_reply), mock.patch.object(driver.time, "sleep"):
            self.assertEqual(self.run_job()["status"], "completed")
        self.assertEqual(len(payloads), 2)
        self.assertEqual(payloads[0], payloads[1])
        self.assertEqual(len(self.api.codes), 1)
        options = ast.literal_eval(self.api.codes[0]["code"].splitlines()[-1][8:-1])
        folder = self.api.content / options["id"]
        stamp = (folder / "done.json").stat().st_mtime_ns
        remote.execute(options, root=self.api.content)
        self.assertEqual(stamp, (folder / "done.json").stat().st_mtime_ns)

    def test_interrupted_download_recovers_without_rerun(self):
        self.submit()
        original = self.api.files
        def fail_on_binary(name, path, **kw):
            if path.endswith(".bin"):
                raise backend.ColabError("UNAVAILABLE")
            return original(name, path, **kw)
        with mock.patch.object(self.api, "files", side_effect=fail_on_binary):
            paused = self.run_job()
        self.assertEqual(paused["status"], "reconciliation_required")
        self.assertEqual(paused["resume_phase"], "collecting")
        with mock.patch.object(driver.time, "time", return_value=paused["retry_at"] + 1):
            self.assertEqual(self.run_job()["status"], "completed")
        self.assertEqual(len(self.api.codes), 1)

    def test_oversized_download_leaves_no_partial_file(self):
        dest = self.root / "staging/data.bin"
        (self.api.content / "data.bin").write_bytes(b"0123456789")
        with self.assertRaisesRegex(backend.ColabError, "output_too_large"):
            driver._download(self.api, "runtime", "content/data.bin", dest, 9)
        self.assertEqual(list(dest.parent.iterdir()), [])

    def test_undeclared_file_fails_and_is_never_fetched(self):
        self.submit()
        original = self.api.files
        def extra(name, path, **kw):
            if path.endswith("/done.json") and (self.api.home / path).exists():
                result = json.loads((self.api.home / path).read_bytes())
                result["files"]["../../escape"] = {}
                kw["sink"](json.dumps(result).encode())
            else:
                original(name, path, **kw)
        with mock.patch.object(self.api, "files", side_effect=extra):
            result = self.run_job()
        self.assertEqual(result["reason"], "undeclared_result")
        self.assertFalse(result["verified"])
        self.assertIsNone(self.api.vm)

    def test_fanout_never_provisions_colab(self):
        job = planner.normalize_job(self.bundle.job, config=self.cfg)
        result = fanout.plan_fanout(job, config=self.cfg, resources={}, state_root=self.root)
        self.assertFalse(result["accepted"])
        self.assertFalse(self.api.calls)

    def test_incomplete_upload_is_same_attempt_after_restart(self):
        record = self.submit()
        leaf, runtime, session = driver._identity(record)
        self.api.vm = {"name": runtime, "runtimeSpec": CPU}
        driver._save(self.root, record, "uploading", owned=True, session_owned=True,
                     started=time.time(), deadline=time.time()+180)
        result = self.run_job()
        self.assertEqual(result["status"], "completed", result)
        self.assertNotIn("create_runtime", self.api.calls)
        self.assertNotIn("create_session", self.api.calls)
        self.assertEqual(self.api.codes[0]["session"], session)
        self.assertEqual(result["runtime_name"], "runtimes/" + leaf)

    def test_credential_files_require_private_permissions(self):
        with mock.patch.object(backend, "auth_root", return_value=self.home):
            state.write_json(self.home / "client.json", {"installed": {
                "client_id": "test", "project_id": "example-app", "client_secret": "fixture"}})
            state.write_json(self.home / "oauth.json", {"owner": "a" * 64, "client_id": "test",
                                                        "refresh_token": "fixture"})
            self.assertTrue(backend.doctor(self.cfg)["configured"])
            (self.home / "oauth.json").chmod(0o644)
            self.assertFalse(backend.doctor(self.cfg)["configured"])

    def test_dispatch_rechecks_account_and_tier(self):
        self.submit()
        self.api.tier = "SUBSCRIPTION_TIER_PRO"
        self.assertEqual(self.run_job()["reason"], "colab_eligibility_changed")
        self.assertNotIn("create_runtime", self.api.calls)

    def test_cancel_during_create_skips_session_and_upload(self):
        self.submit()
        original = self.api.call
        def cancel_on_create(tool, **kw):
            reply = original(tool, **kw)
            if tool == "create_runtime":
                driver.cancel(self.root, "example")
            return reply
        with mock.patch.object(self.api, "call", side_effect=cancel_on_create):
            self.assertEqual(self.run_job()["status"], "cancelled")
        self.assertNotIn("create_session", self.api.calls)
        self.assertIsNone(self.api.vm)

    def test_legacy_config_and_offline_doctor(self):
        cfg = config.load_config(config.example_config_path(WORKSPACE))
        self.assertFalse(cfg.colab.enabled)
        self.assertIsNone(config.routing_order_error(["local", "kaggle", "modal", "hetzner", "gha"]))
        with mock.patch.object(backend, "auth_root", return_value=self.home / "missing"):
            self.assertFalse(backend.doctor(cfg)["google_contacted"])

    def test_usage_receipts_and_forecast_do_not_assume_immediate_debit(self):
        def sample(balance, rate, count):
            return {"available": True, "scope": "account", "time": time.time(),
                    "balance_cu": balance, "cu_per_hour": rate, "active_assignments": count}
        usage = mock.Mock(return_value=sample(10, 0, 0))
        self.api.usage = usage
        self.assertIsNone(self.plan(self.bundle)["estimated_compute_units"])
        self.submit()
        usage.side_effect = [sample(10, 0, 0), sample(10, 2, 1), sample(10, 0, 0)]
        result = self.run_job()
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["usage"]["observed_rate_cu_per_hour"], 2)
        self.assertEqual(result["usage"]["balance_drop_cu"], 0)
        usage.side_effect = None
        usage.return_value = sample(2.5, 1, 1)
        other = self.make(estimated_runtime_sec=1800, timeout_sec=3600)
        forecast = self.plan(other)["forecast"]
        self.assertEqual(forecast["estimated_compute_units"], 1.0)
        self.assertTrue(forecast["sufficient_at_estimate"])
        self.assertFalse(forecast["sufficient_at_wall_limit"])
        self.assertEqual(forecast["projected_account_balance_cu"], 1)
        self.assertTrue(forecast["fits_last_hardware"])
        self.assertIsNone(self.plan(self.make(gpu=True))["forecast"]["sufficient_at_estimate"])
        self.api.owner = "b" * 64
        self.assertIsNone(self.plan(other)["estimated_compute_units"])

    def test_shared_usage_is_not_a_per_job_price(self):
        report = backend.usage_summary({
            "before": {"available": True, "balance_cu": 50, "active_assignments": 1},
            "during": {"available": True, "cu_per_hour": 5, "active_assignments": 2},
            "after": {"available": True, "balance_cu": 49, "active_assignments": 1}})
        self.assertEqual(report["balance_drop_cu"], 1)
        self.assertIsNone(report["observed_rate_cu_per_hour"])

    def test_meter_failure_cannot_prevent_release(self):
        self.api.usage = mock.Mock(side_effect=backend.ColabError("UNAUTHENTICATED"))
        self.submit()
        record = self.run_job()
        self.assertEqual(record["status"], "completed")
        self.assertIsNone(self.api.vm)
        self.assertIsNone(record["usage"]["estimated_job_cu"])
        self.assertIsNone(record["usage"]["balance_drop_cu"])

    def test_gpu_memory_checked_before_upload(self):
        self.api.hardware["gpu_memory"] = [{"total_mib": 15360, "free_mib": 16384}]
        self.submit(self.make(gpu=True))
        self.assertEqual(self.run_job()["reason"], "hardware_probe_failed")
        self.assertNotIn("upload", self.api.calls)
        self.assertIsNone(self.api.vm)

    def test_controller_default_root(self):
        workspace = self.home / "runtime/workspace"
        self.cfg.broker_state_root = "../../memories/research-compute"
        root = state.ensure_root(self.cfg.state_root(workspace))
        self.assertEqual(service.unit_name(root), service.unit_name(self.cfg.state_root(workspace)))
        with mock.patch.object(service, "load_config", return_value=self.cfg), \
                mock.patch.object(service.time, "sleep", side_effect=StopIteration), self.assertRaises(StopIteration):
            service.watch(self.home / "config", workspace, root)


class TransportTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "posix", "uses the POSIX-managed Kaggle launcher")
    def test_guarded_kaggle_probe_does_not_inherit_other_providers_or_closed_fds(self):
        env = {"HOME": "/tmp", "AAS_COMPUTE_SECRETS_FILE": "test-provider-file",
               "AAS_RUNTIME_PYTHON": "/proc/self/fd/11", "HCLOUD_TOKEN": "private"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(Path, "is_file", return_value=True), \
                mock.patch.object(kaggle_backend.subprocess, "run") as call:
            call.return_value.returncode = 0
            call.return_value.stdout = json.dumps({"ok": True, "api_token_present": True,
                                                   "account": {"usable": True}, "kaggle_cli_version": {"ok": True}})
            self.assertTrue(kaggle_backend.bundle_account_ready())
            self.assertEqual(call.call_args.args[0][-1], "bootstrap")
            self.assertEqual(set(call.call_args.kwargs["env"]), {"PATH", "HOME", "AAS_COMPUTE_SECRETS_FILE"})

    def test_no_abbreviated_consent(self):
        for args in (["colab-service", "--i"], ["submit", "--bundle", "x", "--con"]):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                cli.build_parser().parse_args(args)

    def test_unsafe_proxy_refused_without_transmitting(self):
        api = object.__new__(backend.Colab)
        host = "8080-example.us-east1.prod.r.colab.dev"
        for url in ["https://googleapis.com.example.org", "http://host.googleapis.com", "https://127.0.0.1",
                    "https://example.colab.dev", "https://8080-example.us-east1.prod.colab.dev",
                    "https://8888-example.us-east1.prod.r.colab.dev", f"https://{host}.example.org",
                    f"https://prefix.{host}", f"http://{host}", f"https://@{host}", f"https://{host}:8443",
                    f"https://{host}/?token=abc", f"https://{host}/#fragment"]:
            with mock.patch.object(api, "call", return_value={
                    "name": "runtime", "connectionInfo": {"url": url, "token": "sensitive"}}), \
                    mock.patch.object(backend, "_request") as http, self.assertRaises(backend.ColabError):
                api.files("runtime", "content/x", data=b"test")
            http.assert_not_called()

    def test_colab_runtime_proxy_upload_and_download(self):
        api = object.__new__(backend.Colab)
        host = "8080-example.us-east1.prod.r.colab.dev"
        runtime = {"name": "runtimes/example", "connectionInfo": {"url": f"https://{host}", "token": "demo"}}
        with mock.patch.object(api, "call", return_value=runtime), mock.patch.object(backend, "_request") as http:
            api.files(runtime["name"], "content/input.zip", data=b"abc")
            api.files(runtime["name"], "content/result.bin", sink=io.BytesIO().write)
        put, get = http.call_args_list
        self.assertEqual(put.args, (host, "/api/contents/content/input.zip"))
        self.assertEqual(put.kwargs["method"], "PUT")
        self.assertEqual(get.args, (host, "/files/content/result.bin"))
        self.assertEqual(get.kwargs["headers"], {"X-Colab-Runtime-Proxy-Token": "demo"})
        self.assertNotIn("Authorization", put.kwargs["headers"])

    def test_proxy_put_separates_credentials(self):
        api = object.__new__(backend.Colab)
        with mock.patch.object(api, "call", return_value={
                "name": "runtime", "connectionInfo": {"url": "https://host.googleapis.com/base/", "token": "test"}}), \
                mock.patch.object(backend, "_request") as http:
            api.files("runtime", "content/x.zip", data=b"abc")
        self.assertEqual(http.call_args.args[1], "/base/api/contents/content/x.zip")
        self.assertEqual(http.call_args.kwargs["headers"], {
            "Content-Type": "application/json", "X-Colab-Runtime-Proxy-Token": "test"})

    def test_discovery_accepts_only_eligible_specs(self):
        api = object.__new__(backend.Colab)
        api.client, api.owner = {"project_id": "test-project"}, "a" * 64
        replies = [{"tier": "SUBSCRIPTION_TIER_FREE"},
                   {"runtimeSpecs": [{"key": CPU, "eligible": True}, {"key": GPU, "eligible": False}]}]
        with mock.patch.object(api, "headers", return_value={}), \
                mock.patch.object(backend, "_request", side_effect=replies) as request:
            info = api.discover()
        self.assertEqual(info["specs"], [CPU])
        self.assertEqual([x.args[1] for x in request.call_args_list],
                         ["/v1beta/subscription", "/v1beta/runtimespecs"])
        self.assertIsNone(backend.select_spec(info, config.ColabConfig(), True))

    def test_mcp_structured_content_and_text(self):
        api = object.__new__(backend.Colab)
        payload = {"name": "runtimes/example", "runtimeSpec": GPU}
        for result in [{"structuredContent": payload}, {"content": [{"text": json.dumps(payload)}]}]:
            def reply(host, path, **kwargs):
                return {"id": json.loads(kwargs["body"])["id"], "result": result}
            with mock.patch.object(api, "headers", return_value={}), mock.patch.object(backend, "_request", reply):
                self.assertEqual(api.call("get_runtime", name=payload["name"]), payload)

    def test_usage_consent_and_typed_fields(self):
        api = object.__new__(backend.Colab)
        api.credentials = {}
        with mock.patch.object(api, "headers", return_value={"Authorization": "Bearer synthetic",
                                                            "x-goog-user-project": "example"}), \
                mock.patch.object(backend, "_request") as get:
            self.assertFalse(backend.usage_snapshot(api)["available"])
            get.assert_not_called()
            api.credentials["usage"] = True
            get.return_value = {"currentBalance": 1, "consumptionRateHourly": 0.08, "assignmentsCount": 1}
            self.assertEqual(api.usage()["cu_per_hour"], 0.08)
            self.assertEqual(get.call_args.args, ("colab.research.google.com", "/tun/m/ccu-info?authuser=0"))
            self.assertNotIn("x-goog-user-project", get.call_args.kwargs["headers"])
            for bad in (float("nan"), -1, True, None, "999"):
                get.return_value["currentBalance"] = bad
                self.assertFalse(backend.usage_snapshot(api)["available"])

    def test_usage_xssi_response(self):
        with mock.patch.object(backend.http.client, "HTTPSConnection") as https:
            response = https.return_value.getresponse.return_value
            response.status = 200
            response.getheader.return_value = "application/json"
            response.read.return_value = b")]}'\n" + json.dumps({"currentBalance": 0}).encode()
            self.assertEqual(backend._request("colab.research.google.com", "/tun/m/ccu-info")["currentBalance"], 0)

    def test_http_stream_get_and_sse(self):
        with mock.patch.object(backend.http.client, "HTTPSConnection") as https:
            response = https.return_value.getresponse.return_value
            response.status = 200
            response.read.side_effect = [b"a", b"b", b""]
            chunks = []
            backend._request("example.invalid", "/files/content/x", sink=chunks.append)
            self.assertEqual(chunks, [b"a", b"b"])
            response.getheader.return_value = "text/event-stream"
            response.readline.side_effect = [b": ping\n", b'data: {"id": "request", "result": {}}\n']
            self.assertEqual(backend._request(backend.API, "/mcp")["id"], "request")
            response.getheader.return_value = "application/json"
            response.read.side_effect = [b"!" * (backend.MAX_REPLY + 1)]
            with self.assertRaisesRegex(backend.ColabError, "OVERSIZE_RESPONSE"):
                backend._request(backend.API, "/mcp")

    def test_zulip_only_and_no_remote_output_in_message(self):
        record = {"job_id": "test", "attempt_id": "attempt-001", "runtime_spec": CPU,
                  "status": "completed", "stdout": "not for transport"}
        with mock.patch.object(Path, "is_file", return_value=True), \
                mock.patch.object(service.subprocess, "run") as send:
            send.return_value.returncode = 1
            self.assertFalse(service.notify(record))
            send.assert_called_once()
            args = send.call_args.args[0]
            self.assertEqual(args[args.index("--channel") + 1], "zulip")
            self.assertEqual(send.call_args.kwargs["env"]["AAS_REMOTE_STRICT_NOTIFY_CHANNEL"], "zulip")
            self.assertNotIn(record["stdout"], str(send.call_args))

    def test_refresh_token_bound_to_account(self):
        with mock.patch.object(backend, "_credentials", return_value=(
                {"project_id": "example"}, {"owner": "account", "refresh_token": "private"})), \
                mock.patch.object(backend, "_exchange", return_value={"access_token": "private"}), \
                mock.patch.object(backend, "_owner", return_value="other"):
            with self.assertRaisesRegex(backend.ColabError, "colab_account_changed"):
                backend.Colab().headers()

    def test_mcp_envelope_and_redaction(self):
        api = object.__new__(backend.Colab)
        def request(host, path, **kwargs):
            body = json.loads(kwargs["body"])
            self.assertEqual(body["params"]["name"], "get_runtime")
            self.assertEqual((host, path), (backend.API, "/mcp"))
            return {"id": body["id"], "result": {"isError": True, "content": [{"text": "UNAVAILABLE hidden"}]}}
        with mock.patch.object(api, "headers", return_value={}), mock.patch.object(backend, "_request", request), \
                self.assertRaisesRegex(backend.ColabError, "^UNAVAILABLE$"):
            api.call("get_runtime", name="runtimes/test")
