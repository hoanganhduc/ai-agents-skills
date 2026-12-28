"""Offline, credential-free tests for the Hetzner routing lane, the local self-preservation
veto (Phase A), and the router-wide GPU policy (plan §5.1). No network call and no
provisioning: the planner cascade, the EUR budget gate, the local veto, the watchdog, and the
GPU-lane cascade are all exercised with injected load / liveness / resource snapshots. Mirrors
the subprocess / temp-workspace pattern of test_research_compute_bootstrap.
"""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True  # never write __pycache__ into the canonical runtime tree

import contextlib
import io
import json
import os
import stat
import subprocess
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from installer.ai_agents_skills.runtime import RUNTIME_SOURCE_ROOT
from tests import state_dacl_skip

WORKSPACE = RUNTIME_SOURCE_ROOT / "workspace"
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

# (a) imports clean -- a failure here fails the whole module, which is the signal.
from research_compute import budget_ledger, hetzner_backend, planner  # noqa: E402
from research_compute import state as rc_state  # noqa: E402
from research_compute import cli as broker_cli  # noqa: E402
from research_compute import config as rc_config  # noqa: E402
from research_compute import github_actions_backend as gha  # noqa: E402

# The hcloud lifecycle driver ships under the skill runtime dir; add it to the path so the
# offline driver tests can import it directly (mirrors how the wrapper wires sys.path).
SKILL_DIR = RUNTIME_SOURCE_ROOT / "skills" / "hetzner-research-compute"
if str(SKILL_DIR) not in sys.path:
    sys.path.insert(0, str(SKILL_DIR))
import hetzner_driver  # noqa: E402
import hetzner_audit  # noqa: E402
import hetzner_reaper  # noqa: E402

TEST_INSTALL_SCOPE = hetzner_driver.install_scope(mock.Mock(install_id="test-install"))
TEST_PROJECT_IDENTITY = "test-project-123"
TEST_PROJECT_SCOPE = hetzner_driver.project_scope_label(
    mock.Mock(hetzner_project_identity=TEST_PROJECT_IDENTITY)
)
TEST_HOST_PUBLIC_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestOfflineHostKey"
TEST_HOST_PRIVATE_KEY = (
    "-----BEGIN OPENSSH " + "PRIVATE KEY-----\n"
    + "TEST\n"
    + "-----END OPENSSH " + "PRIVATE KEY-----\n"
)


CONFIG_TOML = """\
install_id = "test-install"
platform = "linux"
broker_state_root = "state"
routing_order = ["local", "modal", "hetzner", "gha"]

[local]
danger_load_frac = 0.5
session_headroom_frac = 0.15
soft = 0.4
hard = 0.55
local_wall_budget_h = 2.0

[hetzner]
enabled = true
project_identity = "test-project-123"
location = "nbg1"
allowed_locations = ["nbg1", "hel1", "sin"]
image = "ubuntu-24.04"
monthly_eur_cap = 0.0
max_eur_per_job = 3.0
max_eur_per_day = 3.0
max_server_hours = 6.0
max_concurrent_servers = 2
gpu_server_types = []

[hetzner.server_types.cpx22]
vcpu = 2
ram_gb = 4
arch = "x86"
eur_per_hour = 0.0180

[hetzner.server_types.cpx62]
vcpu = 16
ram_gb = 32
arch = "x86"
eur_per_hour = 0.1550

[hetzner.server_types.ccx63]
vcpu = 48
ram_gb = 192
arch = "x86"
eur_per_hour = 1.3678
"""

# A GitHub Actions lane on top of the base config: a private repo whose worst case is 200
# Linux-equivalent minutes (10% of the 2000 included) so the cumulative-cap arithmetic is
# easy to read (cap = 60% * 2000 = 1200).
GHA_CONFIG_TOML = CONFIG_TOML + """
[gha]
enabled = true
included_minutes = 2000
max_usage_fraction = 0.60

[gha.repos.sweep]
repo = "owner/PrivateResearchRepo"
ref = "main"
workflow = "experiment.yml"
runtime = "python"
experiment = "sweep"
runner_os = "linux"
timeout_minutes = 200
max_cpu = 16
max_memory_mb = 16384
"""

CPX22 = {"name": "cpx22", "vcpu": 2, "ram_gb": 4, "arch": "x86", "eur_per_hour": 0.0180}
CPX62 = {"name": "cpx62", "vcpu": 16, "ram_gb": 32, "arch": "x86", "eur_per_hour": 0.1550}
CCX63 = {"name": "ccx63", "vcpu": 48, "ram_gb": 192, "arch": "x86", "eur_per_hour": 1.3678}

# GPU-routing config variants (plan §5.1). The reorder puts the GPU-incapable lanes
# (Hetzner has no GPU; GitHub Actions GPU is off) BEFORE Modal, so a GPU walk must skip both
# to reach Modal -- proving they are GPU-inadequate. The gpu-on variant opts GitHub Actions
# into paid larger-runner GPU.
GPU_REORDER_CONFIG_TOML = GHA_CONFIG_TOML.replace(
    'routing_order = ["local", "modal", "hetzner", "gha"]',
    'routing_order = ["local", "hetzner", "gha", "modal"]')
GHA_GPU_CONFIG_TOML = GHA_CONFIG_TOML.replace(
    "max_usage_fraction = 0.60\n", "max_usage_fraction = 0.60\ngpu_enabled = true\n")


def _with_liveness_defaults(resources: dict | None) -> dict:
    """Every offline `plan` test carries a liveness snapshot so the planner is fully
    deterministic and NEVER touches the network across the subprocess boundary: the Hetzner
    probe reads resources['liveness']['hetzner'] (default usable) instead of calling the
    real hcloud API, and Modal / GHA liveness is injected per scenario. Any lane a test
    passes in overrides the default."""
    snap = dict(resources or {})
    liveness = dict(snap.get("liveness", {}))
    liveness.setdefault("hetzner", {"usable": True, "reason": "injected-usable"})
    if "gha" in liveness:
        gha_liveness = dict(liveness["gha"])
        gha_liveness.setdefault("authenticated", True)
        gha_liveness.setdefault("repo_private", True)
        liveness["gha"] = gha_liveness
    snap["liveness"] = liveness
    return snap


def _make_workspace(tmp: Path, resources: dict | None = None, *, config_toml: str = CONFIG_TOML) -> Path:
    ws = tmp / "ws"
    (ws / "config").mkdir(parents=True)
    (ws / "config" / "research-compute.toml").write_text(config_toml, encoding="utf-8")
    (ws / ".codex_resources.json").write_text(
        json.dumps(_with_liveness_defaults(resources)), encoding="utf-8")
    return ws


def _run_broker(ws: Path, command: str, job: dict, *, token: bool = True) -> dict:
    (ws / "job.json").write_text(json.dumps(job), encoding="utf-8")
    env = dict(os.environ)
    env["OPENCLAW_WORKSPACE"] = str(ws)
    env["PYTHONPATH"] = os.pathsep.join([str(WORKSPACE), env.get("PYTHONPATH", "")])
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.pop("HCLOUD_TOKEN", None)
    if token:
        env["HCLOUD_TOKEN"] = "dummy-token-for-offline-test"
    proc = subprocess.run(
        [sys.executable, "-m", "research_compute", command, str(ws / "job.json")],
        env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def _plan(ws: Path, job: dict, *, token: bool = True) -> dict:
    return _run_broker(ws, "plan", job, token=token)


def _config(tmp: Path) -> rc_config.BrokerConfig:
    cfg = tmp / "research-compute.toml"
    cfg.write_text(CONFIG_TOML, encoding="utf-8")
    config = rc_config.load_config(cfg)
    config.hetzner_bundle_root = str(tmp.resolve())
    config.hetzner_project_identity = TEST_PROJECT_IDENTITY
    config.hetzner_reaper_lease_file = str((tmp / "reaper-lease.json").resolve())
    config.hetzner_reaper_scheduler_id = "aas-hetzner-reaper.timer"
    return config


def _gha_config(tmp: Path) -> rc_config.BrokerConfig:
    tmp.mkdir(parents=True, exist_ok=True)
    cfg = tmp / "research-compute.toml"
    cfg.write_text(GHA_CONFIG_TOML, encoding="utf-8")
    return rc_config.load_config(cfg)


def _config_text(tmp: Path, text: str) -> rc_config.BrokerConfig:
    tmp.mkdir(parents=True, exist_ok=True)
    cfg = tmp / "research-compute.toml"
    cfg.write_text(text, encoding="utf-8")
    return rc_config.load_config(cfg)


_STATE_DACL_SKIP = state_dacl_skip()

_BUNDLE_POSIX_SKIP = unittest.skipUnless(
    os.name == "posix",
    "'Hetzner bundle upload is disabled on native Windows in this release; use "
    "preflight for planning and WSL/Linux for up, push, or oneshot'",
)

_GETEUID_POSIX_SKIP = unittest.skipUnless(
    os.name == "posix",
    "models POSIX lease-ownership semantics; os.geteuid does not exist on Windows",
)


class HetznerRoutingTests(unittest.TestCase):
    def test_a_imports_clean(self) -> None:
        for mod in (planner, rc_config, hetzner_backend, budget_ledger):
            self.assertIsNotNone(mod)

    HEAVY_CPU_JOB = {"task_family": "enumeration",
                     "constraints": {"cpu": 12, "memory_mb": 8192, "parallelism": 12,
                                     "core_hours": 40, "resource_class": "cpu"}}

    @_STATE_DACL_SKIP
    def test_b_cpu_job_prefers_modal_when_available(self) -> None:
        """New routing order local>modal>hetzner>gha: a CPU-heavy job that exceeds local
        goes to Modal FIRST when Modal is account-usable, even though Hetzner is also
        available (Modal is now the preferred first offload tier)."""
        resources = {"liveness": {"modal": {"ready": True, "usable": True},
                                  "hetzner": {"usable": True}}}
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_workspace(Path(tmp), resources=resources)
            out = _plan(ws, self.HEAVY_CPU_JOB, token=True)
            self.assertTrue(out["plan"]["decision"].startswith("modal_"))

    @_STATE_DACL_SKIP
    def test_b_cpu_job_routes_to_hetzner_when_modal_unavailable(self) -> None:
        """The Modal-out-of-credits fallthrough fix: with Modal unavailable, a CPU-heavy
        job falls through order-driven to HETZNER (not straight to GHA), with a EUR cost
        estimate and no provisioning. The routing trail proves Hetzner was reached and GHA
        was never consulted."""
        resources = {"liveness": {"modal": {"ready": True, "usable": False},
                                  "hetzner": {"usable": True}}}
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_workspace(Path(tmp), resources=resources)
            out = _plan(ws, self.HEAVY_CPU_JOB, token=True)
            plan = out["plan"]
            self.assertEqual(plan["decision"], "hetzner")
            self.assertEqual(plan["server_type"], "cpx62")
            self.assertEqual(plan["budget_unit"], "eur")
            self.assertGreater(plan["estimated_cost_eur"], 0.0)
            self.assertLess(plan["estimated_cost_eur"], 3.0)
            trail = plan["routing_trail"]
            self.assertEqual(trail[0]["backend"], "modal")
            self.assertFalse(trail[0]["available"])
            self.assertEqual(trail[-1]["backend"], "hetzner")
            self.assertNotIn("gha", [t["backend"] for t in trail])
            # No provisioning artifacts: only planning state exists.
            self.assertFalse((ws / "state" / "hetzner-reservations.jsonl").exists())

    @_STATE_DACL_SKIP
    def test_submit_selected_hetzner_reports_lane_driver_handoff(self) -> None:
        resources = {"liveness": {"modal": {"ready": True, "usable": False},
                                  "hetzner": {"usable": True}}}
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_workspace(Path(tmp), resources=resources)
            result = _run_broker(ws, "submit", self.HEAVY_CPU_JOB, token=True)
            self.assertEqual(result["status"], "external_driver_required")
            self.assertEqual(result["plan"]["backend"], "hetzner")
            self.assertIn("hetzner-research-compute", result["message"])

    @_STATE_DACL_SKIP
    def test_b_falls_to_modal_without_token(self) -> None:
        """With no HCLOUD_TOKEN Hetzner is unavailable; a Modal-usable host keeps the CPU
        job on Modal (the first offload tier)."""
        resources = {"liveness": {"modal": {"ready": True, "usable": True}}}
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_workspace(Path(tmp), resources=resources)
            out = _plan(ws, self.HEAVY_CPU_JOB, token=False)
            self.assertTrue(out["plan"]["decision"].startswith("modal_"))

    @_STATE_DACL_SKIP
    def test_b_custom_remote_order_is_honored_without_false_reasoning(self) -> None:
        custom = CONFIG_TOML.replace(
            '["local", "modal", "hetzner", "gha"]',
            '["local", "hetzner", "modal", "gha"]',
            1,
        )
        self.assertNotEqual(custom, CONFIG_TOML)
        resources = {"liveness": {"modal": {"ready": True, "usable": True},
                                  "hetzner": {"usable": True}}}
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_workspace(Path(tmp), resources=resources, config_toml=custom)
            plan = _plan(ws, self.HEAVY_CPU_JOB, token=True)["plan"]
            self.assertEqual(plan["decision"], "hetzner")
            self.assertIn("configured routing order selected Hetzner", plan["reasoning_summary"])
            self.assertNotIn("Modal unavailable", plan["reasoning_summary"])

    @_STATE_DACL_SKIP
    def test_b_hetzner_liveness_unusable_falls_through_to_gha(self) -> None:
        """A per-vendor liveness probe reporting the lane unusable makes it unavailable:
        with Modal out of credits AND Hetzner's account-usable probe failing (http_401),
        a CPU job falls through both, order-driven, to GitHub Actions (under its cap)."""
        resources = {"liveness": {"modal": {"ready": True, "usable": False},
                                  "hetzner": {"usable": False, "reason": "http_401"},
                                  "gha": {"used_this_cycle": 100, "included_minutes": 2000}}}
        job = {"task_family": "enumeration", "gha_target": "sweep",
               "constraints": {"cpu": 12, "memory_mb": 8192, "parallelism": 12,
                               "core_hours": 40, "resource_class": "cpu", "matrix_cells": 1}}
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_workspace(Path(tmp), resources=resources, config_toml=GHA_CONFIG_TOML)
            out = _plan(ws, job, token=True)
            plan = out["plan"]
            self.assertEqual(plan["decision"], "gha")
            trail = {t["backend"]: t for t in plan["routing_trail"]}
            self.assertFalse(trail["modal"]["available"])
            self.assertFalse(trail["hetzner"]["available"])
            self.assertTrue(trail["gha"]["available"])

    @_STATE_DACL_SKIP
    def test_b_gha_cap_under_60pct_allows_routing(self) -> None:
        """GHA lane available while cumulative usage + job worst-case <= 60% of included:
        total at 30% (600) + a 10% job (200) = 800 <= 1200 -> routes to GHA."""
        resources = {"liveness": {"modal": {"usable": False}, "hetzner": {"usable": False},
                                  "gha": {"used_this_cycle": 600, "included_minutes": 2000}}}
        job = {"task_family": "enumeration", "gha_target": "sweep",
               "constraints": {"cpu": 12, "memory_mb": 8192, "parallelism": 12,
                               "core_hours": 40, "resource_class": "cpu", "matrix_cells": 1}}
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_workspace(Path(tmp), resources=resources, config_toml=GHA_CONFIG_TOML)
            out = _plan(ws, job, token=False)
            self.assertEqual(out["plan"]["decision"], "gha")

    @_STATE_DACL_SKIP
    def test_b_gha_cap_over_60pct_refuses_and_falls_through(self) -> None:
        """Cumulative TOTAL cap, NOT per-task: total already at 55% (1100) + a 10% job
        (200) = 1300 > 1200 makes GHA unavailable, so the lane falls through. With no other
        lane usable the heavy job is rejected -- GHA was refused and the router fails closed."""
        resources = {"liveness": {"modal": {"usable": False}, "hetzner": {"usable": False},
                                  "gha": {"used_this_cycle": 1100, "included_minutes": 2000}}}
        job = {"task_family": "enumeration", "gha_target": "sweep",
               "constraints": {"cpu": 12, "memory_mb": 8192, "parallelism": 12,
                               "core_hours": 40, "resource_class": "cpu", "matrix_cells": 1}}
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_workspace(Path(tmp), resources=resources, config_toml=GHA_CONFIG_TOML)
            out = _plan(ws, job, token=False)
            plan = out["plan"]
            self.assertEqual(plan["decision"], "rejected")
            self.assertFalse(plan["accepted"])
            self.assertIn("no_remote_lane_available", plan["risk_flags"])
            gha_entry = next(t for t in plan["routing_trail"] if t["backend"] == "gha")
            self.assertFalse(gha_entry["available"])
            self.assertIn("cap", gha_entry["reason"])

    @_STATE_DACL_SKIP
    def test_c_self_preservation_veto_falls_through_to_hetzner(self) -> None:
        """A job small enough to classify local, whose full-run load would breach the
        ceiling (w_needed > w_safe), is vetoed and re-routed order-driven. With Modal
        unavailable it lands on Hetzner; the routing trail records the local veto first and
        the chosen Hetzner lane last."""
        resources = {"cpu": {"logical_cores": 8, "physical_cores": 8},
                     "memory": {"total_gb": 16, "available_gb": 12},
                     "disk": {"available_gb": 100},
                     "gpu": {"total_gpus": 0, "available_backends": []},
                     "load": {"load_1m": 1.0},
                     "liveness": {"modal": {"usable": False}, "hetzner": {"usable": True}}}
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_workspace(Path(tmp), resources=resources)
            job = {"task_family": "generic",
                   "constraints": {"cpu": 1, "memory_mb": 1024, "parallelism": 1,
                                   "core_hours": 10}}
            out = _plan(ws, job, token=True)
            plan = out["plan"]
            self.assertEqual(plan["decision"], "hetzner")
            self.assertIn("local_self_preservation_veto", plan["risk_flags"])
            trail = plan["routing_trail"]
            self.assertEqual(trail[0]["backend"], "local")
            self.assertFalse(trail[0]["adequate"])
            self.assertIn("self_preservation_veto", trail[0]["reason"])
            self.assertEqual(trail[0]["w_safe"], 1)
            self.assertEqual(trail[0]["w_needed"], 5)
            self.assertEqual(trail[-1]["backend"], "hetzner")

    @_STATE_DACL_SKIP
    def test_c_unfallable_secret_never_offloads(self) -> None:
        """Secret-locality data that cannot run local safely (w_safe < 1) is surfaced
        (rejected), never gambled locally AND never offloaded -- even though a Hetzner
        token is present here, secret data must not leave the host."""
        resources = {"cpu": {"logical_cores": 8}, "load": {"load_1m": 2.0}}  # w_safe = 0
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_workspace(Path(tmp), resources=resources)
            job = {"task_family": "generic",
                   "constraints": {"cpu": 1, "memory_mb": 1024, "parallelism": 1,
                                   "core_hours": 10, "data_locality": "secret"}}
            out = _plan(ws, job, token=True)  # token present, yet secret must not offload
            plan = out["plan"]
            self.assertEqual(plan["decision"], "rejected")
            self.assertFalse(plan["accepted"])
            self.assertIn("unfallable_secret_local_unsafe", plan["risk_flags"])

    @_STATE_DACL_SKIP
    def test_c_secret_over_budget_runs_throttled_local(self) -> None:
        """Secret data that is load-safe but over the wall budget runs throttled-local
        (safe, not a gamble) rather than offloading."""
        resources = {"cpu": {"logical_cores": 8}, "load": {"load_1m": 1.0}}  # w_safe = 1
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_workspace(Path(tmp), resources=resources)
            job = {"task_family": "generic",
                   "constraints": {"cpu": 1, "memory_mb": 1024, "parallelism": 1,
                                   "core_hours": 10, "data_locality": "secret"}}
            out = _plan(ws, job, token=True)
            plan = out["plan"]
            self.assertEqual(plan["decision"], "local_cpu")
            self.assertIn("local_over_wall_budget", plan["risk_flags"])
            self.assertEqual(plan["local_workers"], 1)

    @_STATE_DACL_SKIP
    def test_c_heavy_secret_job_is_forced_to_safe_local(self) -> None:
        """Remote classification never overrides the global secret-locality boundary."""
        resources = {"cpu": {"logical_cores": 16}, "load": {"load_1m": 0.2},
                     "liveness": {"modal": {"ready": True, "usable": True},
                                  "hetzner": {"usable": True}}}
        job = {"task_family": "enumeration",
               "constraints": {"cpu": 12, "memory_mb": 8192, "parallelism": 12,
                               "core_hours": 40, "resource_class": "cpu",
                               "data_locality": "secret"}}
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_workspace(Path(tmp), resources=resources)
            plan = _plan(ws, job, token=True)["plan"]
            self.assertTrue(plan["accepted"])
            self.assertEqual(plan["decision"], "local_cpu")
            self.assertEqual(plan["backend"], "local")
            self.assertNotIn("modal", [t["backend"] for t in plan["routing_trail"]])
            self.assertNotIn("hetzner", [t["backend"] for t in plan["routing_trail"]])

    @_STATE_DACL_SKIP
    def test_c_secret_remote_override_is_rejected(self) -> None:
        resources = {"liveness": {"modal": {"ready": True, "usable": True}}}
        job = {"task_family": "enumeration",
               "policy": {"backend": "modal"},
               "constraints": {"cpu": 12, "memory_mb": 8192, "parallelism": 12,
                               "core_hours": 40, "data_locality": "secret"}}
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_workspace(Path(tmp), resources=resources)
            plan = _plan(ws, job, token=True)["plan"]
            self.assertFalse(plan["accepted"])
            self.assertEqual(plan["decision"], "rejected")
            self.assertIn("secret_remote_override_forbidden", plan["risk_flags"])

    @_STATE_DACL_SKIP
    def test_c_remote_disabled_rejects_explicit_gha_conflict(self) -> None:
        resources = {"liveness": {
            "gha": {"used_this_cycle": 100, "included_minutes": 2000}
        }}
        job = {"task_family": "enumeration", "gha_target": "sweep",
               "policy": {"backend": "gha", "allow_remote": False},
               "constraints": {"cpu": 4, "parallelism": 4, "core_hours": 10}}
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_workspace(Path(tmp), resources=resources, config_toml=GHA_CONFIG_TOML)
            plan = _plan(ws, job, token=False)["plan"]
            self.assertFalse(plan["accepted"])
            self.assertEqual(plan["decision"], "rejected")
            self.assertIn("remote_override_forbidden", plan["risk_flags"])

    @_STATE_DACL_SKIP
    def test_c_remote_disabled_without_override_runs_watched_local(self) -> None:
        job = {"task_family": "enumeration", "policy": {"allow_remote": False},
               "constraints": {"cpu": 4, "parallelism": 4, "core_hours": 10}}
        with tempfile.TemporaryDirectory() as tmp:
            resources = {"cpu": {"logical_cores": 16}, "load": {"load_1m": 0.2}}
            ws = _make_workspace(Path(tmp), resources=resources)
            plan = _plan(ws, job, token=False)["plan"]
            self.assertTrue(plan["accepted"])
            self.assertEqual(plan["decision"], "local_cpu")
            self.assertEqual(plan["backend"], "local")
            self.assertTrue(plan["watchdog_armed"])
            self.assertFalse(plan["remote_fallback_allowed"])

    @_STATE_DACL_SKIP
    def test_c_local_only_gpu_requests_never_downgrade_to_cpu(self) -> None:
        policies = (
            ("explicit-local", {"backend": "local", "gpu": True},
             "forced_local_gpu_unavailable"),
            ("remote-disabled", {"allow_remote": False, "gpu": True},
             "remote_disabled_gpu_requires_local_gpu"),
        )
        for label, policy, unavailable_flag in policies:
            for gpu_count in (0, 1):
                with self.subTest(policy=label, gpu_count=gpu_count), tempfile.TemporaryDirectory() as tmp:
                    resources = {"gpu": {"total_gpus": gpu_count},
                                 "cpu": {"logical_cores": 16},
                                 "load": {"load_1m": 0.2}}
                    ws = _make_workspace(Path(tmp), resources=resources)
                    job = {
                        "task_family": "generic",
                        "policy": policy,
                        "constraints": {
                            "cpu": 2,
                            "parallelism": 2,
                            "core_hours": 2,
                        },
                    }
                    plan = _plan(ws, job, token=False)["plan"]
                    if gpu_count:
                        self.assertTrue(plan["accepted"])
                        self.assertEqual(plan["decision"], "local_gpu")
                        self.assertEqual(plan["backend"], "local")
                        self.assertTrue(plan["gpu"])
                    else:
                        self.assertFalse(plan["accepted"])
                        self.assertEqual(plan["decision"], "rejected")
                        self.assertIn(unavailable_flag, plan["risk_flags"])

    @_STATE_DACL_SKIP
    def test_c_secret_gpu_requires_and_uses_only_a_local_gpu(self) -> None:
        job = {
            "task_family": "generic",
            "policy": {"gpu": True},
            "constraints": {"cpu": 2, "parallelism": 2, "core_hours": 2,
                            "data_locality": "secret"},
        }
        for gpu_count in (0, 1):
            with self.subTest(gpu_count=gpu_count), tempfile.TemporaryDirectory() as tmp:
                resources = {
                    "gpu": {"total_gpus": gpu_count},
                    "cpu": {"logical_cores": 16},
                    "load": {"load_1m": 0.2},
                    "liveness": {"modal": {"ready": True, "usable": True}},
                }
                ws = _make_workspace(Path(tmp), resources=resources)
                plan = _plan(ws, job, token=True)["plan"]
                if gpu_count:
                    self.assertTrue(plan["accepted"])
                    self.assertEqual(plan["decision"], "local_gpu")
                    self.assertFalse(plan["remote_fallback_allowed"])
                    self.assertEqual(
                        [entry["backend"] for entry in plan["routing_trail"]], ["local"]
                    )
                else:
                    self.assertFalse(plan["accepted"])
                    self.assertIn("secret_gpu_requires_local_gpu", plan["risk_flags"])

    def test_c_secret_local_boundary_never_probes_remote_lanes(self) -> None:
        """Accepted and rejected secret jobs terminate at the local trust boundary."""
        job = {
            "task_family": "generic",
            "constraints": {
                "cpu": 2,
                "parallelism": 2,
                "core_hours": 2,
                "data_locality": "secret",
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            config = _config(Path(tmp))
            fail = AssertionError("secret-local planning must not probe a remote lane")
            with (
                mock.patch.object(planner.kaggle_backend, "probe", side_effect=fail),
                mock.patch.object(planner.hetzner_backend, "probe", side_effect=fail),
                mock.patch.object(planner, "modal_lane_available", side_effect=fail),
                mock.patch.object(
                    planner.github_actions_backend, "job_adequacy", side_effect=fail
                ),
                mock.patch.object(
                    planner.github_actions_backend, "repo_ready", side_effect=fail
                ),
                mock.patch.object(
                    planner.github_actions_backend, "usage_cap_ok", side_effect=fail
                ),
            ):
                accepted = planner.plan_job(
                    job,
                    config=config,
                    resources={
                        "cpu": {"logical_cores": 16},
                        "load": {"load_1m": 0.2},
                    },
                    modal_ready=True,
                )
                rejected = planner.plan_job(
                    job,
                    config=config,
                    resources={
                        "cpu": {"logical_cores": 8},
                        "load": {"load_1m": 2.5},
                    },
                    modal_ready=True,
                )
                gpu_rejected = planner.plan_job(
                    {
                        **job,
                        "policy": {"gpu": True},
                    },
                    config=config,
                    resources={
                        "cpu": {"logical_cores": 8},
                        "load": {"load_1m": 2.5},
                        "gpu": {"total_gpus": 1},
                    },
                    modal_ready=True,
                )

        self.assertTrue(accepted["accepted"])
        self.assertEqual(accepted["decision"], "local_cpu")
        self.assertFalse(accepted["remote_fallback_allowed"])
        self.assertFalse(rejected["accepted"])
        self.assertEqual(rejected["decision"], "rejected")
        self.assertIn("unfallable_secret_local_unsafe", rejected["risk_flags"])
        self.assertFalse(gpu_rejected["accepted"])
        self.assertEqual(gpu_rejected["decision"], "rejected")
        self.assertFalse(gpu_rejected["remote_fallback_allowed"])
        self.assertEqual(gpu_rejected["routing_trail"][0]["w_safe"], 0)

    @_STATE_DACL_SKIP
    def test_c_policy_boundary_values_fail_closed_or_choose_secret(self) -> None:
        cases = (
            (
                "string-allow-remote",
                {"policy": {"allow_remote": "false"}},
                "invalid_allow_remote_policy",
            ),
            (
                "string-policy-gpu",
                {"policy": {"gpu": "false"}},
                "invalid_gpu_request",
            ),
            (
                "string-constraint-gpu",
                {"constraints": {"gpu": "false"}},
                "invalid_gpu_request",
            ),
            (
                "non-string-locality",
                {"constraints": {"data_locality": 7}},
                "invalid_data_locality",
            ),
            (
                "unknown-locality",
                {"constraints": {"data_locality": "secrt"}},
                "invalid_data_locality",
            ),
            (
                "non-string-backend",
                {"policy": {"backend": False}},
                "invalid_backend_override",
            ),
            (
                "blank-backend",
                {"policy": {"backend": "  "}},
                "invalid_backend_override",
            ),
        )
        for label, fields, risk_flag in cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as tmp:
                job = {
                    "task_family": "enumeration",
                    "constraints": {"cpu": 12, "parallelism": 12, "core_hours": 40},
                    **fields,
                }
                if "constraints" in fields:
                    job["constraints"] = {
                        "cpu": 12,
                        "parallelism": 12,
                        "core_hours": 40,
                        **fields["constraints"],
                    }
                ws = _make_workspace(Path(tmp))
                plan = _plan(ws, job, token=True)["plan"]
                self.assertFalse(plan["accepted"])
                self.assertIn(risk_flag, plan["risk_flags"])

        with tempfile.TemporaryDirectory() as tmp:
            resources = {"cpu": {"logical_cores": 16}, "load": {"load_1m": 0.2},
                         "liveness": {"modal": {"ready": True, "usable": True}}}
            job = {
                "task_family": "enumeration",
                "policy": {"data_locality": "  SeCrEt  "},
                "constraints": {"cpu": 12, "parallelism": 12, "core_hours": 40,
                                "data_locality": "public"},
            }
            ws = _make_workspace(Path(tmp), resources=resources)
            plan = _plan(ws, job, token=True)["plan"]
            self.assertTrue(plan["accepted"])
            self.assertEqual(plan["decision"], "local_cpu")
            self.assertFalse(plan["remote_fallback_allowed"])

    @_STATE_DACL_SKIP
    def test_c_explicit_gha_enforces_cap_and_gpu_capability(self) -> None:
        base = {
            "task_family": "enumeration",
            "gha_target": "sweep",
            "policy": {"backend": "gha"},
            "constraints": {"cpu": 4, "parallelism": 4, "core_hours": 10,
                            "matrix_cells": 1},
        }
        cases = (
            ("cpu-under-cap", GHA_CONFIG_TOML, 600, False, True, None),
            ("cpu-over-cap", GHA_CONFIG_TOML, 1100, False, False, "gha_unavailable"),
            ("gpu-disabled", GHA_CONFIG_TOML, 600, True, False, "gha_gpu_disabled"),
            ("gpu-enabled", GHA_GPU_CONFIG_TOML, 600, True, True, None),
        )
        for label, config_text, used, gpu, accepted, risk_flag in cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as tmp:
                job = json.loads(json.dumps(base))
                if gpu:
                    job["policy"]["gpu"] = True
                resources = {"gpu": {"total_gpus": 0}, "liveness": {
                    "gha": {"used_this_cycle": used, "included_minutes": 2000}
                }}
                ws = _make_workspace(
                    Path(tmp), resources=resources, config_toml=config_text
                )
                plan = _plan(ws, job, token=False)["plan"]
                self.assertEqual(plan["accepted"], accepted)
                if accepted:
                    self.assertEqual(plan["decision"], "gha")
                    self.assertEqual(plan["backend"], "gha")
                    self.assertEqual(plan["gpu"], gpu)
                else:
                    self.assertEqual(plan["decision"], "rejected")
                    self.assertIn(risk_flag, plan["risk_flags"])

    @_STATE_DACL_SKIP
    def test_c_explicit_gha_enforces_registered_runner_envelope(self) -> None:
        default_runner = GHA_CONFIG_TOML.replace("max_cpu = 16\n", "").replace(
            "max_memory_mb = 16384\n", ""
        )
        self.assertNotEqual(default_runner, GHA_CONFIG_TOML)
        cases = (
            (
                "parallelism-over-runner-cpu",
                GHA_CONFIG_TOML,
                {"cpu": 1, "parallelism": 17, "core_hours": 1},
                "CPU/parallelism",
            ),
            (
                "requested-runtime-over-target-timeout",
                GHA_CONFIG_TOML,
                {"cpu": 4, "parallelism": 4, "core_hours": 1,
                 "timeout_sec": 200 * 60 + 1},
                "requested timeout",
            ),
            (
                "core-hours-over-target-timeout",
                GHA_CONFIG_TOML,
                {"cpu": 4, "parallelism": 4, "core_hours": 20},
                "core-hours",
            ),
            (
                "default-runner-high-cpu",
                default_runner,
                {"cpu": 3, "parallelism": 3, "core_hours": 1},
                "CPU/parallelism",
            ),
            (
                "default-runner-high-memory",
                default_runner,
                {"cpu": 2, "parallelism": 2, "memory_mb": 8192,
                 "core_hours": 1},
                "memory",
            ),
        )
        for label, config_text, constraints, reason_fragment in cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as tmp:
                job = {
                    "task_family": "enumeration",
                    "gha_target": "sweep",
                    "policy": {"backend": "gha"},
                    "constraints": constraints,
                }
                resources = {"liveness": {"gha": {
                    "authenticated": True,
                    "repo_private": True,
                    "used_this_cycle": 100,
                    "included_minutes": 2000,
                }}}
                ws = _make_workspace(
                    Path(tmp), resources=resources, config_toml=config_text
                )
                plan = _plan(ws, job, token=False)["plan"]
                self.assertFalse(plan["accepted"])
                self.assertEqual(plan["decision"], "rejected")
                self.assertIn("gha_inadequate", plan["risk_flags"])
                self.assertIn(reason_fragment, plan["routing_trail"][0]["reason"])

    @_STATE_DACL_SKIP
    def test_c_explicit_gha_uses_payload_core_hours_for_adequacy(self) -> None:
        thirty_minute_target = GHA_CONFIG_TOML.replace(
            "timeout_minutes = 200", "timeout_minutes = 30"
        )
        self.assertNotEqual(thirty_minute_target, GHA_CONFIG_TOML)
        job = {
            "task_family": "enumeration",
            "gha_target": "sweep",
            "policy": {"backend": "gha"},
            "payload": {"parameters": {"core_hours": 500}},
            "constraints": {"cpu": 2, "parallelism": 2},
        }
        resources = {"liveness": {"gha": {
            "authenticated": True,
            "repo_private": True,
            "used_this_cycle": 100,
            "included_minutes": 2000,
        }}}
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_workspace(
                Path(tmp), resources=resources, config_toml=thirty_minute_target
            )
            plan = _plan(ws, job, token=False)["plan"]
        self.assertFalse(plan["accepted"])
        self.assertIn("gha_inadequate", plan["risk_flags"])
        self.assertIn("500 core-hours", plan["routing_trail"][0]["reason"])

    @_STATE_DACL_SKIP
    def test_c_explicit_gha_rejects_public_repo_snapshot(self) -> None:
        job = {
            "task_family": "enumeration",
            "gha_target": "sweep",
            "policy": {"backend": "gha"},
            "constraints": {"cpu": 4, "parallelism": 4, "core_hours": 1},
        }
        resources = {"liveness": {"gha": {
            "authenticated": True,
            "repo_private": False,
            "used_this_cycle": 100,
            "included_minutes": 2000,
        }}}
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_workspace(
                Path(tmp), resources=resources, config_toml=GHA_CONFIG_TOML
            )
            plan = _plan(ws, job, token=False)["plan"]
        self.assertFalse(plan["accepted"])
        self.assertEqual(plan["decision"], "rejected")
        self.assertIn("gha_unavailable", plan["risk_flags"])
        self.assertEqual(plan["routing_trail"][0]["reason"], "gha_repo_not_private")

    @_STATE_DACL_SKIP
    def test_c_explicit_hetzner_gpu_pin_is_rejected(self) -> None:
        job = {
            "task_family": "generic",
            "policy": {"backend": "hetzner", "gpu": True},
            "constraints": {"cpu": 2, "parallelism": 2, "core_hours": 2},
        }
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_workspace(Path(tmp), resources={"gpu": {"total_gpus": 0}})
            plan = _plan(ws, job, token=True)["plan"]
            self.assertFalse(plan["accepted"])
            self.assertIn("hetzner_gpu_unsupported", plan["risk_flags"])

    def test_c_explicit_remote_pins_do_not_probe_unrelated_providers(self) -> None:
        job = {
            "task_family": "enumeration",
            "constraints": {"cpu": 12, "memory_mb": 8192, "parallelism": 12,
                            "core_hours": 40},
        }
        resources = {"liveness": {"modal": {"ready": True, "usable": True},
                                  "hetzner": {"usable": True}}}
        with tempfile.TemporaryDirectory() as tmp:
            config = _config(Path(tmp))
            selected_hetzner = {
                "backend": "hetzner",
                "available": True,
                "adequate": True,
                "server_spec": CPX62,
                "est_cost": 0.5,
                "est_wall_h": 2.0,
                "within_auto_approve": True,
                "reason": "available",
            }
            with mock.patch.object(
                planner.hetzner_backend, "probe", return_value=selected_hetzner
            ), mock.patch.object(
                planner.kaggle_backend,
                "probe",
                side_effect=AssertionError("unrelated Kaggle probe"),
            ), mock.patch.object(
                planner,
                "modal_lane_available",
                side_effect=AssertionError("unrelated Modal probe"),
            ):
                hetzner_plan = planner.plan_job(
                    {**job, "policy": {"backend": "hetzner"}},
                    config=config,
                    resources=resources,
                    modal_ready=True,
                )
            self.assertEqual(hetzner_plan["decision"], "hetzner")

            with mock.patch.object(
                planner.hetzner_backend,
                "probe",
                side_effect=AssertionError("unrelated Hetzner probe"),
            ), mock.patch.object(
                planner.kaggle_backend,
                "probe",
                side_effect=AssertionError("unrelated Kaggle probe"),
            ), mock.patch.object(
                planner, "modal_lane_available", return_value=(True, "available")
            ):
                modal_plan = planner.plan_job(
                    {**job, "policy": {"backend": "modal"}},
                    config=config,
                    resources=resources,
                    modal_ready=True,
                )
            self.assertTrue(modal_plan["decision"].startswith("modal_"))

    @_STATE_DACL_SKIP
    def test_c_invalid_backend_override_is_rejected(self) -> None:
        job = {"task_family": "enumeration", "policy": {"backend": "bogus"},
               "constraints": {"cpu": 12, "memory_mb": 8192,
                               "parallelism": 12, "core_hours": 40}}
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_workspace(Path(tmp))
            plan = _plan(ws, job, token=True)["plan"]
            self.assertFalse(plan["accepted"])
            self.assertEqual(plan["decision"], "rejected")
            self.assertIn("invalid_backend_override", plan["risk_flags"])

    @_STATE_DACL_SKIP
    def test_c_local_only_order_never_falls_open_to_modal(self) -> None:
        local_only = CONFIG_TOML.replace(
            'routing_order = ["local", "modal", "hetzner", "gha"]',
            'routing_order = ["local"]',
        )
        resources = {"liveness": {"modal": {"ready": True, "usable": True}}}
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_workspace(Path(tmp), resources=resources, config_toml=local_only)
            plan = _plan(ws, self.HEAVY_CPU_JOB, token=True)["plan"]
            self.assertFalse(plan["accepted"])
            self.assertEqual(plan["decision"], "rejected")
            self.assertIn("no_remote_lane_available", plan["risk_flags"])

    @_STATE_DACL_SKIP
    def test_c_invalid_routing_order_is_rejected(self) -> None:
        cases = (
            '["local", "bogus"]',
            '["local", "modal", "modal"]',
            '["modal", "local"]',
            '["modal"]',
            '[]',
        )
        for configured in cases:
            with self.subTest(routing_order=configured), tempfile.TemporaryDirectory() as tmp:
                config_toml = CONFIG_TOML.replace(
                    '["local", "modal", "hetzner", "gha"]', configured, 1
                )
                ws = _make_workspace(Path(tmp), config_toml=config_toml)
                plan = _plan(ws, self.HEAVY_CPU_JOB, token=True)["plan"]
                self.assertFalse(plan["accepted"])
                self.assertEqual(plan["decision"], "rejected")
                self.assertIn("invalid_routing_order", plan["risk_flags"])

    @_STATE_DACL_SKIP
    def test_c_forced_local_keeps_watchdog_armed(self) -> None:
        """Phase A deviation 3 (plan section 6): an explicit backend=local override skips the
        PRE-LAUNCH veto but keeps the RUNTIME load-watchdog armed, so a forced-local run can
        still checkpoint and abort on a load breach without violating its no-remote hard pin.
        The requested width is above the safe ceiling, so the plan is accepted only at the
        computed safe width with watchdog_armed set."""
        resources = {"cpu": {"logical_cores": 8}, "load": {"load_1m": 1.0}}
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_workspace(Path(tmp), resources=resources)
            job = {"task_family": "generic", "policy": {"backend": "local"},
                   "constraints": {"cpu": 4, "parallelism": 4, "core_hours": 100}}
            out = _plan(ws, job, token=False)
            plan = out["plan"]
            self.assertEqual(plan["decision"], "local_cpu")
            self.assertTrue(plan["accepted"])
            self.assertTrue(plan["forced_local"])
            self.assertTrue(plan["watchdog_armed"])
            self.assertFalse(plan["remote_fallback_allowed"])
            self.assertEqual(plan["local_workers"], 1)
            self.assertLess(plan["local_workers"], 4)

    @_STATE_DACL_SKIP
    def test_c_local_only_policies_reject_when_no_worker_is_safe(self) -> None:
        resources = {"cpu": {"logical_cores": 8}, "load": {"load_1m": 3.5}}
        cases = (
            ({"backend": "local"}, "forced_local_load_unsafe"),
            ({"allow_remote": False}, "remote_disabled_local_unsafe"),
        )
        for policy, risk_flag in cases:
            with self.subTest(policy=policy), tempfile.TemporaryDirectory() as tmp:
                ws = _make_workspace(Path(tmp), resources=resources)
                job = {"task_family": "generic", "policy": policy,
                       "constraints": {"cpu": 100, "parallelism": 100,
                                       "core_hours": 100}}
                plan = _plan(ws, job, token=False)["plan"]
                self.assertFalse(plan["accepted"])
                self.assertIn(risk_flag, plan["risk_flags"])
                self.assertFalse(plan["remote_fallback_allowed"])

    def test_d_budget_gate_fail_closed_over_cap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = _config(Path(tmp))
            state = Path(tmp) / "state"
            # CCX63 worst case = 1.3678 * ceil(6) + 0.01 = 8.22 EUR > 3.0 per-job cap.
            with self.assertRaises(hetzner_backend.HetznerBudgetError):
                hetzner_backend.budget_gate(job_id="j-over", server_spec=CCX63,
                                            config=config, state_root=state)
            # Fail-closed: nothing was reserved.
            self.assertEqual(budget_ledger.outstanding(state, "hetzner"), 0.0)

    @_STATE_DACL_SKIP
    def test_d_budget_gate_reserves_eur_within_cap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = _config(Path(tmp))
            state = Path(tmp) / "state"
            res = hetzner_backend.budget_gate(job_id="j-ok", server_spec=CPX62,
                                              config=config, state_root=state)
            self.assertTrue(res["ok"])
            self.assertGreater(res["reserved"], 0.0)
            ledger = state / "hetzner-reservations.jsonl"
            self.assertTrue(ledger.exists())
            row = json.loads(ledger.read_text(encoding="utf-8").splitlines()[0])
            self.assertEqual(row["unit"], "eur")
            # A second reservation that would exceed the daily cap is refused.
            with self.assertRaises(hetzner_backend.HetznerBudgetError):
                for i in range(20):
                    hetzner_backend.budget_gate(job_id=f"j-day-{i}", server_spec=CPX62,
                                                config=config, state_root=state)

    def test_d_concurrent_server_cap_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = _config(Path(tmp))
            state = Path(tmp) / "state"
            with self.assertRaises(hetzner_backend.HetznerBudgetError):
                hetzner_backend.budget_gate(job_id="j-many", server_spec=CPX62,
                                            config=config, state_root=state, count=5)

    def test_e_config_parses_hetzner_and_local(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = _config(Path(tmp))
            self.assertTrue(config.hetzner_enabled)
            self.assertEqual(config.routing_order, ["local", "modal", "hetzner", "gha"])
            self.assertEqual(config.gha_max_usage_fraction, 0.60)
            self.assertIn("cpx62", config.hetzner_server_types)
            self.assertEqual(config.hetzner_max_eur_per_job, 3.0)
            self.assertEqual(config.hetzner_location, "nbg1")
            self.assertEqual(config.local_danger_load_frac, 0.5)
            self.assertEqual(config.local_session_headroom_frac, 0.15)
            self.assertEqual(config.local_soft_load_frac, 0.4)
            self.assertEqual(config.local_hard_load_frac, 0.55)
            self.assertEqual(config.local_wall_budget_h, 2.0)

    def test_e_config_default_routing_order_modal_before_hetzner(self) -> None:
        # Kaggle inserted at position 2 (free CPU ahead of the paid lanes); Modal still
        # precedes Hetzner. The Hetzner scenarios above pin routing_order explicitly, so this
        # only tracks the shipped default.
        self.assertEqual(rc_config.BrokerConfig.__dataclass_fields__["routing_order"].default_factory(),
                         ["local", "kaggle", "colab", "modal", "hetzner", "gha"])

    def test_e_config_defaults_refresh_to_current_generation(self) -> None:
        """Plan section 12: the shipped defaults are the current orderable generation -- the
        default region is nbg1, the allow-list is [nbg1, hel1, sin] (fsn1 dropped), and the
        default rate card is the x86 lineup cpx22/cpx62/ccx63 (ARM cax* removed)."""
        fields = rc_config.BrokerConfig.__dataclass_fields__
        self.assertEqual(fields["hetzner_location"].default, "nbg1")
        self.assertEqual(fields["hetzner_allowed_locations"].default_factory(), ["nbg1", "hel1", "sin"])
        self.assertNotIn("fsn1", fields["hetzner_allowed_locations"].default_factory())
        self.assertEqual(set(hetzner_backend.DEFAULT_SERVER_TYPES), {"cpx22", "cpx62", "ccx63"})
        self.assertNotIn("cax41", hetzner_backend.DEFAULT_SERVER_TYPES)

    def test_e_example_config_parses_current_generation(self) -> None:
        """The shipped example config parses and carries the refreshed [hetzner] defaults."""
        example = WORKSPACE / "config" / "research-compute.example.toml"
        cfg = rc_config.load_config(example)
        self.assertEqual(cfg.hetzner_location, "nbg1")
        self.assertEqual(cfg.hetzner_allowed_locations, ["nbg1", "hel1", "sin"])
        self.assertEqual(set(cfg.hetzner_server_types), {"cpx22", "cpx62", "ccx63"})
        self.assertNotIn("fsn1", cfg.hetzner_allowed_locations)


class OrderablePlacementTests(unittest.TestCase):
    """Pure, network-free tests for the availability-driven placement picker (plan section 12).
    select_orderable_placement walks the cheapest adequate types first and, within each, the
    allowed locations in preference order, returning the first orderable (type, location) and
    falling back across combos on a stock-out. The availability map is injected directly."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.config = _config(Path(self._tmp.name))  # allowed_locations = [nbg1, hel1, sin]

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # A 12-way / 8 GB job: cpx22 (2 vCPU) is too small, so cpx62 then ccx63 are adequate.
    JOB = {"core_hours": 40, "parallelism": 12, "peak_ram_gb": 8.0, "gpu": False}

    def test_picks_cheapest_adequate_orderable_combo(self) -> None:
        avail = {"nbg1": ["cpx22", "cpx62", "ccx63"]}
        spec, loc, reason = hetzner_backend.select_orderable_placement(
            self.JOB, config=self.config, availability=avail)
        self.assertEqual(spec["name"], "cpx62")  # cheapest adequate (cpx22 excluded: too small)
        self.assertEqual(loc, "nbg1")
        self.assertEqual(reason, "orderable")

    def test_location_fallback_on_stockout(self) -> None:
        # cpx62 is out in nbg1 but orderable in hel1 -> keep the cheap type, fall to hel1.
        avail = {"nbg1": ["cpx22"], "hel1": ["cpx62", "ccx63"]}
        spec, loc, _ = hetzner_backend.select_orderable_placement(
            self.JOB, config=self.config, availability=avail)
        self.assertEqual((spec["name"], loc), ("cpx62", "hel1"))

    def test_type_fallback_when_cheapest_stocked_out_everywhere(self) -> None:
        # cpx62 is out across the whole allow-list; ccx63 is orderable -> fall to the costlier type.
        avail = {"nbg1": ["cpx22", "ccx63"], "hel1": ["cpx22"], "sin": ["cpx22"]}
        spec, loc, _ = hetzner_backend.select_orderable_placement(
            self.JOB, config=self.config, availability=avail)
        self.assertEqual((spec["name"], loc), ("ccx63", "nbg1"))

    def test_full_stockout_returns_none(self) -> None:
        # Only cpx22 (too small) is orderable anywhere -> no orderable adequate server.
        avail = {"nbg1": ["cpx22"], "hel1": ["cpx22"], "sin": ["cpx22"]}
        spec, loc, reason = hetzner_backend.select_orderable_placement(
            self.JOB, config=self.config, availability=avail)
        self.assertIsNone(spec)
        self.assertIsNone(loc)
        self.assertIn("out of stock", reason)

    def test_respects_allowlist_ignoring_unlisted_regions(self) -> None:
        # cpx62 is orderable only in a US region NOT on the allow-list -> not selectable.
        avail = {"ash": ["cpx62", "ccx63"]}
        spec, _, _ = hetzner_backend.select_orderable_placement(
            self.JOB, config=self.config, availability=avail)
        self.assertIsNone(spec)


class LocalVetoAndWatchdogTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.config = _config(Path(self._tmp.name))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_veto_accepts_safe_throttled_local(self) -> None:
        resources = {"cpu": {"logical_cores": 16}, "load": {"load_1m": 0.2}}
        estimate = {"core_hours": 2.0, "parallelism": 4}
        veto = planner.local_self_preservation_probe(estimate, config=self.config, resources=resources)
        self.assertTrue(veto["adequate"])
        self.assertGreaterEqual(veto["w_eff"], 1)
        self.assertLessEqual(veto["w_eff"], veto["w_safe"])

    def test_veto_rejects_when_no_safe_worker(self) -> None:
        resources = {"cpu": {"logical_cores": 4}, "load": {"load_1m": 2.0}}
        estimate = {"core_hours": 1.0, "parallelism": 1}
        veto = planner.local_self_preservation_probe(estimate, config=self.config, resources=resources)
        self.assertFalse(veto["adequate"])
        self.assertLess(veto["w_safe"], 1)

    def test_watchdog_aborts_and_checkpoints_on_hard_breach(self) -> None:
        resources = {"cpu": {"logical_cores": 8}}  # hard = 0.55 * 8 = 4.4
        marks: list[int] = []
        verdict = planner.run_local_watched(
            w_eff=2, config=self.config, resources=resources,
            load_source=lambda: 5.0, checkpoint=lambda: marks.append(1) or "ckpt")
        self.assertEqual(verdict["status"], planner.WATCH_ABORT_FALLBACK)
        self.assertEqual(verdict["checkpoint"], "ckpt")
        self.assertTrue(marks)

    def test_forced_local_watchdog_aborts_on_load_breach(self) -> None:
        """The armed watchdog a forced-local plan carries checkpoints and returns its abort
        signal on a hard load breach. The enclosing plan's hard-pin flag forbids using that
        signal for remote fallback. Uses w_eff=4 with a breaching load reading."""
        resources = {"cpu": {"logical_cores": 8}}  # hard = 0.55 * 8 = 4.4
        verdict = planner.run_local_watched(
            w_eff=4, config=self.config, resources=resources,
            load_source=lambda: 6.0, checkpoint=lambda: "ckpt")
        self.assertEqual(verdict["status"], planner.WATCH_ABORT_FALLBACK)
        self.assertEqual(verdict["checkpoint"], "ckpt")

    def test_watchdog_completes_under_ceiling(self) -> None:
        resources = {"cpu": {"logical_cores": 8}}
        steps = iter([True, True, False])
        verdict = planner.run_local_watched(
            w_eff=2, config=self.config, resources=resources,
            load_source=lambda: 0.5, run_step=lambda: next(steps))
        self.assertEqual(verdict["status"], planner.WATCH_OK)

    def test_provision_and_teardown_guarded(self) -> None:
        prev = os.environ.pop("HCLOUD_TOKEN", None)
        try:
            with self.assertRaises(hetzner_backend.HetznerError):
                hetzner_backend.provision(server_spec=CPX62, config=self.config, job_id="j")
            skipped = hetzner_backend.teardown(config=self.config)
            self.assertTrue(skipped["skipped"])
        finally:
            if prev is not None:
                os.environ["HCLOUD_TOKEN"] = prev


class LivenessAndCapTests(unittest.TestCase):
    """In-process, network-free tests for the per-vendor account-usable liveness probes
    (plan §6.1), the order-driven cascade, and the GitHub Actions cumulative 60% minutes
    cap. Every real probe hook is replaced or injected, so no external call ever runs."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.config = _config(Path(self._tmp.name))
        self._prev_hz = hetzner_backend.ACCOUNT_LIVENESS_PROBE
        self._prev_modal = planner.MODAL_LIVENESS_PROBE
        self._prev_usage = gha.USAGE_PROBE
        self._prev_token = os.environ.pop("HCLOUD_TOKEN", None)

    def tearDown(self) -> None:
        hetzner_backend.ACCOUNT_LIVENESS_PROBE = self._prev_hz
        planner.MODAL_LIVENESS_PROBE = self._prev_modal
        gha.USAGE_PROBE = self._prev_usage
        if self._prev_token is not None:
            os.environ["HCLOUD_TOKEN"] = self._prev_token
        else:
            os.environ.pop("HCLOUD_TOKEN", None)
        self._tmp.cleanup()

    # -- Hetzner account-usable liveness --------------------------------------

    def test_hetzner_liveness_injection_short_circuits_hook(self) -> None:
        calls: list[int] = []
        hetzner_backend.ACCOUNT_LIVENESS_PROBE = lambda config, **k: calls.append(1) or {"usable": True}
        ok, reason = hetzner_backend.account_usable(
            self.config, {"liveness": {"hetzner": {"usable": False, "reason": "http_403"}}})
        self.assertFalse(ok)
        self.assertEqual(reason, "http_403")
        self.assertEqual(calls, [])  # injection wins; the real hook never runs

    def test_hetzner_liveness_uses_hook_without_injection(self) -> None:
        os.environ["HCLOUD_TOKEN"] = "dummy-offline"
        hetzner_backend.ACCOUNT_LIVENESS_PROBE = lambda config, **k: {"usable": False, "reason": "http_401"}
        ok, reason = hetzner_backend.account_usable(self.config, None)
        self.assertFalse(ok)
        self.assertEqual(reason, "http_401")

    def test_hetzner_probe_unavailable_when_liveness_unusable(self) -> None:
        os.environ["HCLOUD_TOKEN"] = "dummy-offline"
        hetzner_backend.ACCOUNT_LIVENESS_PROBE = lambda config, **k: {"usable": False, "reason": "http_401"}
        estimate = {"core_hours": 40, "parallelism": 12, "peak_ram_gb": 8.0,
                    "gpu": False, "data_locality": ""}
        blocked = hetzner_backend.probe(estimate, config=self.config, resources=None)
        self.assertFalse(blocked["available"])
        self.assertFalse(blocked["account_usable"])
        self.assertIn("http_401", blocked["reason"])
        # A usable (injected) verdict flips the same job back to available + adequate.
        usable = hetzner_backend.probe(estimate, config=self.config,
                                       resources={"liveness": {"hetzner": {"usable": True}}})
        self.assertTrue(usable["available"])
        self.assertTrue(usable["adequate"])

    # -- Modal account-usable liveness ----------------------------------------

    def test_modal_lane_available_injection_and_hook(self) -> None:
        # Injected out-of-credits -> unavailable regardless of readiness.
        ok, _ = planner.modal_lane_available(
            self.config, {"liveness": {"modal": {"ready": True, "usable": False}}}, modal_ready=True)
        self.assertFalse(ok)
        # Hook path: an out-of-credits verdict from the wired hook.
        planner.MODAL_LIVENESS_PROBE = lambda config: (False, "no payment method on file")
        ok2, reason2 = planner.modal_lane_available(self.config, None, modal_ready=True)
        self.assertFalse(ok2)
        self.assertIn("payment", reason2)
        # Not ready -> unavailable without consulting the hook.
        ok3, _ = planner.modal_lane_available(self.config, None, modal_ready=False)
        self.assertFalse(ok3)

    # -- order-driven cascade -------------------------------------------------

    def test_cascade_is_driven_by_routing_order(self) -> None:
        hz_ok = {"available": True, "adequate": True,
                 "server_spec": {"name": "cpx62"}, "reason": "available"}
        gha_ok = lambda: (True, "within usage cap")
        # local>modal>hetzner>gha with Modal down -> Hetzner (the fallthrough fix).
        _, backend, _ = planner.select_remote_lane(
            order=["local", "modal", "hetzner", "gha"], modal_decision="modal_cpu",
            gpu_signal=False, hz=hz_ok, hz_in_order=True, modal_ok=(False, "out"), gha_ok=gha_ok)
        self.assertEqual(backend, "hetzner")
        # Reordered local>hetzner>modal>gha -> Hetzner wins even with Modal up: the walk
        # follows routing_order, it is not hard-coded.
        _, backend2, _ = planner.select_remote_lane(
            order=["local", "hetzner", "modal", "gha"], modal_decision="modal_cpu",
            gpu_signal=False, hz=hz_ok, hz_in_order=True, modal_ok=(True, "ok"), gha_ok=gha_ok)
        self.assertEqual(backend2, "hetzner")

    # -- GitHub Actions cumulative 60% minutes cap ----------------------------

    def test_gha_repo_ready_rejects_non_boolean_injected_fields(self) -> None:
        cfg = _gha_config(Path(self._tmp.name) / "gha-ready-types")
        repo_cfg = dict(cfg.gha_repos["sweep"])
        cases = (
            {"authenticated": "true", "repo_private": True},
            {"authenticated": True, "repo_private": 1},
        )
        for snapshot in cases:
            with self.subTest(snapshot=snapshot):
                ok, reason = gha.repo_ready(
                    repo_cfg, {"liveness": {"gha": snapshot}}
                )
                self.assertFalse(ok)
                self.assertEqual(reason, "gha_readiness_snapshot_must_use_booleans")

    def test_gha_repo_ready_normalizes_missing_or_hung_gh_as_unavailable(self) -> None:
        cfg = _gha_config(Path(self._tmp.name) / "gha-subprocess-failures")
        repo_cfg = dict(cfg.gha_repos["sweep"])
        failures = (
            FileNotFoundError("gh executable missing"),
            subprocess.TimeoutExpired(cmd=["gh", "api"], timeout=60),
        )
        for failure in failures:
            with self.subTest(failure=failure.__class__.__name__), mock.patch.object(
                gha.subprocess, "run", side_effect=failure
            ):
                ok, reason = gha.repo_ready(repo_cfg)
                self.assertFalse(ok)
                self.assertEqual(reason, "gha_repo_unreachable:GhaError")

    def test_gha_malformed_api_json_is_normalized_and_repo_unavailable(self) -> None:
        cfg = _gha_config(Path(self._tmp.name) / "gha-malformed-json")
        repo_cfg = dict(cfg.gha_repos["sweep"])
        with mock.patch.object(gha, "_gh", return_value="{not-json"):
            with self.assertRaisesRegex(gha.GhaError, "malformed JSON"):
                gha._gh_api(f"/repos/{repo_cfg['repo']}")
            ok, reason = gha.repo_ready(repo_cfg)
        self.assertFalse(ok)
        self.assertEqual(reason, "gha_repo_unreachable:GhaError")

    def test_gha_repo_ready_rejects_non_object_api_response(self) -> None:
        cfg = _gha_config(Path(self._tmp.name) / "gha-repo-response-shape")
        repo_cfg = dict(cfg.gha_repos["sweep"])
        for response in ([], "private", 1):
            with self.subTest(response=response), mock.patch.object(
                gha, "_gh_api", return_value=response
            ):
                ok, reason = gha.repo_ready(repo_cfg)
                self.assertFalse(ok)
                self.assertEqual(reason, "gha_repo_unreachable:GhaError")

    def test_gha_minutes_used_rejects_malformed_response_shapes(self) -> None:
        cases = (
            ("non-object-top-level", ["not-an-object"]),
            ("non-list-usage-items", {"usageItems": {}}),
            ("non-object-usage-item", {"usageItems": ["not-an-object"]}),
        )
        for label, response in cases:
            with self.subTest(case=label), mock.patch.object(
                gha, "_gh_api", return_value=response
            ):
                with self.assertRaises(gha.GhaBudgetError):
                    gha.minutes_used_this_cycle("owner")

    def test_gha_included_minutes_falls_back_for_malformed_user_plan_shapes(self) -> None:
        config = mock.Mock(gha_included_minutes=0)
        malformed = (
            ("non-object-top-level", ["not-an-object"]),
            ("non-object-plan", {"plan": ["pro"]}),
            ("non-string-plan-name", {"plan": {"name": ["pro"]}}),
        )
        for label, response in malformed:
            with self.subTest(case=label), mock.patch.object(
                gha, "_gh_api", return_value=response
            ):
                self.assertEqual(gha.included_minutes(config), 2000)

        with mock.patch.object(
            gha, "_gh_api", return_value={"plan": {"name": "Pro"}}
        ):
            self.assertEqual(gha.included_minutes(config), 3000)

    def test_gha_correlate_rejects_malformed_workflow_run_shapes(self) -> None:
        cases = (
            ("non-object-top-level", []),
            ("missing-workflow-runs", {}),
            ("non-list-workflow-runs", {"workflow_runs": {}}),
            ("non-object-run-entry", {"workflow_runs": ["not-an-object"]}),
        )
        for label, response in cases:
            with self.subTest(case=label), mock.patch.object(
                gha, "_gh_api", return_value=response
            ):
                with self.assertRaises(gha.GhaError):
                    gha.correlate(
                        repo="owner/repo",
                        workflow="experiment.yml",
                        job_id="dispatch-shape-test",
                        attempts=1,
                        interval=0,
                    )

    def test_gha_wait_rejects_non_object_run_response(self) -> None:
        for response in ([], "completed", 1):
            with self.subTest(response=response), mock.patch.object(
                gha, "_gh_api", return_value=response
            ):
                with self.assertRaises(gha.GhaError):
                    gha.wait(
                        repo="owner/repo",
                        run_id=123,
                        timeout=0,
                        interval=0,
                    )

    def test_gha_usage_cap_rejects_partial_readiness_snapshot_as_incomplete_usage(self) -> None:
        cfg = _gha_config(Path(self._tmp.name) / "gha-partial-usage")
        repo_cfg = dict(cfg.gha_repos["sweep"])
        with mock.patch.object(
            gha,
            "USAGE_PROBE",
            side_effect=AssertionError("partial injection must not fall through to API"),
        ):
            ok, detail = gha.usage_cap_ok(
                repo_cfg=repo_cfg,
                config=cfg,
                cells=1,
                resources={"liveness": {"gha": {"authenticated": True}}},
            )
        self.assertFalse(ok)
        self.assertIn("incomplete", detail["reason"])

    def test_gha_cap_cumulative_not_per_task(self) -> None:
        cfg = _gha_config(Path(self._tmp.name) / "gha")
        repo_cfg = dict(cfg.gha_repos["sweep"])  # worst case = 200 min (10% of 2000; cap 1200)
        ok_lo, _ = gha.usage_cap_ok(repo_cfg=repo_cfg, config=cfg, cells=1,
            resources={"liveness": {"gha": {"used_this_cycle": 600, "included_minutes": 2000}}})
        self.assertTrue(ok_lo)   # 30% total + 10% job = 800 <= 1200
        ok_hi, detail = gha.usage_cap_ok(repo_cfg=repo_cfg, config=cfg, cells=1,
            resources={"liveness": {"gha": {"used_this_cycle": 1100, "included_minutes": 2000}}})
        self.assertFalse(ok_hi)  # 55% total + 10% job = 1300 > 1200 (cumulative, not per-task)
        self.assertIn("cap", detail["reason"])

    def test_gha_cap_boundary_via_usage_probe_hook(self) -> None:
        cfg = _gha_config(Path(self._tmp.name) / "gha2")
        repo_cfg = {"repo": "o/r", "timeout_minutes": 30, "runner_os": "linux"}  # worst = 30
        gha.USAGE_PROBE = lambda owner, config: {"used_this_cycle": 1170.0, "included_minutes": 2000.0}
        ok_eq, _ = gha.usage_cap_ok(repo_cfg=repo_cfg, config=cfg, cells=1)  # 1170+30 = 1200 <= 1200
        self.assertTrue(ok_eq)
        gha.USAGE_PROBE = lambda owner, config: {"used_this_cycle": 1171.0, "included_minutes": 2000.0}
        ok_over, _ = gha.usage_cap_ok(repo_cfg=repo_cfg, config=cfg, cells=1)  # 1201 > 1200
        self.assertFalse(ok_over)

    @_STATE_DACL_SKIP
    def test_gha_cap_and_atomic_gate_include_outstanding_reservations(self) -> None:
        cfg = _gha_config(Path(self._tmp.name) / "gha-ledger")
        repo_cfg = dict(cfg.gha_repos["sweep"])
        state = Path(self._tmp.name) / "gha-state"
        budget_ledger.reserve(state, "gha", "already-running", 150.0, "minutes")

        ok, detail = gha.usage_cap_ok(
            repo_cfg=repo_cfg,
            config=cfg,
            cells=1,
            resources={"liveness": {"gha": {
                "used_this_cycle": 900,
                "included_minutes": 2000,
            }}},
            state_root=state,
        )
        self.assertFalse(ok)  # 900 used + 150 reserved + 200 new > 1200 cap
        self.assertEqual(detail["outstanding_minutes"], 150.0)

        with mock.patch.object(gha, "minutes_used_this_cycle", return_value=900.0), \
             mock.patch.object(gha, "included_minutes", return_value=2000):
            with self.assertRaises(gha.GhaBudgetError):
                gha.budget_gate(
                    job_id="next",
                    repo_cfg=repo_cfg,
                    config=cfg,
                    state_root=state,
                    cells=1,
                )

    @_STATE_DACL_SKIP
    def test_gha_fetch_download_uses_exact_positional_run_id(self) -> None:
        state = Path(self._tmp.name) / "gha-exact-run-state"
        budget_ledger.reserve(state, "gha", "dispatch-exact", 30.0, "minutes")
        with mock.patch.object(gha, "_gh") as gh_call, mock.patch.object(
            gha,
            "_gh_api",
            return_value={"billable": {"UBUNTU": {"total_ms": 60_000}}},
        ):
            gha.fetch(
                repo="owner/PrivateResearchRepo",
                job_id="dispatch-exact",
                dest=Path(self._tmp.name) / "exact-run-result",
                state_root=state,
                run_id=987654,
            )
        argv = gh_call.call_args.args[0]
        self.assertEqual(
            argv[:5],
            ["run", "download", "987654", "-R", "owner/PrivateResearchRepo"],
        )
        self.assertNotIn("--name", argv[:3])

    @_STATE_DACL_SKIP
    def test_gha_fetch_timing_failure_keeps_full_reservation(self) -> None:
        state = Path(self._tmp.name) / "gha-timing-failure-state"
        budget_ledger.reserve(state, "gha", "dispatch-timing-failed", 200.0, "minutes")
        with mock.patch.object(gha, "_gh"), mock.patch.object(
            gha,
            "_gh_api",
            side_effect=gha.GhaError("timing endpoint unavailable"),
        ):
            fetched = gha.fetch(
                repo="owner/PrivateResearchRepo",
                job_id="dispatch-timing-failed",
                dest=Path(self._tmp.name) / "timing-failure-result",
                state_root=state,
                run_id=123,
            )
        self.assertIsNone(fetched["actual_minutes"])
        self.assertEqual(budget_ledger.outstanding(state, "gha"), 200.0)
        self.assertIn("dispatch-timing-failed", budget_ledger.reserved_job_ids(state, "gha"))

    @_STATE_DACL_SKIP
    def test_gha_verified_completion_remains_accrued_against_stale_usage(self) -> None:
        cfg = _gha_config(Path(self._tmp.name) / "gha-accrued-config")
        repo_cfg = dict(cfg.gha_repos["sweep"])
        state = Path(self._tmp.name) / "gha-accrued-state"
        budget_ledger.reserve(state, "gha", "dispatch-complete", 200.0, "minutes")
        with mock.patch.object(gha, "_gh"), mock.patch.object(
            gha,
            "_gh_api",
            return_value={"billable": {"UBUNTU": {"total_ms": 12 * 60_000}}},
        ):
            fetched = gha.fetch(
                repo=repo_cfg["repo"],
                job_id="dispatch-complete",
                dest=Path(self._tmp.name) / "accrued-result",
                state_root=state,
                run_id=456,
            )
        self.assertEqual(fetched["actual_minutes"], 12.0)
        self.assertEqual(budget_ledger.outstanding(state, "gha"), 12.0)

        ok, detail = gha.usage_cap_ok(
            repo_cfg=repo_cfg,
            config=cfg,
            cells=1,
            resources={"liveness": {"gha": {
                "authenticated": True,
                "repo_private": True,
                "used_this_cycle": 1000,
                "included_minutes": 2000,
            }}},
            state_root=state,
        )
        self.assertFalse(ok)  # stale 1000 + accrued 12 + next worst-case 200 > 1200
        self.assertEqual(detail["outstanding_minutes"], 12.0)

    @_STATE_DACL_SKIP
    def test_gha_timing_preserves_linux_equivalent_os_and_matrix_minutes(self) -> None:
        cases = (
            (
                "billable-windows-and-macos",
                {"billable": {
                    "WINDOWS": {"total_ms": 60_000},
                    "MACOS": {"total_ms": 60_000},
                }},
                "linux",
                4,
                12.0,
            ),
            (
                "aggregate-windows-matrix",
                {"run_duration_ms": 61_000},
                "windows",
                3,
                12.0,
            ),
            (
                "aggregate-macos-matrix",
                {"run_duration_ms": 60_000},
                "macos",
                2,
                20.0,
            ),
        )
        for index, (label, timing, runner_os, cells, expected) in enumerate(cases):
            with self.subTest(case=label):
                state = Path(self._tmp.name) / f"gha-timing-{index}-state"
                job_id = f"dispatch-timing-{index}"
                budget_ledger.reserve(state, "gha", job_id, 100.0, "minutes")
                with mock.patch.object(gha, "_gh"), mock.patch.object(
                    gha, "_gh_api", return_value=timing
                ):
                    fetched = gha.fetch(
                        repo="owner/PrivateResearchRepo",
                        job_id=job_id,
                        dest=Path(self._tmp.name) / f"timing-{index}-result",
                        state_root=state,
                        run_id=1000 + index,
                        runner_os=runner_os,
                        cells=cells,
                    )
                self.assertEqual(fetched["actual_minutes"], expected)
                self.assertEqual(budget_ledger.outstanding(state, "gha"), expected)

    @_STATE_DACL_SKIP
    def test_budget_ledger_duplicate_ids_reconcile_only_one_reservation(self) -> None:
        state = Path(self._tmp.name) / "gha-duplicate-id-state"
        budget_ledger.reserve(state, "gha", "legacy-duplicate", 100.0, "minutes")
        budget_ledger.reserve(state, "gha", "legacy-duplicate", 100.0, "minutes")
        budget_ledger.reconcile(state, "gha", "legacy-duplicate", 12.0)

        self.assertEqual(budget_ledger.outstanding(state, "gha"), 112.0)
        rows = [
            json.loads(line)
            for line in (state / "gha-reservations.jsonl").read_text(encoding="utf-8").splitlines()
        ]
        self.assertEqual([row["state"] for row in rows].count("accrued"), 1)
        self.assertEqual([row["state"] for row in rows].count("reserved"), 1)

    @_STATE_DACL_SKIP
    def test_gha_async_wait_fetch_uses_run_id_and_keeps_timeout_reservation(self) -> None:
        cfg = _gha_config(Path(self._tmp.name) / "gha-async")
        state = Path(self._tmp.name) / "gha-async-state"
        job_id = "gha-async-job"
        budget_ledger.reserve(state, "gha", job_id, 200.0, "minutes")
        broker_cli.update_gha_status(
            state_root=state,
            job_id=job_id,
            status="submitted",
            plan={"decision": "gha"},
            attempt_id="attempt-001",
            repo="owner/PrivateResearchRepo",
            workflow="experiment.yml",
            run_id=123,
        )

        with mock.patch.object(broker_cli.gha, "wait", return_value="timeout"), \
             mock.patch.object(
                 broker_cli.gha,
                 "fetch",
                 side_effect=AssertionError("timeout must not fetch or reconcile"),
             ):
            timed_out = broker_cli.command_wait(
                job_id=job_id, config=cfg, state_root=state, timeout=0
            )
        self.assertEqual(timed_out["status"], "running")
        self.assertEqual(budget_ledger.outstanding(state, "gha"), 200.0)

        def completed_fetch(**kwargs):
            budget_ledger.reconcile(kwargs["state_root"], "gha", kwargs["job_id"], 12.0)
            return {"result": {"status": "ok"}, "actual_minutes": 12.0}

        with mock.patch.object(broker_cli.gha, "wait", return_value="success"), \
             mock.patch.object(broker_cli.gha, "fetch", side_effect=completed_fetch):
            completed = broker_cli.command_wait(
                job_id=job_id, config=cfg, state_root=state, timeout=60
            )
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(completed["gha_run_id"], 123)
        self.assertEqual(budget_ledger.outstanding(state, "gha"), 12.0)

    @_STATE_DACL_SKIP
    def test_gha_submit_wait_timeout_does_not_fetch_or_release_budget(self) -> None:
        cfg = _gha_config(Path(self._tmp.name) / "gha-submit-timeout")
        state = Path(self._tmp.name) / "gha-submit-state"
        job = {
            "job_id": "gha-submit-timeout",
            "gha_target": "sweep",
            "template": "parameter_sweep",
            "payload": {"parameters": {}},
            "constraints": {"matrix_cells": 1},
        }
        plan = {"accepted": True, "decision": "gha"}

        def reserve_budget(**kwargs):
            budget_ledger.reserve(
                kwargs["state_root"], "gha", kwargs["job_id"], 200.0, "minutes"
            )
            return {"ok": True, "reserved": 200.0}

        with mock.patch.object(broker_cli.gha, "budget_gate", side_effect=reserve_budget), \
             mock.patch.object(
                 broker_cli.gha,
                 "repo_ready",
                 return_value=(True, "gha_authenticated_private_repo"),
             ), \
             mock.patch.object(broker_cli.gha, "dispatch"), \
             mock.patch.object(broker_cli.gha, "correlate", return_value=456), \
             mock.patch.object(broker_cli.gha, "wait", return_value="timeout"), \
             mock.patch.object(
                 broker_cli.gha,
                 "fetch",
                 side_effect=AssertionError("timeout must not fetch or reconcile"),
             ):
            result = broker_cli.command_submit_gha(
                job=job,
                plan=plan,
                config=cfg,
                config_path=Path(self._tmp.name) / "research-compute.toml",
                state_root=state,
                wait=True,
                timeout=0,
            )
        self.assertEqual(result["status"], "running")
        self.assertEqual(budget_ledger.outstanding(state, "gha"), 200.0)


@unittest.skipIf(os.name == "nt", "POSIX no-follow ledger tests")
class BudgetLedgerSecurityTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.state = self.root / "state"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_lock_symlink_cannot_truncate_victim(self) -> None:
        self.state.mkdir(mode=0o700)
        victim = self.root / "victim.txt"
        victim.write_text("do-not-truncate", encoding="utf-8")
        (self.state / "hetzner-reservations.lock").symlink_to(victim)

        with self.assertRaises(OSError):
            budget_ledger.reserve(self.state, "hetzner", "job-1", 1.0, "eur")

        self.assertEqual(victim.read_text(encoding="utf-8"), "do-not-truncate")

    def test_ledger_symlink_cannot_be_read_or_replaced(self) -> None:
        self.state.mkdir(mode=0o700)
        victim = self.root / "victim.jsonl"
        victim.write_text('{"state":"reserved"}\n', encoding="utf-8")
        ledger = self.state / "hetzner-reservations.jsonl"
        ledger.symlink_to(victim)

        self.assertIsNone(
            budget_ledger.authoritative_reserved_job_ids(self.state, "hetzner")
        )
        with self.assertRaises(OSError):
            budget_ledger.reserve(self.state, "hetzner", "job-1", 1.0, "eur")
        self.assertEqual(victim.read_text(encoding="utf-8"), '{"state":"reserved"}\n')

    def test_authoritative_read_rejects_nonprivate_ledger(self) -> None:
        self.state.mkdir(mode=0o700)
        ledger = self.state / "hetzner-reservations.jsonl"
        ledger.write_text(
            '{"job_id":"job-1","state":"reserved"}\n',
            encoding="utf-8",
        )
        ledger.chmod(0o644)

        self.assertIsNone(
            budget_ledger.authoritative_reserved_job_ids(self.state, "hetzner")
        )

    def test_authoritative_read_detects_ctime_mutation_with_restored_mtime(self) -> None:
        budget_ledger.reserve(self.state, "hetzner", "job-1", 1.0, "eur")
        ledger = self.state / "hetzner-reservations.jsonl"
        original_stat = ledger.stat()
        original_read = os.read
        mutated = False

        def mutate_after_read(descriptor: int, size: int) -> bytes:
            nonlocal mutated
            payload = original_read(descriptor, size)
            if payload and not mutated:
                mutated = True
                with ledger.open("r+b") as handle:
                    current = handle.read()
                    handle.seek(0)
                    handle.write(current.replace(b"job-1", b"job-x", 1))
                    handle.flush()
                    os.fsync(handle.fileno())
                os.utime(
                    ledger,
                    ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns),
                )
            return payload

        with mock.patch.object(budget_ledger.os, "read", side_effect=mutate_after_read):
            self.assertIsNone(
                budget_ledger.authoritative_reserved_job_ids(self.state, "hetzner")
            )


@unittest.skipIf(os.name == "nt", "POSIX no-follow state tests")
class BrokerStateSecurityTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.state = self.root / "state"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_job_and_attempt_identifiers_reject_path_traversal(self) -> None:
        config = mock.Mock(modal_environment="main", deployment_alias="research")
        for job_id in ("../escape", "/absolute", "job/child", "-leading", ""):
            with self.subTest(job_id=job_id):
                with self.assertRaises(ValueError):
                    planner.normalize_job({"job_id": job_id}, config=config)
                with self.assertRaises(ValueError):
                    rc_state.job_dir(self.state, job_id)
        for attempt_id in ("../attempt-001", "attempt-1", "attempt-001/child"):
            with self.subTest(attempt_id=attempt_id):
                with self.assertRaises(ValueError):
                    rc_state.attempt_dir(self.state, "job-1", attempt_id)
        self.assertFalse((self.root / "escape").exists())

    def test_state_parent_symlink_cannot_escape_root(self) -> None:
        self.state.mkdir(mode=0o700)
        victim = self.root / "victim"
        victim.mkdir()
        (self.state / "jobs").symlink_to(victim, target_is_directory=True)

        with self.assertRaises(OSError):
            rc_state.write_json(
                rc_state.status_path(self.state, "job-1"),
                {"status": "must-not-write"},
            )

        self.assertEqual(list(victim.iterdir()), [])

    def test_state_file_symlink_cannot_overwrite_victim(self) -> None:
        status = rc_state.status_path(self.state, "job-1")
        rc_state.ensure_root(status.parent)
        victim = self.root / "victim.json"
        victim.write_text('{"safe":true}\n', encoding="utf-8")
        status.symlink_to(victim)

        with self.assertRaises(OSError):
            rc_state.write_json(status, {"safe": False})

        self.assertEqual(victim.read_text(encoding="utf-8"), '{"safe":true}\n')

    def test_next_attempt_id_is_atomically_unique_under_concurrency(self) -> None:
        def allocate(_index: int) -> str:
            return rc_state.next_attempt_id(self.state, "job-1")

        with ThreadPoolExecutor(max_workers=8) as pool:
            attempt_ids = list(pool.map(allocate, range(32)))

        self.assertEqual(len(attempt_ids), len(set(attempt_ids)))
        attempts = rc_state.job_dir(self.state, "job-1") / "attempts"
        self.assertEqual(
            {path.name for path in attempts.iterdir() if path.is_dir()},
            set(attempt_ids),
        )


@_STATE_DACL_SKIP
class GpuRoutingTests(unittest.TestCase):
    """Offline, credential-free GPU-routing tests (plan §5.1) over the existing lanes. These
    exercise the router-wide GPU policy across the full matrix {CPU, GPU} x {auto-signal,
    explicit-request} x {available, unavailable -> fallthrough}. gpu_requested =
    auto_gpu_signal OR policy.gpu, and an explicit request ALWAYS wins. Every run injects a
    liveness + resource snapshot, so the subprocess planner is deterministic and NEVER touches
    the network. The CPU auto-signal corners (Modal available -> Modal; Modal down -> Hetzner;
    both down -> GHA) are covered by HetznerRoutingTests; the CPU explicit-request corners are
    added here so the whole matrix is exercised."""

    # Auto-signalled GPU: an "embedding" task-family marker triggers auto_gpu_signal with no
    # explicit request.
    AUTO_GPU_JOB = {"task_family": "embedding",
                    "constraints": {"cpu": 2, "memory_mb": 4096, "parallelism": 2,
                                    "core_hours": 4}}
    # Explicit GPU on a job the estimate would classify as a CPU offload (heavy enumeration):
    # proves an explicit request wins over a CPU auto-signal.
    EXPLICIT_GPU_ON_CPU_JOB = {"task_family": "enumeration", "policy": {"gpu": True},
                               "constraints": {"cpu": 12, "memory_mb": 8192, "parallelism": 12,
                                               "core_hours": 40, "resource_class": "cpu"}}
    # A plain CPU job: no GPU marker and no explicit request.
    PLAIN_CPU_JOB = {"task_family": "enumeration",
                     "constraints": {"cpu": 12, "memory_mb": 8192, "parallelism": 12,
                                     "core_hours": 40, "resource_class": "cpu"}}

    @staticmethod
    def _resources(*, gpus: int = 0, modal_usable: bool = True) -> dict:
        return {"gpu": {"total_gpus": gpus},
                "liveness": {"modal": {"ready": True, "usable": modal_usable},
                             "hetzner": {"usable": True}}}

    # -- GPU x explicit-request ------------------------------------------------

    def test_explicit_gpu_with_local_gpu_routes_local_gpu(self) -> None:
        """Explicit GPU + a local GPU present -> local-GPU (first GPU-capable lane in order)."""
        res = self._resources(gpus=1, modal_usable=True)
        job = {"task_family": "generic", "policy": {"gpu": True},
               "constraints": {"cpu": 2, "memory_mb": 2048, "parallelism": 2, "core_hours": 2}}
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_workspace(Path(tmp), resources=res)
            plan = _plan(ws, job, token=True)["plan"]
            self.assertEqual(plan["decision"], "local_gpu")
            self.assertEqual(plan["backend"], "local")
            self.assertTrue(plan["gpu"])
            self.assertEqual(plan["routing_trail"][0]["backend"], "local")
            self.assertTrue(plan["routing_trail"][0]["gpu_capable"])

    def test_explicit_gpu_without_local_gpu_routes_modal_gpu(self) -> None:
        """Explicit GPU, no local GPU -> Modal-GPU (local skipped: no GPU)."""
        res = self._resources(gpus=0, modal_usable=True)
        job = {"task_family": "generic", "policy": {"gpu": True},
               "constraints": {"cpu": 2, "memory_mb": 2048, "parallelism": 2, "core_hours": 2}}
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_workspace(Path(tmp), resources=res)
            plan = _plan(ws, job, token=True)["plan"]
            self.assertEqual(plan["decision"], "modal_gpu")
            trail = {t["backend"]: t for t in plan["routing_trail"]}
            self.assertFalse(trail["local"]["available"])
            self.assertTrue(trail["modal"]["available"])

    def test_explicit_gpu_overrides_cpu_auto_signal(self) -> None:
        """The explicit-wins case: a heavy CPU-classified job with policy.gpu=True routes to a
        GPU lane (modal_gpu), NOT the CPU offload it would otherwise get."""
        res = self._resources(gpus=0, modal_usable=True)
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_workspace(Path(tmp), resources=res)
            plan = _plan(ws, self.EXPLICIT_GPU_ON_CPU_JOB, token=True)["plan"]
            self.assertEqual(plan["decision"], "modal_gpu")
            self.assertNotEqual(plan["decision"], "modal_cpu")

    def test_explicit_gpu_no_lane_available_is_rejected(self) -> None:
        """GPU x unavailable: explicit GPU, no local GPU, Modal down -> no GPU-capable lane
        (Hetzner has none, GHA GPU off) -> rejected, never silently run on CPU."""
        res = self._resources(gpus=0, modal_usable=False)
        job = {"task_family": "generic", "policy": {"gpu": True}, "gha_target": "sweep",
               "constraints": {"cpu": 2, "memory_mb": 2048, "parallelism": 2, "core_hours": 2,
                               "matrix_cells": 1}}
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_workspace(Path(tmp), resources=res, config_toml=GHA_CONFIG_TOML)
            plan = _plan(ws, job, token=True)["plan"]
            self.assertEqual(plan["decision"], "rejected")
            self.assertFalse(plan["accepted"])
            self.assertIn("no_gpu_lane_available", plan["risk_flags"])

    # -- GPU x auto-signal -----------------------------------------------------

    def test_auto_gpu_signal_without_local_gpu_routes_modal_gpu(self) -> None:
        """Auto-signal alone (no explicit request) triggers GPU: an embedding job with no
        local GPU -> Modal-GPU."""
        res = self._resources(gpus=0, modal_usable=True)
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_workspace(Path(tmp), resources=res)
            plan = _plan(ws, self.AUTO_GPU_JOB, token=True)["plan"]
            self.assertEqual(plan["decision"], "modal_gpu")

    def test_auto_gpu_signal_with_local_gpu_routes_local_gpu(self) -> None:
        """Auto-signalled GPU + a local GPU -> local-GPU, same as the explicit case."""
        res = self._resources(gpus=2, modal_usable=True)
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_workspace(Path(tmp), resources=res)
            plan = _plan(ws, self.AUTO_GPU_JOB, token=True)["plan"]
            self.assertEqual(plan["decision"], "local_gpu")

    def test_gpu_skips_hetzner_and_gha_then_lands_on_modal(self) -> None:
        """With routing_order reordered so the GPU-incapable lanes come first, a GPU job must
        SKIP Hetzner (no GPU) and GitHub Actions (GPU off) before landing on Modal-GPU --
        proving both are GPU-inadequate, order-driven."""
        res = self._resources(gpus=0, modal_usable=True)
        job = dict(self.AUTO_GPU_JOB); job["gha_target"] = "sweep"
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_workspace(Path(tmp), resources=res, config_toml=GPU_REORDER_CONFIG_TOML)
            plan = _plan(ws, job, token=True)["plan"]
            self.assertEqual(plan["decision"], "modal_gpu")
            trail = {t["backend"]: t for t in plan["routing_trail"]}
            self.assertFalse(trail["hetzner"]["gpu_capable"])
            self.assertEqual(trail["hetzner"]["reason"], "hetzner_no_gpu")
            self.assertFalse(trail["gha"]["gpu_capable"])
            self.assertEqual(trail["gha"]["reason"], "gha_gpu_disabled")
            self.assertTrue(trail["modal"]["available"])

    def test_auto_gpu_modal_down_falls_through_to_rejected(self) -> None:
        """GPU x auto-signal x unavailable: an auto-GPU job with Modal down and no local GPU
        walks the whole order (Hetzner skipped: no GPU; GHA skipped: GPU off) and is rejected;
        the trail records every GPU-incapable lane."""
        res = self._resources(gpus=0, modal_usable=False)
        job = dict(self.AUTO_GPU_JOB); job["gha_target"] = "sweep"
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_workspace(Path(tmp), resources=res, config_toml=GHA_CONFIG_TOML)
            plan = _plan(ws, job, token=True)["plan"]
            self.assertEqual(plan["decision"], "rejected")
            self.assertIn("no_gpu_lane_available", plan["risk_flags"])
            trail = {t["backend"]: t for t in plan["routing_trail"]}
            self.assertFalse(trail["modal"]["available"])
            self.assertEqual(trail["hetzner"]["reason"], "hetzner_no_gpu")
            self.assertEqual(trail["gha"]["reason"], "gha_gpu_disabled")

    # -- CPU: never given a GPU + explicit-request corners ---------------------

    def test_cpu_job_is_never_given_gpu(self) -> None:
        """A CPU job (no GPU marker, no explicit request) is never given a GPU, even when a
        local GPU is present: it stays on the CPU cascade (Modal-CPU here)."""
        res = self._resources(gpus=4, modal_usable=True)  # local GPU present but unused
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_workspace(Path(tmp), resources=res)
            plan = _plan(ws, self.PLAIN_CPU_JOB, token=True)["plan"]
            self.assertEqual(plan["decision"], "modal_cpu")
            self.assertNotIn("gpu", plan["decision"])

    def test_cpu_explicit_modal_override_available(self) -> None:
        """CPU x explicit-request x available: an explicit backend=modal override forces a
        would-be-local job to Modal-CPU (never a GPU lane)."""
        res = self._resources(gpus=1, modal_usable=True)
        job = {"task_family": "generic", "policy": {"backend": "modal"},
               "constraints": {"cpu": 1, "memory_mb": 1024, "parallelism": 1, "core_hours": 1}}
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_workspace(Path(tmp), resources=res)
            plan = _plan(ws, job, token=True)["plan"]
            self.assertEqual(plan["decision"], "modal_cpu")

    def test_cpu_explicit_modal_override_unavailable_rejected(self) -> None:
        """A hard Modal pin cannot bypass the lane's account-usable readiness gate."""
        res = self._resources(gpus=0, modal_usable=False)
        job = {"task_family": "generic", "policy": {"backend": "modal"},
               "constraints": {"cpu": 1, "memory_mb": 1024,
                               "parallelism": 1, "core_hours": 1}}
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_workspace(Path(tmp), resources=res)
            plan = _plan(ws, job, token=True)["plan"]
            self.assertFalse(plan["accepted"])
            self.assertEqual(plan["decision"], "rejected")
            self.assertIn("modal_unavailable", plan["risk_flags"])

    def test_cpu_explicit_hetzner_override_unavailable_rejected(self) -> None:
        """CPU x explicit-request x unavailable: an explicit backend=hetzner override with no
        HCLOUD_TOKEN (lane unavailable) is rejected rather than silently re-routed."""
        res = self._resources(gpus=0, modal_usable=True)
        job = {"task_family": "enumeration", "policy": {"backend": "hetzner"},
               "constraints": {"cpu": 12, "memory_mb": 8192, "parallelism": 12, "core_hours": 40}}
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_workspace(Path(tmp), resources=res)
            plan = _plan(ws, job, token=False)["plan"]
            self.assertEqual(plan["decision"], "rejected")
            self.assertIn("hetzner_unavailable", plan["risk_flags"])

    def test_cpu_explicit_hetzner_override_bypasses_routing_order(self) -> None:
        """A hard provider pin probes Hetzner even when automatic order omits it."""
        res = self._resources(gpus=0, modal_usable=True)
        job = {"task_family": "enumeration", "policy": {"backend": "hetzner"},
               "constraints": {"cpu": 12, "memory_mb": 8192,
                               "parallelism": 12, "core_hours": 40}}
        config_without_hetzner = CONFIG_TOML.replace(
            'routing_order = ["local", "modal", "hetzner", "gha"]',
            'routing_order = ["local", "modal", "gha"]',
        )
        self.assertNotEqual(config_without_hetzner, CONFIG_TOML)
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_workspace(
                Path(tmp), resources=res, config_toml=config_without_hetzner
            )
            plan = _plan(ws, job, token=True)["plan"]
            self.assertTrue(plan["accepted"])
            self.assertEqual(plan["decision"], "hetzner")
            self.assertEqual(plan["backend"], "hetzner")
            self.assertEqual(
                [entry["backend"] for entry in plan["routing_trail"]], ["hetzner"]
            )


class GpuLaneUnitTests(unittest.TestCase):
    """In-process, network-free unit tests for the GPU-lane cascade (plan §5.1) and the
    gha.gpu_enabled config toggle. select_gpu_lane is a pure function, so these need no
    subprocess or resource file."""

    def test_gpu_lane_walk_is_order_driven(self) -> None:
        class Cfg:  # only gha_gpu_enabled is consulted
            gha_gpu_enabled = False
        default = ["local", "modal", "hetzner", "gha"]
        # No local GPU, Modal up -> Modal-GPU (local skipped).
        dec, be, _ = planner.select_gpu_lane(order=default, local_gpu=False, config=Cfg(),
                                             modal_ok=(True, "ok"), gha_ok=lambda: (True, "cap"))
        self.assertEqual((dec, be), ("modal_gpu", "modal"))
        # A local GPU wins the walk (first GPU-capable lane).
        dec2, be2, _ = planner.select_gpu_lane(order=default, local_gpu=True, config=Cfg(),
                                               modal_ok=(True, "ok"), gha_ok=lambda: (True, "cap"))
        self.assertEqual((dec2, be2), ("local_gpu", "local"))
        # No local GPU and Modal down -> no GPU lane (Hetzner has none, GHA GPU off) -> None.
        dec3, be3, _ = planner.select_gpu_lane(order=default, local_gpu=False, config=Cfg(),
                                               modal_ok=(False, "out"), gha_ok=lambda: (True, "cap"))
        self.assertEqual((dec3, be3), (None, None))

    def test_gpu_lane_hetzner_always_skipped_and_gha_toggle(self) -> None:
        class Off:
            gha_gpu_enabled = False
        class On:
            gha_gpu_enabled = True
        # Reorder so Hetzner + GHA precede Modal, with Modal down, to force the walk past both.
        order = ["local", "hetzner", "gha", "modal"]
        dec_off, be_off, trail_off = planner.select_gpu_lane(
            order=order, local_gpu=False, config=Off(),
            modal_ok=(False, "out"), gha_ok=lambda: (True, "cap"))
        self.assertEqual((dec_off, be_off), (None, None))  # gha off + modal down -> no lane
        hz = next(t for t in trail_off if t["backend"] == "hetzner")
        self.assertFalse(hz["gpu_capable"])
        self.assertEqual(hz["reason"], "hetzner_no_gpu")
        gha_off = next(t for t in trail_off if t["backend"] == "gha")
        self.assertEqual(gha_off["reason"], "gha_gpu_disabled")
        # Flip gha.gpu_enabled on: GHA becomes GPU-capable and is chosen (Modal still down).
        dec_on, be_on, trail_on = planner.select_gpu_lane(
            order=order, local_gpu=False, config=On(),
            modal_ok=(False, "out"), gha_ok=lambda: (True, "within usage cap"))
        self.assertEqual((dec_on, be_on), ("gha", "gha"))
        gha_on = next(t for t in trail_on if t["backend"] == "gha")
        self.assertTrue(gha_on["gpu_capable"])
        self.assertTrue(gha_on["available"])
        # Even with GHA GPU on, Hetzner is still never GPU-capable.
        self.assertFalse(next(t for t in trail_on if t["backend"] == "hetzner")["gpu_capable"])

    def test_config_parses_gha_gpu_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(_config_text(Path(tmp) / "base", CONFIG_TOML).gha_gpu_enabled)
            self.assertFalse(_config_text(Path(tmp) / "off", GHA_CONFIG_TOML).gha_gpu_enabled)
            self.assertTrue(_config_text(Path(tmp) / "on", GHA_GPU_CONFIG_TOML).gha_gpu_enabled)


DRIVER_TOKEN = "SECRET-HCLOUD-TOKEN-offline-do-not-log"


def _make_bundle(tmp: Path, manifest: dict) -> Path:
    bundle = tmp / "bundle"
    bundle.mkdir(parents=True, exist_ok=True)
    bundle.chmod(0o700)
    manifest_path = bundle / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    manifest_path.chmod(0o600)
    run_script = bundle / "run.sh"
    run_script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    run_script.chmod(0o700)
    return bundle


class _FakeRunner:
    """Records every external command and NEVER provisions. Answers the read-only availability
    queries (`server-type list`, `datacenter list`) from a canned catalog (cpx22/cpx62/ccx63 all
    orderable in nbg1 by default; override `datacenters` / `server_types` per test) and a canned
    server list (so IP resolution works), and returns success for everything else; `fail_on`
    simulates a mid-run failure, `echo_token` proves output redaction."""

    SERVER_TYPES = [{"id": 22, "name": "cpx22"}, {"id": 62, "name": "cpx62"}, {"id": 63, "name": "ccx63"}]
    DATACENTERS = [{"id": 4, "name": "nbg1-dc3", "location": {"name": "nbg1"},
                    "server_types": {"available": [22, 62, 63], "supported": [22, 62, 63]}}]

    def __init__(self, ip: str = "203.0.113.9", fail_on: str | None = None, echo_token: bool = False,
                 datacenters: list | None = None, server_types: list | None = None,
                 ssh_keys: list | None = None, servers: list | None = None):
        self.calls: list[dict] = []
        self.ip = ip
        self.fail_on = fail_on
        self.echo_token = echo_token
        self.datacenters = self.DATACENTERS if datacenters is None else datacenters
        self.server_types = self.SERVER_TYPES if server_types is None else server_types
        # Project SSH keys, as `hcloud ssh-key list` prints them (one name per line);
        # pass [] for a project that has none.
        self.ssh_keys = ["research-key"] if ssh_keys is None else list(ssh_keys)
        # What `server list` returns; pass [] for "this job has no server".
        self.servers = servers
        self.bundle_digest: str | None = None

    def _managed_labels(self) -> dict[str, str]:
        labels = {
            "managed-by": "ai-agents-skills",
            "project-scope": TEST_PROJECT_SCOPE,
            "install-scope": TEST_INSTALL_SCOPE,
            "job-id": "jobX",
        }
        if self.bundle_digest:
            labels[hetzner_driver.BUNDLE_DIGEST_LABEL_HIGH] = self.bundle_digest[:32]
            labels[hetzner_driver.BUNDLE_DIGEST_LABEL_LOW] = self.bundle_digest[32:]
        return labels

    def __call__(self, argv, *, env, timeout):
        joined = " ".join(argv)
        self.calls.append({"argv": list(argv), "joined": joined,
                           "env_has_token": bool(env.get("HCLOUD_TOKEN"))})
        if self.fail_on and self.fail_on in joined:
            return {"returncode": 1, "stdout": "", "stderr": "simulated failure"}
        if argv and argv[0] == "ssh-keygen":
            key_path = Path(argv[argv.index("-f") + 1])
            key_path.write_text(TEST_HOST_PRIVATE_KEY, encoding="ascii")
            key_path.with_suffix(".pub").write_text(TEST_HOST_PUBLIC_KEY + "\n", encoding="ascii")
            return {"returncode": 0, "stdout": "", "stderr": ""}
        if "ssh-key" in argv and "list" in argv:
            return {"returncode": 0, "stdout": "\n".join(self.ssh_keys), "stderr": ""}
        if "datacenter" in argv and "list" in argv:
            return {"returncode": 0, "stdout": json.dumps(self.datacenters), "stderr": ""}
        if "server-type" in argv and "list" in argv:
            return {"returncode": 0, "stdout": json.dumps(self.server_types), "stderr": ""}
        if "server" in argv and "list" in argv:
            servers = self.servers if self.servers is not None else [
                {"id": 4242, "name": "ai-agents-skills-jobX", "status": "running",
                 "labels": self._managed_labels(),
                 "public_net": {"ipv4": {"ip": self.ip}}}]
            return {"returncode": 0, "stdout": json.dumps(servers), "stderr": ""}
        if "server" in argv and "create" in argv:
            server = {
                "id": 4242,
                "name": "ai-agents-skills-jobX",
                "labels": self._managed_labels(),
                "public_net": {"ipv4": {"ip": self.ip}},
            }
            return {"returncode": 0, "stdout": json.dumps(server), "stderr": ""}
        if "server" in argv and "describe" in argv:
            server = {
                "id": 4242,
                "name": "ai-agents-skills-jobX",
                "labels": self._managed_labels(),
                "public_net": {"ipv4": {"ip": self.ip}},
            }
            return {"returncode": 0, "stdout": json.dumps(server), "stderr": ""}
        stdout = f"leaked {env.get('HCLOUD_TOKEN')} value" if self.echo_token else "ok"
        return {"returncode": 0, "stdout": stdout, "stderr": ""}


def _iso(epoch: float) -> str:
    """hcloud-style ISO 8601 UTC timestamp for a given epoch (reaper age tests)."""
    from datetime import datetime, timezone

    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat()


class _ReaperRunner:
    """Records commands and NEVER provisions. Returns a configurable server list for
    `server list` and success for `server delete`, recording the deleted ids, so the reaper's
    delete set can be asserted exactly. Reused for the reconcile-before-create guard."""

    def __init__(self, servers: list[dict], *, fail_delete_ids: set[str] | None = None):
        self.servers = servers
        self.calls: list[dict] = []
        self.deleted: list[str] = []
        self.fail_delete_ids = set(fail_delete_ids or set())

    def __call__(self, argv, *, env, timeout):
        self.calls.append({"argv": list(argv), "joined": " ".join(argv),
                           "env_has_token": bool(env.get("HCLOUD_TOKEN"))})
        if "list" in argv:
            return {"returncode": 0, "stdout": json.dumps(self.servers), "stderr": ""}
        if "describe" in argv:
            target = str(argv[argv.index("describe") + 1])
            server = next(
                (entry for entry in self.servers
                 if str(entry.get("id") or entry.get("name")) == target),
                {},
            )
            return {"returncode": 0, "stdout": json.dumps(server), "stderr": ""}
        if "delete" in argv:
            if argv[-1] in self.fail_delete_ids:
                return {"returncode": 1, "stdout": "", "stderr": "simulated delete failure"}
            self.deleted.append(argv[-1])
            return {"returncode": 0, "stdout": "ok", "stderr": ""}
        return {"returncode": 0, "stdout": "ok", "stderr": ""}


class HetznerDriverTests(unittest.TestCase):
    """Offline, credential-free tests for the hcloud lifecycle driver. Every external
    command is intercepted, so no server is ever provisioned; the token guard, budget gate,
    labels, dry-run path, redaction, and guaranteed teardown are all exercised offline."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.tmp.chmod(0o700)
        previous_umask = os.umask(0o077)
        self.addCleanup(os.umask, previous_umask)
        self.config = _config(self.tmp)
        self.state = self.tmp / "state"
        self.state.mkdir(mode=0o700)
        self.config.broker_state_root = str(self.state)
        self._prev_runner = hetzner_driver.COMMAND_RUNNER
        # preflight consults hetzner_backend.probe -> the account-usable liveness hook;
        # replace it so the offline driver tests never make a real hcloud API call.
        self._prev_liveness = hetzner_backend.ACCOUNT_LIVENESS_PROBE
        hetzner_backend.ACCOUNT_LIVENESS_PROBE = lambda config, **k: {"usable": True, "reason": "test"}
        self._prev_token = os.environ.pop("HCLOUD_TOKEN", None)
        self._prev_ssh_keys = os.environ.get("HCLOUD_SSH_KEYS")
        os.environ["HCLOUD_SSH_KEYS"] = "research-key"
        self._prev_reaper_verifier = hetzner_driver.REAPER_LEASE_VERIFIER
        hetzner_driver.REAPER_LEASE_VERIFIER = lambda config: {
            "project_identity": TEST_PROJECT_IDENTITY,
            "install_scope": hetzner_driver.install_scope(config),
            "scheduler": {"kind": "systemd", "id": "aas-hetzner-reaper.timer"},
        }
        hetzner_driver._write_known_hosts(
            config=self.config,
            state_root=self.state,
            job_id="jobX",
            ip="203.0.113.9",
            public_key=TEST_HOST_PUBLIC_KEY,
        )

    def tearDown(self) -> None:
        hetzner_driver.COMMAND_RUNNER = self._prev_runner
        hetzner_backend.ACCOUNT_LIVENESS_PROBE = self._prev_liveness
        if self._prev_token is not None:
            os.environ["HCLOUD_TOKEN"] = self._prev_token
        else:
            os.environ.pop("HCLOUD_TOKEN", None)
        if self._prev_ssh_keys is not None:
            os.environ["HCLOUD_SSH_KEYS"] = self._prev_ssh_keys
        else:
            os.environ.pop("HCLOUD_SSH_KEYS", None)
        hetzner_driver.REAPER_LEASE_VERIFIER = self._prev_reaper_verifier
        self._tmp.cleanup()

    def _bundle(self, **over) -> Path:
        manifest = {"job_id": "jobX", "core_hours": 40, "parallelism": 12,
                    "memory_mb": 8192, "arch": "x86"}
        manifest.update(over)
        return _make_bundle(self.tmp, manifest)

    @staticmethod
    def _approved_digest(bundle: Path) -> str:
        return hetzner_driver._bundle_digest(bundle)

    def _up(self, **kwargs):
        approved = self._approved_digest(Path(kwargs["job_dir"]))
        kwargs.setdefault("approved_bundle_sha256", approved)
        if isinstance(hetzner_driver.COMMAND_RUNNER, _FakeRunner):
            hetzner_driver.COMMAND_RUNNER.bundle_digest = approved
        return hetzner_driver.up(**kwargs)

    def _push(self, **kwargs):
        approved = self._approved_digest(Path(kwargs["job_dir"]))
        kwargs.setdefault("approved_bundle_sha256", approved)
        if isinstance(hetzner_driver.COMMAND_RUNNER, _FakeRunner):
            hetzner_driver.COMMAND_RUNNER.bundle_digest = approved
        return hetzner_driver.push(**kwargs)

    def _oneshot(self, **kwargs):
        approved = self._approved_digest(Path(kwargs["job_dir"]))
        kwargs.setdefault("approved_bundle_sha256", approved)
        if isinstance(hetzner_driver.COMMAND_RUNNER, _FakeRunner):
            hetzner_driver.COMMAND_RUNNER.bundle_digest = approved
        return hetzner_driver.oneshot(**kwargs)

    def _project_confirmation(self) -> str:
        plan = hetzner_driver.down(
            config=self.config,
            state_root=self.state,
            all_tagged=True,
            dry_run=True,
        )
        return plan["required_confirmation"]

    @_BUNDLE_POSIX_SKIP
    def test_preflight_plans_without_provisioning(self) -> None:
        runner = _FakeRunner()
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        out = hetzner_driver.preflight(job_dir=self._bundle(), config=self.config, state_root=self.state)
        self.assertEqual(out["server_type"], "cpx62")
        self.assertEqual(out["region"], "nbg1")
        self.assertEqual(out["budget_verdict"], "auto_approve")
        self.assertFalse(out["provisioned"])
        self.assertLess(out["est_cost_eur"], 3.0)
        # preflight availability-checks the live datacenter list (read-only): only list queries,
        # never a create / delete, and it reserves nothing.
        joined = [c["joined"] for c in runner.calls]
        self.assertTrue(any("datacenter list" in j for j in joined))
        self.assertTrue(all("create" not in j and "delete" not in j for j in joined))
        self.assertFalse((self.state / "hetzner-reservations.jsonl").exists())  # reserves nothing

    @_BUNDLE_POSIX_SKIP
    def test_bundle_approval_uses_the_full_preflight_digest_and_fails_before_network(self) -> None:
        runner = _FakeRunner()
        hetzner_driver.COMMAND_RUNNER = runner
        bundle = self._bundle()
        plan = hetzner_driver.preflight(
            job_dir=bundle,
            config=self.config,
            state_root=self.state,
            availability={"nbg1": ["cpx62"]},
        )
        approved = plan["required_bundle_sha256"]
        self.assertRegex(approved, r"^[0-9a-f]{64}$")
        verified = hetzner_driver.preflight(
            job_dir=bundle,
            config=self.config,
            state_root=self.state,
            availability={"nbg1": ["cpx62"]},
            approved_bundle_sha256=approved,
        )
        self.assertTrue(verified["bundle_approval_verified"])

        (bundle / "run.sh").write_text("#!/bin/sh\necho changed\n", encoding="utf-8")
        (bundle / "run.sh").chmod(0o700)
        runner.calls.clear()
        with self.assertRaisesRegex(
            hetzner_driver.HetznerDriverError,
            "differs from the exact preflight-approved",
        ):
            hetzner_driver.up(
                job_dir=bundle,
                config=self.config,
                state_root=self.state,
                dry_run=True,
                approved_bundle_sha256=approved,
            )
        self.assertEqual(runner.calls, [])

    @_BUNDLE_POSIX_SKIP
    def test_up_requires_bundle_approval_and_splits_all_64_hex_into_labels(self) -> None:
        bundle = self._bundle()
        with self.assertRaisesRegex(
            hetzner_driver.HetznerDriverError,
            "bundle-sha256 approval",
        ):
            hetzner_driver.up(
                job_dir=bundle,
                config=self.config,
                state_root=self.state,
                dry_run=True,
            )

        out = self._up(
            job_dir=bundle,
            config=self.config,
            state_root=self.state,
            dry_run=True,
        )
        labels = out["labels"]
        reconstructed = (
            labels[hetzner_driver.BUNDLE_DIGEST_LABEL_HIGH]
            + labels[hetzner_driver.BUNDLE_DIGEST_LABEL_LOW]
        )
        self.assertEqual(reconstructed, out["bundle_digest"])
        self.assertEqual(len(reconstructed), 64)
        self.assertNotIn("bundle-digest", labels)

    def test_server_labels_never_emit_a_heartbeat_label(self) -> None:
        """The reaper's stale-heartbeat arm reads a `heartbeat` label that nothing writes.
        server_labels is the only label producer, labels are set only at create, and there is no
        add-label path, so the arm is inert. Pin that: whoever adds a writer must also correct the
        docs that describe the arm, because this test fails until they do."""
        labels = hetzner_driver.server_labels(
            "job-1", 6.0, self.config, bundle_digest="a" * 64,
        )
        self.assertNotIn("heartbeat", labels)

    def test_live_cli_requires_bundle_digest_for_create_and_upload(self) -> None:
        parser = hetzner_driver.build_parser()
        for argv in (
            ["up", "--job", "/approved/job"],
            ["push", "jobX", "--job", "/approved/job"],
            ["oneshot", "--job", "/approved/job"],
        ):
            with self.subTest(argv=argv), self.assertRaises(SystemExit):
                parser.parse_args(argv)

    def test_parse_availability_maps_ids_and_unions_datacenters(self) -> None:
        """parse_availability resolves numeric server-type ids to names and unions the orderable
        set across the datacenters in a location."""
        server_types = json.dumps(
            [{"id": 22, "name": "cpx22"}, {"id": 62, "name": "cpx62"}, {"id": 63, "name": "ccx63"}])
        datacenters = json.dumps([
            {"name": "nbg1-dc3", "location": {"name": "nbg1"}, "server_types": {"available": [22, 62]}},
            {"name": "nbg1-dc4", "location": {"name": "nbg1"}, "server_types": {"available": [63]}},
            {"name": "hel1-dc2", "location": {"name": "hel1"}, "server_types": {"available": [62]}},
        ])
        avail = hetzner_driver.parse_availability(server_types, datacenters)
        self.assertEqual(set(avail["nbg1"]), {"cpx22", "cpx62", "ccx63"})  # unioned across DCs
        self.assertEqual(avail["hel1"], ["cpx62"])

    def test_fetch_availability_uses_runner_readonly(self) -> None:
        """fetch_availability builds the {location: [orderable types]} map from the live
        datacenter list through the mockable runner, issuing only read-only list calls."""
        runner = _FakeRunner()
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        avail = hetzner_driver.fetch_availability(self.config)
        self.assertIn("cpx62", avail.get("nbg1", []))
        self.assertTrue(all("create" not in c["joined"] and "delete" not in c["joined"]
                            for c in runner.calls))

    @_BUNDLE_POSIX_SKIP
    def test_preflight_falls_back_to_next_location_on_stockout(self) -> None:
        """A stock-out of the cheapest adequate type in the preferred region degrades gracefully:
        cpx62 is out in nbg1 but orderable in hel1, so preflight reports (cpx62, hel1)."""
        runner = _FakeRunner(datacenters=[
            {"name": "nbg1-dc3", "location": {"name": "nbg1"}, "server_types": {"available": [22]}},
            {"name": "hel1-dc2", "location": {"name": "hel1"}, "server_types": {"available": [22, 62, 63]}},
        ])
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        out = hetzner_driver.preflight(job_dir=self._bundle(), config=self.config, state_root=self.state)
        self.assertEqual(out["server_type"], "cpx62")
        self.assertEqual(out["region"], "hel1")  # fell back from the stocked-out nbg1
        self.assertFalse(out["provisioned"])

    @_BUNDLE_POSIX_SKIP
    def test_preflight_falls_back_to_next_type_when_cheapest_stocked_out(self) -> None:
        """When the cheapest adequate type is out across the whole allow-list, preflight falls
        back to the next (costlier) orderable type and flags it for human confirmation."""
        runner = _FakeRunner(datacenters=[
            {"name": "nbg1-dc3", "location": {"name": "nbg1"}, "server_types": {"available": [22, 63]}},
            {"name": "hel1-dc2", "location": {"name": "hel1"}, "server_types": {"available": [22, 63]}},
        ])
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        out = hetzner_driver.preflight(job_dir=self._bundle(), config=self.config, state_root=self.state)
        self.assertEqual(out["server_type"], "ccx63")
        self.assertEqual(out["region"], "nbg1")
        self.assertEqual(out["budget_verdict"], "needs_human_confirmation")  # ccx63 worst-case > cap

    @_BUNDLE_POSIX_SKIP
    def test_preflight_reports_no_orderable_server_on_full_stockout(self) -> None:
        """A full stock-out (only the too-small cpx22 orderable) makes the lane report no
        orderable server instead of planning an unprovisionable type."""
        runner = _FakeRunner(datacenters=[
            {"name": "nbg1-dc3", "location": {"name": "nbg1"}, "server_types": {"available": [22]}},
        ])
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        out = hetzner_driver.preflight(job_dir=self._bundle(), config=self.config, state_root=self.state)
        self.assertIsNone(out["server_type"])
        self.assertFalse(out["available"])
        self.assertEqual(out["budget_verdict"], "no_orderable_server")

    @_BUNDLE_POSIX_SKIP
    def test_up_provisions_in_fallback_location_on_regional_stockout(self) -> None:
        """Regional stock-out degrades gracefully on the provisioning path: cpx62 is out in nbg1
        but orderable in hel1, so up provisions cpx62 in hel1 (the create carries --location hel1)."""
        runner = _FakeRunner(datacenters=[
            {"name": "nbg1-dc3", "location": {"name": "nbg1"}, "server_types": {"available": [22]}},
            {"name": "hel1-dc2", "location": {"name": "hel1"}, "server_types": {"available": [22, 62, 63]}},
        ])
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        out = self._up(job_dir=self._bundle(), config=self.config, state_root=self.state, confirm=True)
        self.assertTrue(out["provisioned"])
        self.assertEqual(out["server_type"], "cpx62")
        self.assertEqual(out["location"], "hel1")  # fell back from the stocked-out nbg1
        create = next(c for c in runner.calls if "create" in c["joined"])
        self.assertIn("--location hel1", create["joined"])

    @_BUNDLE_POSIX_SKIP
    def test_up_budget_gate_still_guards_costlier_fallback_type(self) -> None:
        """The type fallback stays under the fail-closed budget gate: with cpx62 stocked out and
        only ccx63 orderable, up resolves ccx63 but the gate refuses it (worst-case over the
        per-job cap) before any create."""
        runner = _FakeRunner(datacenters=[
            {"name": "nbg1-dc3", "location": {"name": "nbg1"}, "server_types": {"available": [22, 63]}},
        ])
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        with self.assertRaises(hetzner_backend.HetznerBudgetError):
            self._up(job_dir=self._bundle(), config=self.config, state_root=self.state, confirm=True)
        self.assertTrue(all("create" not in c["joined"] for c in runner.calls))  # gated before create

    @_BUNDLE_POSIX_SKIP
    def test_up_dry_run_no_reservation_no_call_no_token_on_argv(self) -> None:
        runner = _FakeRunner()
        hetzner_driver.COMMAND_RUNNER = runner
        out = self._up(job_dir=self._bundle(), config=self.config, state_root=self.state, dry_run=True)
        self.assertTrue(out["dry_run"])
        self.assertFalse(out["provisioned"])
        self.assertEqual(out["command"][:3], ["hcloud", "server", "create"])
        joined = " ".join(out["command"])
        self.assertNotIn(DRIVER_TOKEN, joined)
        self.assertIn("managed-by=ai-agents-skills", joined)
        self.assertIn(f"install-scope={TEST_INSTALL_SCOPE}", joined)
        self.assertNotIn("test-install", joined)
        self.assertIn("job-id=jobX", joined)
        self.assertEqual(runner.calls, [])
        self.assertFalse((self.state / "hetzner-reservations.jsonl").exists())

    def test_install_scope_separates_two_runtime_roots_with_the_same_install_id(self) -> None:
        config = mock.Mock(install_id="same-hostname")
        for name in ("runtime-a", "runtime-b"):
            config_dir = self.tmp / name / "config"
            config_dir.mkdir(parents=True)
            (config_dir / "research-compute.toml").write_text("", encoding="utf-8")
        with mock.patch.dict(os.environ, {"AAS_RUNTIME_WORKSPACE": str(self.tmp / "runtime-a")}):
            first = hetzner_driver.install_scope(config)
        with mock.patch.dict(os.environ, {"AAS_RUNTIME_WORKSPACE": str(self.tmp / "runtime-b")}):
            second = hetzner_driver.install_scope(config)

        self.assertNotEqual(first, second)
        self.assertNotIn("same-hostname", first + second)

    def test_runtime_workspace_ignores_a_runner_pin_without_broker_config(self) -> None:
        pinned = self.tmp / "immutable-generation"
        pinned.mkdir()
        with mock.patch.dict(os.environ, {"AAS_RUNTIME_WORKSPACE": str(pinned)}):
            resolved = hetzner_driver.runtime_workspace()
        self.assertNotEqual(resolved, pinned.resolve())
        self.assertEqual(resolved, hetzner_driver.workspace_root())

    def test_reaper_main_drops_a_configless_workspace_override(self) -> None:
        """A detached reaper launched by the immutable-generation runner inherits workspace
        overrides that name the read-only runtime root; main must drop them exactly like the
        lane entrypoint so config and state resolve to the real broker data workspace (cwd)."""
        ws = _make_workspace(self.tmp / "reaper-ws")
        pinned = self.tmp / "immutable-generation-runtime"
        pinned.mkdir()
        captured = {}

        def _fake_reap(*, config, state_root, dry_run, heartbeat_max_seconds):
            captured["config"] = config
            captured["state_root"] = state_root
            return {"action": "reap", "errors": []}

        overrides = {
            "AAS_RUNTIME_WORKSPACE": str(pinned),
            "OPENCLAW_WORKSPACE": str(pinned),
            "CODEX_RUNTIME_WORKSPACE": str(pinned),
        }
        previous_cwd = os.getcwd()
        os.chdir(ws)
        try:
            with mock.patch.dict(os.environ, overrides), \
                    mock.patch.object(hetzner_reaper, "reap", _fake_reap), \
                    contextlib.redirect_stdout(io.StringIO()):
                exit_code = hetzner_reaper.main(["reap", "--dry-run"])
        finally:
            os.chdir(previous_cwd)
        self.assertEqual(exit_code, 0)
        self.assertEqual(captured["config"].install_id, "test-install")
        self.assertEqual(Path(captured["state_root"]).is_relative_to(ws.resolve()), True)

    def test_runtime_workspace_prefers_the_compute_pin_over_a_configured_runner_workspace(self) -> None:
        """The runner exports its own runtime workspace unconditionally, and that workspace
        can carry a broker config of its own. An explicit operator pin must still win, or
        the scheduled reaper and the provisioner derive different install scopes from the
        same configuration file and every lease-gated verb fails closed."""
        config = mock.Mock(install_id="same-install")
        for name in ("runner-workspace", "pinned-workspace"):
            config_dir = self.tmp / name / "config"
            config_dir.mkdir(parents=True)
            (config_dir / "research-compute.toml").write_text("", encoding="utf-8")
        runner = self.tmp / "runner-workspace"
        pinned = self.tmp / "pinned-workspace"

        with mock.patch.dict(os.environ, {"AAS_RUNTIME_WORKSPACE": str(runner)}):
            runner_scope = hetzner_driver.install_scope(config)
        with mock.patch.dict(
            os.environ,
            {
                "AAS_RUNTIME_WORKSPACE": str(runner),
                "AAS_AUTOLOOP_COMPUTE_WORKSPACE": str(pinned),
            },
        ):
            resolved = hetzner_driver.runtime_workspace()
            pinned_scope = hetzner_driver.install_scope(config)

        self.assertEqual(resolved, pinned.resolve())
        self.assertNotEqual(runner_scope, pinned_scope)

    def test_runtime_workspace_ignores_a_compute_pin_without_broker_config(self) -> None:
        """An absolute pin that carries no broker configuration cannot hold broker state,
        so resolution falls through to the runner export exactly as before."""
        runner = self.tmp / "runner-workspace"
        (runner / "config").mkdir(parents=True)
        (runner / "config" / "research-compute.toml").write_text("", encoding="utf-8")
        pinned = self.tmp / "configless-pin"
        pinned.mkdir()
        with mock.patch.dict(
            os.environ,
            {
                "AAS_RUNTIME_WORKSPACE": str(runner),
                "AAS_AUTOLOOP_COMPUTE_WORKSPACE": str(pinned),
            },
        ):
            resolved = hetzner_driver.runtime_workspace()
        self.assertEqual(resolved, runner.resolve())

    def test_runtime_workspace_rejects_a_relative_compute_pin(self) -> None:
        with mock.patch.dict(os.environ, {"AAS_AUTOLOOP_COMPUTE_WORKSPACE": "relative/pin"}):
            with self.assertRaises(hetzner_driver.HetznerDriverError):
                hetzner_driver.runtime_workspace()

    def test_reaper_main_prefers_the_compute_pin_over_a_configured_runner_workspace(self) -> None:
        """The live failure this closes: the scheduled reaper inherits AAS_RUNTIME_WORKSPACE
        from the runner, that workspace happens to hold its own research-compute.toml, and
        the billing stopper silently guards a different lane than the operator configured."""
        ws = _make_workspace(self.tmp / "pinned-ws")
        runner = _make_workspace(
            self.tmp / "runner-ws",
            config_toml=CONFIG_TOML.replace(
                'install_id = "test-install"', 'install_id = "runner-install"'
            ),
        )
        captured = {}

        def _fake_reap(*, config, state_root, dry_run, heartbeat_max_seconds):
            captured["config"] = config
            captured["state_root"] = state_root
            return {"action": "reap", "errors": []}

        overrides = {
            "AAS_RUNTIME_WORKSPACE": str(runner),
            "OPENCLAW_WORKSPACE": str(runner),
            "CODEX_RUNTIME_WORKSPACE": str(runner),
            "AAS_AUTOLOOP_COMPUTE_WORKSPACE": str(ws),
        }
        with mock.patch.dict(os.environ, overrides), \
                mock.patch.object(hetzner_reaper, "reap", _fake_reap), \
                contextlib.redirect_stdout(io.StringIO()):
            exit_code = hetzner_reaper.main(["reap", "--dry-run"])
        self.assertEqual(exit_code, 0)
        self.assertEqual(captured["config"].install_id, "test-install")
        self.assertTrue(Path(captured["state_root"]).is_relative_to(ws.resolve()))

    def test_host_pin_uses_the_plain_default_port_known_hosts_form(self) -> None:
        """OpenSSH looks up the plain host form for default-port connections; the bracketed
        [ip]:22 form matches only non-standard ports, so a bracketed pin would fail strict
        host-key checking on every port-22 connection."""
        path = hetzner_driver._known_hosts_path(self.config, "jobX", self.state)
        line = path.read_text(encoding="ascii")
        self.assertTrue(line.startswith("203.0.113.9 ssh-ed25519 "))
        options = hetzner_driver._ssh_options(
            config=self.config, state_root=self.state, job_id="jobX", ip="203.0.113.9")
        self.assertIn(f"UserKnownHostsFile={path}", options)

    def test_up_refuses_without_token_and_without_confirm(self) -> None:
        hetzner_driver.COMMAND_RUNNER = _FakeRunner()
        with self.assertRaises(hetzner_driver.HetznerDriverError):  # no token
            self._up(job_dir=self._bundle(), config=self.config, state_root=self.state, confirm=True)
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        with self.assertRaises(hetzner_driver.HetznerDriverError):  # token but no confirm
            self._up(job_dir=self._bundle(), config=self.config, state_root=self.state, confirm=False)
        self.assertFalse((self.state / "hetzner-reservations.jsonl").exists())  # fail-closed: no reservation

    @_BUNDLE_POSIX_SKIP
    def test_native_windows_live_provisioning_fails_closed_without_durable_reaper(self) -> None:
        with mock.patch.object(hetzner_driver.os, "name", "nt"):
            with self.assertRaises(hetzner_driver.HetznerDriverError) as ctx:
                hetzner_driver._require_durable_reaper_for_live_provisioning(self.config)
        self.assertIn("durable Task Scheduler reaper", str(ctx.exception))

        runner = _FakeRunner()
        hetzner_driver.COMMAND_RUNNER = runner
        refusal = hetzner_driver.HetznerDriverError("durable reaper unavailable")
        with mock.patch.object(
            hetzner_driver,
            "_require_durable_reaper_for_live_provisioning",
            side_effect=refusal,
        ) as gate:
            with self.assertRaises(hetzner_driver.HetznerDriverError):
                self._up(
                    job_dir=self._bundle(), config=self.config, state_root=self.state,
                    confirm=True,
                )
        gate.assert_called_once_with(self.config)
        self.assertTrue(all("create" not in call["joined"] for call in runner.calls))

    @_BUNDLE_POSIX_SKIP
    def test_posix_live_provisioning_requires_operator_reaper_attestation(self) -> None:
        runner = _FakeRunner()
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        with mock.patch.object(
            hetzner_driver,
            "REAPER_LEASE_VERIFIER",
            side_effect=hetzner_driver.HetznerDriverError("durable reaper lease is stale"),
        ):
            with self.assertRaisesRegex(
                hetzner_driver.HetznerDriverError,
                "reaper lease is stale",
            ):
                self._up(
                    job_dir=self._bundle(),
                    config=self.config,
                    state_root=self.state,
                    confirm=True,
                )

        self.assertEqual(runner.calls, [])

    @_GETEUID_POSIX_SKIP
    def test_reaper_lease_is_fresh_project_scope_and_scheduler_bound(self) -> None:
        from datetime import datetime, timezone

        lease_path = Path(self.config.hetzner_reaper_lease_file)
        now = time.time()
        payload = {
            "version": 1,
            "project_identity": TEST_PROJECT_IDENTITY,
            "install_scope": hetzner_driver.install_scope(self.config),
            "config_digest": hetzner_driver._reaper_config_digest(self.config),
            "scheduler": {
                "kind": "systemd",
                "id": self.config.hetzner_reaper_scheduler_id,
                "active": True,
            },
            "issued_at": datetime.fromtimestamp(now, tz=timezone.utc).isoformat(),
            "expires_at": datetime.fromtimestamp(now + 300, tz=timezone.utc).isoformat(),
        }
        lease_path.write_text(json.dumps(payload), encoding="utf-8")
        lease_path.chmod(0o600)
        real_fstat = os.fstat

        def owner_owned_fstat(descriptor):
            info = real_fstat(descriptor)
            return mock.Mock(
                st_uid=os.getuid(),
                st_mode=info.st_mode,
                st_nlink=info.st_nlink,
                st_dev=info.st_dev,
                st_ino=info.st_ino,
                st_size=info.st_size,
                st_mtime=info.st_mtime,
                st_mtime_ns=info.st_mtime_ns,
                st_ctime_ns=info.st_ctime_ns,
            )

        with (
            mock.patch.object(
                hetzner_driver,
                "_require_owner_protected_parent_chain",
            ),
            mock.patch.object(hetzner_driver.os, "fstat", side_effect=owner_owned_fstat),
        ):
            evidence = hetzner_driver._verify_durable_reaper_lease(self.config)
        self.assertEqual(evidence["project_identity"], TEST_PROJECT_IDENTITY)
        self.assertEqual(
            evidence["scheduler"]["id"], self.config.hetzner_reaper_scheduler_id
        )

        payload["scheduler"]["id"] = "wrong-scheduler"
        lease_path.write_text(json.dumps(payload), encoding="utf-8")
        lease_path.chmod(0o600)
        with (
            mock.patch.object(
                hetzner_driver,
                "_require_owner_protected_parent_chain",
            ),
            mock.patch.object(hetzner_driver.os, "fstat", side_effect=owner_owned_fstat),
            self.assertRaisesRegex(
                hetzner_driver.HetznerDriverError, "active scheduler"
            ),
        ):
            hetzner_driver._verify_durable_reaper_lease(self.config)

    def _write_reaper_lease(self, *, age: int = 0, scheduler_id: str | None = None) -> Path:
        now = time.time() - age
        payload = {
            "version": 1,
            "project_identity": TEST_PROJECT_IDENTITY,
            "install_scope": hetzner_driver.install_scope(self.config),
            "config_digest": hetzner_driver._reaper_config_digest(self.config),
            "scheduler": {
                "kind": "cron",
                "id": scheduler_id or self.config.hetzner_reaper_scheduler_id,
                "active": True,
            },
            "issued_at": _iso(now),
            "expires_at": _iso(now + 300),
        }
        path = Path(self.config.hetzner_reaper_lease_file)
        path.write_text(json.dumps(payload), encoding="utf-8")
        path.chmod(0o600)
        return path

    @_GETEUID_POSIX_SKIP
    def test_owner_protected_parent_chain_predicate(self) -> None:
        owner = os.getuid()
        foreign = owner + 10000
        cases = (
            (owner, 0o755, None, True),
            (0, 0o755, None, True),
            (0, 0o1777, None, True),
            (owner, 0o775, None, False),
            (foreign, 0o755, None, False),
            (foreign, 0o755, foreign, True),
        )
        for uid, mode, explicit_owner, accepted in cases:
            # Patch ``Path.stat``, not ``os.stat``: on Python 3.10 ``pathlib`` binds
            # ``stat = os.stat`` into ``_NormalAccessor`` at import time, so patching the
            # module's ``os`` never reaches ``current.stat()`` and the predicate below runs
            # against a real syscall on a path that does not exist.
            with self.subTest(uid=uid, mode=oct(mode), owner_uid=explicit_owner), mock.patch.object(
                Path, "stat",
                return_value=mock.Mock(st_uid=uid, st_mode=stat.S_IFDIR | mode),
            ):
                if accepted:
                    hetzner_driver._require_owner_protected_parent_chain(
                        Path("/owner-controlled"), label="test lease", owner_uid=explicit_owner,
                    )
                else:
                    with self.assertRaisesRegex(hetzner_driver.HetznerDriverError, "owner-controlled"):
                        hetzner_driver._require_owner_protected_parent_chain(
                            Path("/owner-controlled"), label="test lease", owner_uid=explicit_owner,
                        )

    @_GETEUID_POSIX_SKIP
    def test_reaper_lease_is_refused_when_group_readable(self) -> None:
        path = self._write_reaper_lease()
        path.chmod(0o640)
        with self.assertRaises(hetzner_driver.HetznerDriverError) as raised:
            hetzner_driver._verify_durable_reaper_lease(self.config)
        self.assertEqual(
            str(raised.exception),
            "durable reaper lease must be owner-owned, regular, single-link, "
            "bounded, and private (0600)",
        )

    @_GETEUID_POSIX_SKIP
    def test_reaper_lease_is_refused_when_configured_under_etc(self) -> None:
        home = self.tmp / "home"
        home.mkdir(mode=0o700)
        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            default = _config_text(self.tmp / "default", CONFIG_TOML)
            self.assertEqual(
                default.hetzner_reaper_lease_file,
                str(home / ".local/state/ai-agents-skills/hetzner-reaper-lease.json"),
            )
            expanded = _config_text(
                self.tmp / "expanded",
                CONFIG_TOML.replace("[hetzner]", '[hetzner]\nreaper_lease_file = "~/lease.json"'),
            )
            self.assertEqual(expanded.hetzner_reaper_lease_file, str(home / "lease.json"))
        link = self.tmp / "legacy-lease-parent"
        link.symlink_to("/etc", target_is_directory=True)
        for index, parent in enumerate(("/etc", "/usr", "/opt", str(link))):
            with self.subTest(parent=parent):
                with self.assertRaises(ValueError) as raised:
                    _config_text(
                        self.tmp / f"refused-{index}",
                        CONFIG_TOML.replace(
                            "[hetzner]", f'[hetzner]\nreaper_lease_file = "{parent}/reaper-lease.json"',
                        ),
                    )
                self.assertEqual(
                    str(raised.exception),
                    "reaper lease path must be owner-controlled; move it under $HOME "
                    "(default ~/.local/state/ai-agents-skills/hetzner-reaper-lease.json)",
                )

    def test_a_symlinked_denied_root_is_still_refused(self) -> None:
        """Resolving only the candidate lets a symlinked root through.

        macOS resolves /etc to /private/etc, so /etc/reaper-lease.json resolved
        to a path under no listed root and the guard let a root-owned lease
        pass. The subTest above cannot see that: on Linux those three roots are
        real directories. A temporary symlinked root reproduces the shape on
        every platform, so the regression is caught where CI actually runs.
        """

        real_root = self.tmp / "private" / "denied"
        real_root.mkdir(parents=True)
        linked_root = self.tmp / "denied"
        linked_root.symlink_to(real_root, target_is_directory=True)
        lease_path = linked_root / "reaper-lease.json"
        with mock.patch.object(rc_config, "LEASE_DENIED_ROOTS", (str(linked_root),)):
            with self.assertRaises(ValueError) as raised:
                _config_text(
                    self.tmp / "refused-symlinked-root",
                    CONFIG_TOML.replace(
                        "[hetzner]",
                        f"[hetzner]\nreaper_lease_file = {json.dumps(str(lease_path))}",
                    ),
                )
        self.assertIn("owner-controlled", str(raised.exception))

    @_GETEUID_POSIX_SKIP
    def test_reaper_lease_binding_mismatch_message(self) -> None:
        self.config.hetzner_reaper_scheduler_id = "cron:user:me"
        self._write_reaper_lease(scheduler_id="cron:user:other")
        with self.assertRaises(hetzner_driver.HetznerDriverError) as raised:
            hetzner_driver._verify_durable_reaper_lease(self.config)
        self.assertEqual(str(raised.exception), "durable reaper lease is not bound to the active scheduler")

    @_GETEUID_POSIX_SKIP
    def test_doctor_reports_reaper_lease_field(self) -> None:
        state_root = self.tmp / "doctor-must-not-create-state"
        for state in ("missing", "stale", "fresh"):
            with self.subTest(state=state):
                if state != "missing":
                    self._write_reaper_lease(age=1800 if state == "stale" else 0)
                before = {path.relative_to(self.tmp) for path in self.tmp.rglob("*")}
                output = io.StringIO()
                with mock.patch.object(hetzner_driver, "_load", return_value=(self.config, state_root)), contextlib.redirect_stdout(output):
                    result = hetzner_driver.main(["doctor"])
                self.assertEqual(result, 0)
                self.assertEqual({path.relative_to(self.tmp) for path in self.tmp.rglob("*")}, before)
                lease = json.loads(output.getvalue())["reaper_lease"]
                self.assertEqual(set(lease), {"present", "fresh", "age_seconds", "scheduler_kind", "scheduler_id", "error"})
                if state == "missing":
                    self.assertFalse(lease["present"])
                    self.assertFalse(lease["fresh"])
                    self.assertIsNone(lease["error"])
                elif state == "stale":
                    self.assertFalse(lease["present"])
                    self.assertFalse(lease["fresh"])
                    self.assertEqual(lease["error"], "durable reaper lease is stale or expired")
                else:
                    self.assertTrue(lease["present"])
                    self.assertTrue(lease["fresh"])
                    self.assertIsNone(lease["error"])
                    self.assertIsInstance(lease["age_seconds"], int)
                    self.assertLessEqual(lease["age_seconds"], 2)
                    self.assertEqual(lease["scheduler_kind"], "cron")
                    self.assertEqual(lease["scheduler_id"], self.config.hetzner_reaper_scheduler_id)

    @_BUNDLE_POSIX_SKIP
    def test_up_confirm_reserves_budget_and_keeps_token_off_argv(self) -> None:
        runner = _FakeRunner()
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        out = self._up(job_dir=self._bundle(), config=self.config, state_root=self.state, confirm=True)
        self.assertTrue(out["provisioned"])
        self.assertEqual(out["server_type"], "cpx62")
        self.assertEqual(out["location"], "nbg1")
        self.assertGreater(out["reservation"]["reserved"], 0.0)
        self.assertTrue((self.state / "hetzner-reservations.jsonl").exists())
        create = next(c for c in runner.calls if "create" in c["joined"])
        self.assertNotIn(DRIVER_TOKEN, create["joined"])  # token never on argv
        self.assertTrue(create["env_has_token"])          # token travels via env
        self.assertIn("managed-by=ai-agents-skills", create["joined"])
        self.assertIn(f"install-scope={TEST_INSTALL_SCOPE}", create["joined"])
        self.assertIn("job-id=jobX", create["joined"])

    def test_run_hcloud_passes_token_via_env_and_redacts_output(self) -> None:
        runner = _FakeRunner(echo_token=True)
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        res = hetzner_driver.run_hcloud(["version"])
        self.assertNotIn(DRIVER_TOKEN, res["stdout"])  # redacted on surfaced output
        self.assertIn("<REDACTED_HCLOUD_TOKEN>", res["stdout"])
        self.assertNotIn(DRIVER_TOKEN, runner.calls[-1]["joined"])
        self.assertTrue(runner.calls[-1]["env_has_token"])

    def test_run_hcloud_refuses_without_token(self) -> None:
        hetzner_driver.COMMAND_RUNNER = _FakeRunner()
        with self.assertRaises(hetzner_driver.HetznerDriverError):
            hetzner_driver.run_hcloud(["version"])

    def test_subprocess_environments_are_minimal_and_token_is_hcloud_only(self) -> None:
        calls: list[dict] = []

        def runner(argv, *, env, timeout):
            calls.append({"argv": list(argv), "env": dict(env), "timeout": timeout})
            return {"returncode": 0, "stdout": "ok", "stderr": ""}

        hetzner_driver.COMMAND_RUNNER = runner
        sensitive = {
            "HCLOUD_TOKEN",
            "AXLE_API_KEY",
            "ZENODO_TOKEN",
            "OPENAI_API_KEY",
            "KAGGLE_API_TOKEN",
            "AAS_COMPUTE_SECRETS_FILE",
            "AAS_SKILL_SECRETS_FILE",
        }
        with mock.patch.dict(
            os.environ,
            {
                "HCLOUD_TOKEN": DRIVER_TOKEN,
                "AXLE_API_KEY": "unrelated-axle",
                "ZENODO_TOKEN": "unrelated-zenodo",
                "OPENAI_API_KEY": "unrelated-provider",
                "KAGGLE_API_TOKEN": "cross-lane",
                "AAS_COMPUTE_SECRETS_FILE": "/private/compute.env",
                "AAS_SKILL_SECRETS_FILE": "/private/skill.env",
                "PATH": "/tmp/hostile-path",
            },
            clear=False,
        ):
            hetzner_driver.run_hcloud(["version"])
            hetzner_driver._run(["ssh", "-V"])

        hcloud_env = calls[0]["env"]
        ssh_env = calls[1]["env"]
        self.assertEqual(sensitive & set(hcloud_env), {"HCLOUD_TOKEN"})
        self.assertEqual(hcloud_env["HCLOUD_TOKEN"], DRIVER_TOKEN)
        self.assertFalse(sensitive & set(ssh_env))
        self.assertNotIn("/tmp/hostile-path", hcloud_env.get("PATH", ""))
        self.assertNotIn("/tmp/hostile-path", ssh_env.get("PATH", ""))

    def test_default_runner_uses_pinned_absolute_tool_not_path(self) -> None:
        pinned = self.tmp / "trusted-ssh"
        pinned.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        pinned.chmod(0o755)
        completed = mock.Mock(returncode=0, stdout="", stderr="")
        with mock.patch.dict(
            os.environ,
            {"AAS_HETZNER_SSH_BIN": str(pinned)},
            clear=False,
        ), mock.patch("subprocess.run", return_value=completed) as run_mock:
            hetzner_driver._default_command_runner(
                ["ssh", "-V"],
                env={"PATH": "/tmp/hostile-path"},
                timeout=5.0,
            )

        invoked = run_mock.call_args.args[0]
        self.assertEqual(invoked[0], str(pinned.resolve()))
        self.assertNotEqual(invoked[0], "ssh")

    def test_server_list_shapes_fail_closed_for_count_and_down(self) -> None:
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        for payload in ("not-json", "{}", "null", '[{"id": 1}, "bad-record"]'):
            with self.subTest(payload=payload):
                calls: list[list[str]] = []

                def runner(argv, *, env, timeout):
                    calls.append(list(argv))
                    return {"returncode": 0, "stdout": payload, "stderr": ""}

                hetzner_driver.COMMAND_RUNNER = runner
                with self.assertRaises(hetzner_driver.HetznerDriverError):
                    hetzner_driver.count_managed_servers(self.config)
                with self.assertRaises(hetzner_driver.HetznerDriverError):
                    hetzner_driver.down(
                        config=self.config,
                        job_id="jobX",
                        confirm=True,
                        allow_unfetched=True,
                    )
                self.assertFalse(any("delete" in argv for argv in calls))

    def test_down_dry_run_and_confirm_paths(self) -> None:
        runner = _FakeRunner()
        hetzner_driver.COMMAND_RUNNER = runner
        dry = hetzner_driver.down(config=self.config, job_id="jobX", dry_run=True)
        self.assertTrue(dry["dry_run"])
        self.assertEqual(
            dry["selector"], hetzner_driver.managed_selector(self.config, job_id="jobX")
        )
        self.assertEqual(runner.calls, [])
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        # allow_unfetched: this covers the delete plumbing, not the results interlock.
        out = hetzner_driver.down(config=self.config, state_root=self.state, job_id="jobX",
                                  confirm=True, allow_unfetched=True)
        self.assertTrue(out["destroyed"])
        self.assertTrue(any("delete" in c["joined"] for c in runner.calls))

    def test_down_refuses_without_confirm(self) -> None:
        hetzner_driver.COMMAND_RUNNER = _FakeRunner()
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        with self.assertRaises(hetzner_driver.HetznerDriverError):
            hetzner_driver.down(config=self.config, job_id="jobX", confirm=False)

    # -- unfetched-results interlock ------------------------------------------

    def test_down_refuses_a_job_whose_results_were_never_fetched(self) -> None:
        """Destroying is the only copy: a job teardown with no recorded fetch must abort.

        This is the observed loss. An agent hand-rolled its own `scp`, sent it to a
        relative path that did not exist (`scp: local mkdir "results/iter003/": No such
        file or directory`), logged `fetched 0 unit files`, and then called this verb --
        which destroyed the server and with it a completed 28-unit run.
        """
        runner = _FakeRunner()
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        with self.assertRaises(hetzner_driver.HetznerDriverError) as ctx:
            hetzner_driver.down(config=self.config, state_root=self.state, job_id="jobX", confirm=True)
        self.assertIn("fetch", str(ctx.exception))
        # Fail-closed: it aborted BEFORE issuing the irreversible delete.
        self.assertTrue(all("delete" not in c["joined"] for c in runner.calls))

    def test_down_proceeds_once_a_fetch_is_recorded(self) -> None:
        runner = _FakeRunner()
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        hetzner_driver.fetch(job_id="jobX", config=self.config, dest=self.tmp / "out",
                             state_root=self.state)
        out = hetzner_driver.down(config=self.config, state_root=self.state, job_id="jobX", confirm=True)
        self.assertTrue(out["destroyed"])
        self.assertTrue(any("delete" in c["joined"] for c in runner.calls))

    def test_down_allow_unfetched_is_an_explicit_override(self) -> None:
        runner = _FakeRunner()
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        out = hetzner_driver.down(config=self.config, state_root=self.state, job_id="jobX",
                                  confirm=True, allow_unfetched=True)
        self.assertTrue(out["destroyed"])

    def test_explicit_all_kill_switch_is_never_blocked_by_the_interlock(self) -> None:
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        runner = _FakeRunner()
        hetzner_driver.COMMAND_RUNNER = runner
        out = hetzner_driver.down(
            config=self.config,
            state_root=self.state,
            confirm=True,
            all_tagged=True,
            project_confirmation=self._project_confirmation(),
        )
        self.assertTrue(out["destroyed"])
        self.assertTrue(any("delete" in c["joined"] for c in runner.calls))

    @_STATE_DACL_SKIP
    def test_down_orphans_deletes_only_current_scope_jobs_absent_from_authoritative_ledger(self) -> None:
        other_scope = hetzner_driver.install_scope(mock.Mock(install_id="other-install"))
        servers = [
            {"id": 81, "labels": {
                "managed-by": "ai-agents-skills", "project-scope": TEST_PROJECT_SCOPE,
                "install-scope": TEST_INSTALL_SCOPE,
                "job-id": "active-job"}},
            {"id": 82, "labels": {
                "managed-by": "ai-agents-skills", "project-scope": TEST_PROJECT_SCOPE,
                "install-scope": TEST_INSTALL_SCOPE,
                "job-id": "orphan-job"}},
            {"id": 83, "labels": {
                "managed-by": "ai-agents-skills", "project-scope": TEST_PROJECT_SCOPE,
                "install-scope": other_scope,
                "job-id": "foreign-job"}},
        ]
        runner = _ReaperRunner(servers)
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        budget_ledger.reserve(self.state, "hetzner", "active-job", 1.0, "eur")

        out = hetzner_driver.down(
            config=self.config,
            state_root=self.state,
            orphans=True,
            confirm=True,
        )

        self.assertEqual(runner.deleted, ["82"])
        self.assertEqual(out["destroyed"], ["82"])
        self.assertTrue(any("server list" in call["joined"] for call in runner.calls))

    def test_down_orphans_fails_closed_without_authoritative_ledger(self) -> None:
        runner = _ReaperRunner([{
            "id": 91,
            "labels": {
                "managed-by": "ai-agents-skills",
                "project-scope": TEST_PROJECT_SCOPE,
                "install-scope": TEST_INSTALL_SCOPE,
                "job-id": "maybe-active",
            },
        }])
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN

        with self.assertRaises(hetzner_driver.HetznerDriverError):
            hetzner_driver.down(
                config=self.config,
                state_root=self.state,
                orphans=True,
                confirm=True,
            )

        self.assertEqual(runner.deleted, [])

    def test_down_server_id_refuses_a_server_from_another_install(self) -> None:
        other_scope = hetzner_driver.install_scope(mock.Mock(install_id="other-install"))
        runner = _ReaperRunner([{
            "id": 88,
            "name": "other-install-server",
            "labels": {
                "managed-by": "ai-agents-skills",
                "project-scope": TEST_PROJECT_SCOPE,
                "install-scope": other_scope,
            },
        }])
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN

        with self.assertRaises(hetzner_driver.HetznerDriverError):
            hetzner_driver.down(
                config=self.config, state_root=self.state, server_id="88", confirm=True
            )

        self.assertTrue(all("delete" not in call["joined"] for call in runner.calls))

    def test_down_job_locally_rechecks_exact_job_label(self) -> None:
        servers = [
            {"id": 71, "name": "requested", "labels": {
                "managed-by": "ai-agents-skills", "project-scope": TEST_PROJECT_SCOPE,
                "install-scope": TEST_INSTALL_SCOPE,
                "job-id": "requested-job"}},
            {"id": 72, "name": "same-install-other-job", "labels": {
                "managed-by": "ai-agents-skills", "project-scope": TEST_PROJECT_SCOPE,
                "install-scope": TEST_INSTALL_SCOPE,
                "job-id": "other-job"}},
        ]
        # This fake deliberately ignores hcloud's selector and returns both records. The local
        # defense must still keep the job-scoped teardown from broadening within the install.
        runner = _ReaperRunner(servers)
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN

        out = hetzner_driver.down(
            config=self.config, state_root=self.state, job_id="requested-job",
            confirm=True, allow_unfetched=True,
        )

        self.assertEqual(runner.deleted, ["71"])
        self.assertEqual(out["destroyed"], ["71"])

    @_STATE_DACL_SKIP
    def test_down_audit_failure_reconciles_and_continues(self) -> None:
        servers = [
            {"id": 11, "name": "first", "labels": {
                "managed-by": "ai-agents-skills", "project-scope": TEST_PROJECT_SCOPE,
                "install-scope": TEST_INSTALL_SCOPE,
                "job-id": "first-job"}},
            {"id": 12, "name": "second", "labels": {
                "managed-by": "ai-agents-skills", "project-scope": TEST_PROJECT_SCOPE,
                "install-scope": TEST_INSTALL_SCOPE,
                "job-id": "second-job"}},
        ]
        runner = _ReaperRunner(servers)
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        budget_ledger.reserve(self.state, "hetzner", "first-job", 1.0, "eur")
        budget_ledger.reserve(self.state, "hetzner", "second-job", 1.0, "eur")

        with mock.patch.object(hetzner_audit, "append", side_effect=OSError("read-only audit")):
            out = hetzner_driver.down(
                config=self.config, state_root=self.state, all_tagged=True, confirm=True,
                project_confirmation=self._project_confirmation(),
            )

        self.assertEqual(runner.deleted, ["11", "12"])
        self.assertEqual(budget_ledger.outstanding(self.state, "hetzner"), 0.0)
        self.assertEqual([error["stage"] for error in out["errors"]], ["audit", "audit"])

    def test_fetch_writes_an_audit_record_only_after_results_arrive(self) -> None:
        runner = _FakeRunner()
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        hetzner_driver.fetch(job_id="jobX", config=self.config, dest=self.tmp / "out",
                             state_root=self.state)
        fetched = [r for r in hetzner_audit.read(self.state) if r["event"] == "fetch"]
        self.assertEqual(len(fetched), 1)
        self.assertEqual(fetched[0]["job_id"], "jobX")
        self.assertEqual(fetched[0]["dest"], str(self.tmp / "out"))

    def test_failed_fetch_records_nothing_so_the_interlock_still_bites(self) -> None:
        """A fetch that could not copy `out/` back must not satisfy the interlock."""
        hetzner_driver.COMMAND_RUNNER = _FakeRunner(fail_on="out")
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        with self.assertRaises(hetzner_driver.HetznerDriverError):
            hetzner_driver.fetch(job_id="jobX", config=self.config, dest=self.tmp / "out",
                                 state_root=self.state)
        self.assertEqual([r for r in hetzner_audit.read(self.state) if r["event"] == "fetch"], [])
        with self.assertRaises(hetzner_driver.HetznerDriverError):
            hetzner_driver.down(config=self.config, state_root=self.state, job_id="jobX", confirm=True)

    # -- unnameable job ids + reservations that outlive a failed create -------

    @_BUNDLE_POSIX_SKIP
    def test_up_refuses_a_job_id_hetzner_cannot_use_as_a_server_name(self) -> None:
        """The observed leak. Two dispatches carried underscored job ids; the budget gate
        reserved EUR 0.94 each, then Hetzner refused the create with `invalid input in
        field 'name' ... must be a valid hostname`. Nothing was created, so nothing was ever
        destroyed, so `reconcile` -- reachable only from `down`'s per-server loop -- could
        never run, and EUR 1.88 of the EUR 3/day cap stayed committed forever."""
        runner = _FakeRunner()
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        bundle = self._bundle(job_id="tsgham_iter002_lace_b")
        with self.assertRaises(hetzner_driver.HetznerDriverError) as ctx:
            self._up(job_dir=bundle, config=self.config, state_root=self.state, confirm=True)
        self.assertIn("tsgham_iter002_lace_b", str(ctx.exception))
        self.assertFalse((self.state / "hetzner-reservations.jsonl").exists())  # nothing committed
        self.assertTrue(all("create" not in c["joined"] for c in runner.calls))

    @_BUNDLE_POSIX_SKIP
    def test_preflight_flags_an_unnameable_job_id(self) -> None:
        """preflight is free, so the cheapest place to catch this is before any lifecycle verb."""
        hetzner_driver.COMMAND_RUNNER = _FakeRunner()
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        out = hetzner_driver.preflight(job_dir=self._bundle(job_id="bad_name"), config=self.config,
                                       state_root=self.state)
        self.assertEqual(out["budget_verdict"], "invalid_job_id")
        self.assertFalse(out["available"])
        self.assertFalse(out["provisioned"])

    def test_generated_job_ids_can_name_a_server(self) -> None:
        """The fallback id is used whenever a bundle omits `job_id`, so it must satisfy the
        same rule it is now checked against."""
        hetzner_driver._check_server_name(hetzner_driver._new_job_id())

    def test_server_name_rule_matches_hetzner(self) -> None:
        """What Hetzner validates is the rendered server name, not the job id, so a leading
        hyphen is harmless here -- the managed-by prefix always precedes it."""
        for job_id in ("jobX", "tsgham-iter002-lace-b", "a", "job.1", "-leading"):
            hetzner_driver._check_server_name(job_id)  # accepted
        for job_id in ("has_underscore", "trailing-", "has space", "", "x" * 64):
            with self.assertRaises(hetzner_driver.HetznerDriverError, msg=job_id):
                hetzner_driver._check_server_name(job_id)

    @_BUNDLE_POSIX_SKIP
    def test_a_failed_create_releases_the_reservation(self) -> None:
        """A reservation buys a server that now does not exist: hold it and the daily cap
        erodes with every failure."""
        runner = _FakeRunner(fail_on="server create", servers=[])
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        with self.assertRaises(hetzner_driver.HetznerDriverError):
            self._up(job_dir=self._bundle(), config=self.config, state_root=self.state, confirm=True)
        self.assertEqual(budget_ledger.outstanding(self.state, "hetzner"), 0.0)
        rows = [json.loads(line) for line in
                (self.state / "hetzner-reservations.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual([r["state"] for r in rows], ["reconciled"])

    @_BUNDLE_POSIX_SKIP
    def test_a_failed_create_keeps_the_reservation_when_a_server_may_exist(self) -> None:
        """`hcloud` can fail after the server was created (a timeout on the response, say).
        Releasing then would uncommit budget for a machine that is billing, so the release
        is conditional on the job having no server -- fail-closed toward the cap."""
        runner = _FakeRunner(fail_on="server create")  # canned list: a server carries this job-id
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        with self.assertRaises(hetzner_driver.HetznerDriverError):
            self._up(job_dir=self._bundle(), config=self.config, state_root=self.state, confirm=True)
        self.assertGreater(budget_ledger.outstanding(self.state, "hetzner"), 0.0)

    # -- root SSH access + the cloud-init boot race ---------------------------

    @_BUNDLE_POSIX_SKIP
    def test_up_attaches_only_the_explicit_project_verified_ssh_key(self) -> None:
        """A create with no `--ssh-key` yields a server whose root login the stock Ubuntu
        image rejects (`Permission denied (publickey)`), so every later verb -- push, run,
        fetch -- fails against a server that still bills. The keys are looked up read-only."""
        runner = _FakeRunner(ssh_keys=["research-key", "laptop"])
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        self._up(job_dir=self._bundle(), config=self.config, state_root=self.state, confirm=True)
        create = next(c for c in runner.calls if "create" in c["joined"])
        self.assertIn("--ssh-key research-key", create["joined"])
        self.assertNotIn("--ssh-key laptop", create["joined"])

    @_BUNDLE_POSIX_SKIP
    def test_up_refuses_when_the_project_has_no_ssh_key(self) -> None:
        """Provisioning an unreachable server is pure cost, so `up` aborts before spending."""
        runner = _FakeRunner(ssh_keys=[])
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        with self.assertRaises(hetzner_driver.HetznerDriverError) as ctx:
            self._up(job_dir=self._bundle(), config=self.config, state_root=self.state, confirm=True)
        self.assertIn("absent from the current Hetzner project", str(ctx.exception))
        # Fail-closed: no create, and no budget reserved for a server that was never made.
        self.assertTrue(all("create" not in c["joined"] for c in runner.calls))
        self.assertFalse((self.state / "hetzner-reservations.jsonl").exists())

    @_BUNDLE_POSIX_SKIP
    def test_up_reports_a_failed_key_lookup_as_a_lookup_failure(self) -> None:
        """"The project has no keys" and "the key query failed" need different fixes, so the
        refusal must not blame an empty project for an hcloud error."""
        hetzner_driver.COMMAND_RUNNER = _FakeRunner(fail_on="ssh-key list")
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        with self.assertRaises(hetzner_driver.HetznerDriverError) as ctx:
            self._up(job_dir=self._bundle(), config=self.config, state_root=self.state, confirm=True)
        self.assertIn("could not list", str(ctx.exception))
        self.assertNotIn("no SSH key", str(ctx.exception))

    def test_ssh_key_names_can_be_pinned_by_env(self) -> None:
        """A shared project may hold keys this agent must not use; only the explicit
        allowlist is returned after every name is verified against live project inventory."""
        runner = _FakeRunner(
            ssh_keys=["someone-elses-key", "research-key", "second-key"]
        )
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        with mock.patch.dict(os.environ, {"HCLOUD_SSH_KEYS": "research-key, second-key"}):
            self.assertEqual(hetzner_driver.list_ssh_key_names(), ["research-key", "second-key"])
        self.assertEqual(len(runner.calls), 1)
        self.assertIn("ssh-key list", runner.calls[0]["joined"])

    def test_ssh_key_selection_has_no_attach_all_or_legacy_fallback(self) -> None:
        runner = _FakeRunner(ssh_keys=["project-default-key"])
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        with mock.patch.dict(
            os.environ,
            {"HETZNER_SSH_KEYS": "project-default-key"},
            clear=False,
        ):
            os.environ.pop("HCLOUD_SSH_KEYS", None)
            with self.assertRaisesRegex(
                hetzner_driver.HetznerDriverError,
                "explicit HCLOUD_SSH_KEYS",
            ):
                hetzner_driver.list_ssh_key_names()
        self.assertEqual(runner.calls, [])

    @_BUNDLE_POSIX_SKIP
    def test_push_waits_for_sshd_before_rsync(self) -> None:
        """hcloud reports `running` as soon as the VM boots, well before cloud-init starts
        sshd, so an immediate rsync loses the race and the bundle never lands."""
        runner = _FakeRunner()
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        self._push(job_id="jobX", job_dir=self._bundle(), config=self.config, confirm=True)
        kinds = [c["argv"][0] for c in runner.calls]
        probe = next(i for i, c in enumerate(runner.calls)
                     if c["argv"][0] == "ssh" and c["argv"][-1] == "true")
        self.assertLess(probe, kinds.index("rsync"))  # probed first, then copied

    @_BUNDLE_POSIX_SKIP
    def test_push_refetches_exact_server_and_rechecks_full_digest_before_rsync(self) -> None:
        class RelabelledBeforeUpload(_FakeRunner):
            def __call__(self, argv, *, env, timeout):
                result = super().__call__(argv, env=env, timeout=timeout)
                if "server" in argv and "describe" in argv:
                    server = json.loads(result["stdout"])
                    server["labels"][hetzner_driver.BUNDLE_DIGEST_LABEL_LOW] = "0" * 32
                    result["stdout"] = json.dumps(server)
                return result

        runner = RelabelledBeforeUpload()
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        with self.assertRaisesRegex(
            hetzner_driver.HetznerDriverError,
            "exact approved bundle",
        ):
            self._push(
                job_id="jobX",
                job_dir=self._bundle(),
                config=self.config,
                state_root=self.state,
                confirm=True,
            )
        self.assertTrue(any("server describe 4242" in c["joined"] for c in runner.calls))
        self.assertTrue(all(c["argv"][0] != "rsync" for c in runner.calls))

    @_BUNDLE_POSIX_SKIP
    def test_push_rejects_bundle_outside_operator_approved_root(self) -> None:
        runner = _FakeRunner()
        hetzner_driver.COMMAND_RUNNER = runner
        with tempfile.TemporaryDirectory() as outside:
            bundle = _make_bundle(
                Path(outside),
                {"job_id": "jobX", "core_hours": 1, "parallelism": 1},
            )
            with self.assertRaisesRegex(
                hetzner_driver.HetznerDriverError,
                "outside approved bundle_root",
            ):
                self._push(
                    job_id="jobX",
                    job_dir=bundle,
                    config=self.config,
                    dry_run=True,
                )
        self.assertEqual(runner.calls, [])

    @_BUNDLE_POSIX_SKIP
    def test_push_rejects_symlinked_bundle_content_before_network(self) -> None:
        runner = _FakeRunner()
        hetzner_driver.COMMAND_RUNNER = runner
        bundle = self._bundle()
        authority = self.tmp / "compute.env"
        authority.write_text("HCLOUD_TOKEN=must-not-upload\n", encoding="utf-8")
        (bundle / "payload.txt").symlink_to(authority)

        with self.assertRaisesRegex(
            hetzner_driver.HetznerDriverError,
            "link or special file",
        ):
            self._push(
                job_id="jobX",
                job_dir=bundle,
                config=self.config,
                dry_run=True,
            )

        self.assertEqual(runner.calls, [])

    @_BUNDLE_POSIX_SKIP
    def test_push_rejects_protected_authority_inode_before_network(self) -> None:
        runner = _FakeRunner()
        hetzner_driver.COMMAND_RUNNER = runner
        bundle = self._bundle()
        authority = bundle / "authority.txt"
        authority.write_text("HCLOUD_TOKEN=must-not-upload\n", encoding="utf-8")
        authority.chmod(0o600)
        info = authority.stat()

        with mock.patch.dict(
            os.environ,
            {
                hetzner_driver.PROTECTED_SECRET_IDENTITIES_ENV:
                    f"{int(info.st_dev)}:{int(info.st_ino)}"
            },
        ):
            with self.assertRaisesRegex(
                hetzner_driver.HetznerDriverError,
                "overlaps a protected secret authority",
            ):
                self._push(
                    job_id="jobX",
                    job_dir=bundle,
                    config=self.config,
                    dry_run=True,
                )

        self.assertEqual(runner.calls, [])

    @_BUNDLE_POSIX_SKIP
    def test_push_rejects_manifest_job_mismatch_before_network(self) -> None:
        runner = _FakeRunner()
        hetzner_driver.COMMAND_RUNNER = runner
        with self.assertRaisesRegex(
            hetzner_driver.HetznerDriverError,
            "manifest job_id does not match",
        ):
            self._push(
                job_id="different-job",
                job_dir=self._bundle(),
                config=self.config,
                dry_run=True,
            )
        self.assertEqual(runner.calls, [])

    def test_server_ip_rejects_non_ipv4_destination_text(self) -> None:
        runner = _FakeRunner(ip="-oProxyCommand=cat /private/compute.env")
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN

        with self.assertRaisesRegex(
            hetzner_driver.HetznerDriverError,
            "invalid public IPv4 literal",
        ):
            hetzner_driver._server_ip("jobX", self.config)

        self.assertTrue(all(call["argv"][0] == "hcloud" for call in runner.calls))

    def test_push_does_not_rsync_into_a_server_whose_sshd_never_came_up(self) -> None:
        runner = _FakeRunner(fail_on="root@")
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        with mock.patch.object(hetzner_driver, "SSH_READY_TIMEOUT", 0.05), \
                mock.patch.object(hetzner_driver, "SSH_READY_INTERVAL", 0.01):
            with self.assertRaises(hetzner_driver.HetznerDriverError):
                self._push(job_id="jobX", job_dir=self._bundle(), config=self.config, confirm=True)
        self.assertTrue(all(c["argv"][0] != "rsync" for c in runner.calls))

    def test_wait_for_ssh_gives_up_with_a_diagnosable_error(self) -> None:
        hetzner_driver.COMMAND_RUNNER = _FakeRunner(fail_on="root@")
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        options = hetzner_driver._ssh_options(
            config=self.config, state_root=self.state, job_id="jobX", ip="203.0.113.9"
        )
        with self.assertRaises(hetzner_driver.HetznerDriverError) as ctx:
            hetzner_driver.wait_for_ssh(
                "203.0.113.9", ssh_options=options, timeout=0.05, interval=0.01
            )
        self.assertIn("203.0.113.9", str(ctx.exception))
        self.assertIn("simulated failure", str(ctx.exception))  # carries the last transport error

    def test_ssh_opts_pin_the_exact_per_job_host_key(self) -> None:
        options = hetzner_driver._ssh_options(
            config=self.config, state_root=self.state, job_id="jobX", ip="203.0.113.9"
        )
        self.assertIn("StrictHostKeyChecking=yes", options)
        self.assertNotIn("StrictHostKeyChecking=accept-new", options)
        self.assertNotIn("UserKnownHostsFile=/dev/null", options)
        self.assertTrue(any(o.startswith("UserKnownHostsFile=") for o in options))
        self.assertIn("BatchMode=yes", options)
        self.assertTrue(any(o.startswith("ConnectTimeout=") for o in options))

    @_BUNDLE_POSIX_SKIP
    def test_oneshot_holds_one_immutable_bundle_snapshot_through_up_and_push(self) -> None:
        runner = _FakeRunner()
        hetzner_driver.COMMAND_RUNNER = runner
        original = hetzner_driver._copy_bundle_snapshot
        with mock.patch.object(
            hetzner_driver, "_copy_bundle_snapshot", wraps=original
        ) as snapshot_copy:
            out = self._oneshot(
                job_dir=self._bundle(), config=self.config, state_root=self.state, dry_run=True
            )
        self.assertEqual(snapshot_copy.call_count, 1)
        self.assertEqual(out["bundle_digest"], out["up"]["bundle_digest"])

    @_BUNDLE_POSIX_SKIP
    def test_oneshot_teardown_uses_actual_created_server_identity(self) -> None:
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        seen: dict[str, object] = {}

        def capture_down(**kwargs):
            seen.update(kwargs)
            return {"errors": [], "destroyed": [kwargs.get("server_id")]}

        with (
            mock.patch.object(
                hetzner_driver, "up", return_value={"server_id": "actual-server-4242"}
            ),
            mock.patch.object(hetzner_driver, "push", return_value={}),
            mock.patch.object(hetzner_driver, "run", return_value={}),
            mock.patch.object(hetzner_driver, "wait", return_value={"status": "completed"}),
            mock.patch.object(hetzner_driver, "fetch", return_value={}),
            mock.patch.object(hetzner_driver, "down", side_effect=capture_down),
            mock.patch.object(hetzner_driver, "_install_teardown_signals", return_value={}),
        ):
            out = self._oneshot(
                job_dir=self._bundle(), config=self.config, state_root=self.state, confirm=True
            )
        self.assertEqual(seen.get("server_id"), "actual-server-4242")
        self.assertNotIn("job_id", seen)
        self.assertEqual(out["steps"]["down"]["destroyed"], ["actual-server-4242"])

    def test_down_selectors_are_exclusive(self) -> None:
        invalid = (
            {},
            {"job_id": "jobX", "server_id": "42"},
            {"job_id": "jobX", "all_tagged": True},
            {"server_id": "42", "orphans": True},
            {"all_tagged": True, "orphans": True},
        )
        for selectors in invalid:
            with self.subTest(selectors=selectors):
                with self.assertRaisesRegex(
                    hetzner_driver.HetznerDriverError, "exactly one"
                ):
                    hetzner_driver.down(config=self.config, dry_run=True, **selectors)

    def test_project_wide_confirmation_is_bound_to_exact_target_set(self) -> None:
        servers = [{
            "id": 1,
            "labels": {
                "managed-by": "ai-agents-skills",
                "project-scope": TEST_PROJECT_SCOPE,
                "install-scope": TEST_INSTALL_SCOPE,
                "job-id": "one",
            },
        }]
        runner = _ReaperRunner(servers)
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        old_phrase = self._project_confirmation()
        runner.servers.append({
            "id": 2,
            "labels": {
                "managed-by": "ai-agents-skills",
                "project-scope": TEST_PROJECT_SCOPE,
                "install-scope": TEST_INSTALL_SCOPE,
                "job-id": "two",
            },
        })
        with self.assertRaisesRegex(
            hetzner_driver.HetznerDriverError, "exact inventory-bound confirmation"
        ):
            hetzner_driver.down(
                config=self.config, state_root=self.state, all_tagged=True,
                confirm=True, project_confirmation=old_phrase,
            )
        self.assertEqual(runner.deleted, [])

    def test_project_wide_dry_run_does_not_require_reaper_lease(self) -> None:
        runner = _ReaperRunner([])
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        with mock.patch.object(
            hetzner_driver,
            "REAPER_LEASE_VERIFIER",
            side_effect=AssertionError("dry-run must not verify a live lease"),
        ):
            result = hetzner_driver.down(
                config=self.config,
                state_root=self.state,
                all_tagged=True,
                dry_run=True,
            )

        self.assertTrue(result["dry_run"])
        self.assertIn("required_confirmation", result)

    @_BUNDLE_POSIX_SKIP
    def test_group_writable_bundle_authority_is_rejected_before_network(self) -> None:
        bundle = self._bundle()
        bundle.chmod(0o770)
        hetzner_driver.COMMAND_RUNNER = _FakeRunner()
        with self.assertRaisesRegex(
            hetzner_driver.HetznerDriverError, "group/world writable"
        ):
            self._push(
                job_id="jobX", job_dir=bundle, config=self.config, dry_run=True
            )

    @_BUNDLE_POSIX_SKIP
    def test_oneshot_dry_run_shows_full_sequence_without_calls(self) -> None:
        runner = _FakeRunner()
        hetzner_driver.COMMAND_RUNNER = runner
        out = self._oneshot(job_dir=self._bundle(), config=self.config, state_root=self.state, dry_run=True)
        self.assertTrue(out["dry_run"])
        self.assertEqual(out["sequence"], ["up", "push", "run", "wait", "fetch", "down"])
        self.assertIn("trap", out["teardown"])
        self.assertEqual(runner.calls, [])

    @_BUNDLE_POSIX_SKIP
    def test_oneshot_tears_down_even_when_a_step_fails(self) -> None:
        # Fail the detached run step (ssh ... run.sh); teardown must still DELETE the server.
        runner = _FakeRunner(fail_on="run.sh")
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        with self.assertRaises(hetzner_driver.HetznerDriverError):
            self._oneshot(job_dir=self._bundle(), config=self.config, state_root=self.state,
                                   confirm=True, dest=self.tmp / "out")
        self.assertTrue(any("delete" in c["joined"] for c in runner.calls))  # guaranteed teardown ran
        self.assertTrue(all(DRIVER_TOKEN not in c["joined"] for c in runner.calls))  # token never on argv

    @_BUNDLE_POSIX_SKIP
    def test_oneshot_finally_retries_a_teardown_that_threw_on_signal_path(self) -> None:
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        captured: dict[str, object] = {}

        def capture_teardown(callback):
            captured["teardown"] = callback
            return {}

        def interrupted_run(**_kwargs):
            callback = captured["teardown"]
            assert callable(callback)
            callback("signal-test")

        first_failure = hetzner_driver.HetznerDriverError("first teardown failed")
        with (
            mock.patch.object(hetzner_driver, "_install_teardown_signals", capture_teardown),
            mock.patch.object(
                hetzner_driver, "up", return_value={"ok": True, "server_id": "server-1"}
            ),
            mock.patch.object(hetzner_driver, "push", return_value={"ok": True}),
            mock.patch.object(hetzner_driver, "run", side_effect=interrupted_run),
            mock.patch.object(
                hetzner_driver,
                "fetch",
                return_value={"status": "salvaged"},
            ),
            mock.patch.object(
                hetzner_driver,
                "down",
                side_effect=[first_failure, {"errors": [], "destroyed": ["server-1"]}],
            ) as down,
        ):
            with self.assertRaisesRegex(
                hetzner_driver.HetznerDriverError,
                "first teardown failed",
            ):
                self._oneshot(
                    job_dir=self._bundle(),
                    config=self.config,
                    state_root=self.state,
                    confirm=True,
                )

        self.assertEqual(down.call_count, 2)

    # -- Phase C: cloud-init dead-man's-switch --------------------------------

    def test_render_cloud_init_shutdown_backstop_no_token(self) -> None:
        """The rendered dead-man's-switch has the boot-relative shutdown AND the systemd
        RuntimeMaxSec backstop, no unrendered placeholders, and NO token on the server."""
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        ci = hetzner_driver.render_cloud_init(
            self.config,
            6.0,
            host_identity=hetzner_driver.HostIdentity(
                private_key=TEST_HOST_PRIVATE_KEY,
                public_key=TEST_HOST_PUBLIC_KEY,
            ),
        )  # max_server_hours = 6
        self.assertIn("shutdown -h +360", ci)     # 6h -> 360 min, boot-relative
        self.assertIn("RuntimeMaxSec=21600", ci)  # 6h -> 21600 s backstop
        self.assertNotIn("{{", ci)                 # fully rendered
        self.assertNotIn(DRIVER_TOKEN, ci)
        self.assertNotIn("HCLOUD_TOKEN", ci)       # no token variable planted on the server

    def test_render_cloud_init_delivers_host_key_through_cc_ssh(self) -> None:
        """cloud-init's ssh module runs AFTER write_files with ssh_deletekeys defaulting to
        true, wiping any write_files-planted host key and regenerating a server key that can
        never match the controller's pin; the identity must travel via cc_ssh's own
        `ssh_keys` directive, which survives that deletion, with generation limited to
        ed25519 so the pinned key is the only one sshd can offer."""
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        ci = hetzner_driver.render_cloud_init(
            self.config,
            6.0,
            host_identity=hetzner_driver.HostIdentity(
                private_key=TEST_HOST_PRIVATE_KEY,
                public_key=TEST_HOST_PUBLIC_KEY,
            ),
        )
        self.assertIn("ssh_deletekeys: true", ci)
        self.assertIn("ssh_genkeytypes: [ed25519]", ci)
        self.assertIn("ed25519_private: |", ci)
        for line in TEST_HOST_PRIVATE_KEY.splitlines():
            self.assertIn(f"    {line}\n", ci)     # block scalar keeps every key line
        self.assertIn(f"ed25519_public: {TEST_HOST_PUBLIC_KEY}\n", ci)
        self.assertNotIn("path: /etc/ssh/ssh_host_ed25519_key", ci)  # no write_files delivery

    @_BUNDLE_POSIX_SKIP
    def test_up_dry_run_reports_dead_mans_switch(self) -> None:
        runner = _FakeRunner()
        hetzner_driver.COMMAND_RUNNER = runner
        out = self._up(job_dir=self._bundle(), config=self.config,
                                state_root=self.state, dry_run=True)
        self.assertTrue(out["dead_mans_switch"])
        self.assertEqual(out["cloud_init_shutdown_minutes"], 360)
        self.assertIn("--user-data-from-file", out["command"])
        self.assertEqual(runner.calls, [])  # dry-run makes no call and provisions nothing

    def test_up_rejects_caller_selected_user_data_and_keeps_auto_switch_mandatory(self) -> None:
        runner = _FakeRunner()
        hetzner_driver.COMMAND_RUNNER = runner
        authority = self.tmp / "compute.env"
        authority.write_text("HCLOUD_TOKEN=must-not-upload\n", encoding="utf-8")

        with self.assertRaisesRegex(
            hetzner_driver.HetznerDriverError,
            "custom --user-data is disabled",
        ):
            self._up(
                job_dir=self._bundle(),
                config=self.config,
                state_root=self.state,
                dry_run=True,
                user_data=str(authority),
            )

        self.assertEqual(runner.calls, [])

    # -- Phase C: reconcile-before-create runaway-loop guard ------------------

    def test_up_reconcile_before_create_aborts_over_concurrent_cap(self) -> None:
        """Two live tagged servers already exist and max_concurrent_servers is 2, so one more
        would exceed the cap: `up` aborts BEFORE reserving budget or creating (fail-closed)."""
        runner = _ReaperRunner([
            {"id": 1, "name": "a", "status": "running",
             "labels": {"managed-by": "ai-agents-skills", "install-scope": TEST_INSTALL_SCOPE}},
            {"id": 2, "name": "b", "status": "running",
             "labels": {"managed-by": "ai-agents-skills", "install-scope": TEST_INSTALL_SCOPE}},
        ])
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        with self.assertRaises(hetzner_driver.HetznerDriverError):
            self._up(job_dir=self._bundle(), config=self.config,
                              state_root=self.state, confirm=True)
        self.assertFalse((self.state / "hetzner-reservations.jsonl").exists())  # no reservation
        self.assertTrue(all("create" not in c["joined"] for c in runner.calls))  # no create

    @_BUNDLE_POSIX_SKIP
    def test_runaway_guard_counts_older_and_foreign_install_scopes(self) -> None:
        """A restore/path move must not hide already-billing AAS servers from the cap."""
        other_scope = hetzner_driver.install_scope(mock.Mock(install_id="other-install"))
        runner = _ReaperRunner([
            {"id": 1, "name": "old-scope", "status": "running", "labels": {
                "managed-by": "ai-agents-skills", "install-scope": other_scope}},
            {"id": 2, "name": "legacy", "status": "running", "labels": {
                "managed-by": "ai-agents-skills"}},
            {"id": 3, "name": "unrelated", "status": "running", "labels": {
                "managed-by": "someone-else"}},
        ])
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN

        with self.assertRaises(hetzner_driver.HetznerDriverError):
            self._up(
                job_dir=self._bundle(), config=self.config,
                state_root=self.state, confirm=True,
            )

        selector_call = next(call for call in runner.calls if "server list" in call["joined"])
        self.assertIn("managed-by=ai-agents-skills", selector_call["joined"])
        self.assertNotIn("install-scope=", selector_call["joined"])
        self.assertTrue(all("create" not in call["joined"] for call in runner.calls))

    # -- Phase C: audit log ---------------------------------------------------

    @_BUNDLE_POSIX_SKIP
    def test_up_confirm_writes_provision_audit(self) -> None:
        runner = _FakeRunner()
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        self._up(job_dir=self._bundle(), config=self.config, state_root=self.state, confirm=True)
        records = hetzner_audit.read(self.state)
        prov = [r for r in records if r["event"] == "provision"]
        self.assertTrue(prov)
        self.assertEqual(prov[0]["server_type"], "cpx62")
        self.assertGreater(prov[0]["est_eur"], 0.0)
        self.assertTrue(prov[0]["dead_mans_switch"])
        self.assertNotIn(DRIVER_TOKEN, (self.state / hetzner_audit.AUDIT_FILENAME).read_text(encoding="utf-8"))

    def test_down_confirm_writes_destroy_audit(self) -> None:
        runner = _FakeRunner()
        hetzner_driver.COMMAND_RUNNER = runner
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        hetzner_driver.down(config=self.config, state_root=self.state, job_id="jobX",
                            confirm=True, allow_unfetched=True)
        records = hetzner_audit.read(self.state)
        self.assertTrue(any(r["event"] == "destroy" for r in records))

    def test_audit_redacts_token_even_if_embedded(self) -> None:
        """Belt-and-braces redaction: even a record that embedded the token is redacted before
        the write, so the token never reaches disk."""
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN
        hetzner_audit.append(self.state, {"event": "provision", "leak": f"x {DRIVER_TOKEN} y"})
        raw = (self.state / hetzner_audit.AUDIT_FILENAME).read_text(encoding="utf-8")
        self.assertNotIn(DRIVER_TOKEN, raw)
        self.assertIn("<REDACTED_HCLOUD_TOKEN>", raw)
        self.assertEqual(hetzner_audit.read(self.state)[0]["event"], "provision")


class HetznerReaperTests(unittest.TestCase):
    """Offline, credential-free tests for the detached reaper (plan section 6, Arm 2). Every
    hcloud call is intercepted through the driver's COMMAND_RUNNER, so no server is ever
    provisioned; the reap predicate, the delete set, dry-run, the kill switch, and redacted
    audit are all exercised with a mocked server list."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.tmp.chmod(0o700)
        previous_umask = os.umask(0o077)
        self.addCleanup(os.umask, previous_umask)
        self.config = _config(self.tmp)
        self.state = self.tmp / "state"
        self._prev_runner = hetzner_driver.COMMAND_RUNNER
        self._prev_reaper_verifier = hetzner_driver.REAPER_LEASE_VERIFIER
        hetzner_driver.REAPER_LEASE_VERIFIER = lambda config: {
            "project_identity": TEST_PROJECT_IDENTITY,
            "install_scope": TEST_INSTALL_SCOPE,
        }
        self._prev_token = os.environ.pop("HCLOUD_TOKEN", None)
        os.environ["HCLOUD_TOKEN"] = DRIVER_TOKEN

    def tearDown(self) -> None:
        hetzner_driver.COMMAND_RUNNER = self._prev_runner
        hetzner_driver.REAPER_LEASE_VERIFIER = self._prev_reaper_verifier
        if self._prev_token is not None:
            os.environ["HCLOUD_TOKEN"] = self._prev_token
        else:
            os.environ.pop("HCLOUD_TOKEN", None)
        self._tmp.cleanup()

    def _servers(self, now: float) -> list[dict]:
        base = {"managed-by": "ai-agents-skills", "project-scope": TEST_PROJECT_SCOPE,
                "install-scope": TEST_INSTALL_SCOPE,
                "ttl": "6h"}
        return [
            {"id": 1, "name": "keep", "status": "running", "created": _iso(now - 60),
             "labels": {**base, "job-id": "J-active"}},
            {"id": 2, "name": "off", "status": "off", "created": _iso(now - 60),
             "labels": {**base, "job-id": "J-active"}},
            {"id": 3, "name": "old", "status": "running", "created": _iso(now - 7 * 3600),
             "labels": {**base, "job-id": "J-active"}},
            {"id": 4, "name": "orphan", "status": "running", "created": _iso(now - 60),
             "labels": {**base, "job-id": "J-ghost"}},
        ]

    def _kill_confirmation(self) -> str:
        return hetzner_reaper.kill_switch(
            config=self.config,
            state_root=self.state,
            dry_run=True,
        )["required_confirmation"]

    @_GETEUID_POSIX_SKIP
    def test_user_attestation_publishes_owner_private_lease(self) -> None:
        lease_path = Path(self.config.hetzner_reaper_lease_file)
        with (
            mock.patch.object(
                hetzner_driver,
                "_require_owner_protected_parent_chain",
            ) as protected_chain,
        ):
            payload = hetzner_reaper.write_reaper_lease(
                config=self.config,
                scheduler_kind="systemd",
                scheduler_id=self.config.hetzner_reaper_scheduler_id,
            )

        self.assertEqual(stat.S_IMODE(lease_path.stat().st_mode), 0o600)
        self.assertEqual(
            json.loads(lease_path.read_text(encoding="utf-8")), payload
        )
        protected_chain.assert_called_once_with(
            lease_path.parent, label="reaper lease"
        )

    @_GETEUID_POSIX_SKIP
    def test_scheduler_kind_systemd_user_round_trips(self) -> None:
        args = hetzner_reaper.build_parser().parse_args([
            "attest", "--scheduler-kind", "systemd-user", "--scheduler-id", self.config.hetzner_reaper_scheduler_id,
        ])
        payload = hetzner_reaper.write_reaper_lease(
            config=self.config, scheduler_kind=args.scheduler_kind, scheduler_id=args.scheduler_id,
        )
        evidence = hetzner_driver._verify_durable_reaper_lease(self.config)
        self.assertEqual(payload["scheduler"]["kind"], "systemd-user")
        self.assertEqual(evidence["scheduler"], {"kind": "systemd-user", "id": self.config.hetzner_reaper_scheduler_id})

    @_GETEUID_POSIX_SKIP
    def test_write_reaper_lease_refuses_euid_zero(self) -> None:
        before = list(self.tmp.rglob("*"))
        with mock.patch.object(hetzner_reaper.os, "geteuid", return_value=0), self.assertRaises(hetzner_reaper.HetznerReaperError) as raised:
            hetzner_reaper.write_reaper_lease(
                config=self.config, scheduler_kind="cron", scheduler_id=self.config.hetzner_reaper_scheduler_id,
            )
        self.assertEqual(str(raised.exception), "reaper lease publication runs as the agent user, not root")
        self.assertEqual(list(self.tmp.rglob("*")), before)

    @_GETEUID_POSIX_SKIP
    def test_write_reaper_lease_rejects_a_foreign_scheduler_identity(self) -> None:
        """A second scheduler leg cannot attest. The lease is one file holding one scheduler
        record, so an operator who installs both a cron and a systemd leg gets a leg that fails
        permanently rather than one that alternates."""
        before = list(self.tmp.rglob("*"))
        with self.assertRaises(hetzner_reaper.HetznerReaperError) as raised:
            hetzner_reaper.write_reaper_lease(
                config=self.config, scheduler_kind="cron", scheduler_id="cron:user:other",
            )
        self.assertEqual(str(raised.exception), "reaper scheduler identity does not match configuration")
        self.assertEqual(list(self.tmp.rglob("*")), before)

    @_GETEUID_POSIX_SKIP
    def test_write_reaper_lease_rejects_an_unknown_scheduler_kind(self) -> None:
        before = list(self.tmp.rglob("*"))
        with self.assertRaises(hetzner_reaper.HetznerReaperError) as raised:
            hetzner_reaper.write_reaper_lease(
                config=self.config, scheduler_kind="init.d",
                scheduler_id=self.config.hetzner_reaper_scheduler_id,
            )
        self.assertEqual(str(raised.exception), "reaper scheduler identity does not match configuration")
        self.assertEqual(list(self.tmp.rglob("*")), before)

    def test_lease_verification_requires_a_configured_scheduler_id(self) -> None:
        """An absolute lease path alone is not enough: without a configured scheduler id there is
        nothing to bind the lease to, so live provisioning refuses before it opens the file."""
        self.config.hetzner_reaper_scheduler_id = ""
        with self.assertRaises(hetzner_driver.HetznerDriverError) as raised:
            hetzner_driver._verify_durable_reaper_lease(self.config)
        self.assertEqual(
            str(raised.exception),
            "live provisioning requires absolute reaper_lease_file and reaper_scheduler_id",
        )

    @_STATE_DACL_SKIP
    def test_reaper_deletes_expired_poweredoff_orphans_keeps_active(self) -> None:
        now = 2_000_000.0
        runner = _ReaperRunner(self._servers(now))
        hetzner_driver.COMMAND_RUNNER = runner
        budget_ledger.reserve(self.state, "hetzner", "J-active", 1.0, "eur")  # J-active is live
        out = hetzner_reaper.reap(config=self.config, state_root=self.state, now=now)
        self.assertEqual(sorted(runner.deleted), ["2", "3", "4"])  # off / past-TTL / orphan
        self.assertNotIn("1", runner.deleted)                       # active job kept
        self.assertEqual(out["scanned"], 4)
        reasons = {d["server"]: d["reasons"] for d in out["deleted"]}
        self.assertIn("powered_off", reasons["2"])
        self.assertIn("past_ttl", reasons["3"])
        self.assertIn("orphaned", reasons["4"])

    def test_reaper_refetches_exact_id_and_recomputes_predicate_before_delete(self) -> None:
        now = 2_000_000.0
        initial = self._servers(now)[1]  # initially powered off

        class RestartedServerRunner(_ReaperRunner):
            def __call__(self, argv, *, env, timeout):
                if "describe" in argv:
                    refreshed = {
                        **self.servers[0],
                        "status": "running",
                        "created": _iso(now - 60),
                    }
                    self.calls.append({
                        "argv": list(argv),
                        "joined": " ".join(argv),
                        "env_has_token": bool(env.get("HCLOUD_TOKEN")),
                    })
                    return {
                        "returncode": 0,
                        "stdout": json.dumps(refreshed),
                        "stderr": "",
                    }
                return super().__call__(argv, env=env, timeout=timeout)

        runner = RestartedServerRunner([initial])
        hetzner_driver.COMMAND_RUNNER = runner
        out = hetzner_reaper.reap(
            config=self.config,
            state_root=None,
            now=now,
        )
        self.assertEqual(runner.deleted, [])
        self.assertEqual(out["deleted"], [])
        self.assertTrue(any("server describe 2" in c["joined"] for c in runner.calls))

    def test_reaper_refetch_rejects_server_that_left_project_scope(self) -> None:
        now = 2_000_000.0
        initial = self._servers(now)[1]

        class RelabelledServerRunner(_ReaperRunner):
            def __call__(self, argv, *, env, timeout):
                result = super().__call__(argv, env=env, timeout=timeout)
                if "describe" in argv:
                    refreshed = json.loads(result["stdout"])
                    refreshed["labels"]["project-scope"] = "v1-foreign"
                    result["stdout"] = json.dumps(refreshed)
                return result

        runner = RelabelledServerRunner([initial])
        hetzner_driver.COMMAND_RUNNER = runner
        out = hetzner_reaper.reap(
            config=self.config,
            state_root=None,
            now=now,
        )
        self.assertEqual(runner.deleted, [])
        self.assertTrue(out["errors"])

    def test_reaper_dry_run_deletes_nothing(self) -> None:
        now = 2_000_000.0
        runner = _ReaperRunner(self._servers(now))
        hetzner_driver.COMMAND_RUNNER = runner
        out = hetzner_reaper.reap(config=self.config, state_root=self.state, now=now, dry_run=True)
        self.assertEqual(runner.deleted, [])
        self.assertTrue(all("delete" not in c["joined"] for c in runner.calls))
        self.assertTrue(out["planned"])  # it still reports what WOULD be reaped

    def test_reaper_rejects_malformed_or_non_list_server_inventory(self) -> None:
        for payload in ("not-json", "{}", "null", '[{"id": 1}, "bad-record"]'):
            with self.subTest(payload=payload):
                def runner(argv, *, env, timeout):
                    return {"returncode": 0, "stdout": payload, "stderr": ""}

                hetzner_driver.COMMAND_RUNNER = runner
                with self.assertRaises(RuntimeError):
                    hetzner_reaper.reap(
                        config=self.config,
                        state_root=self.state,
                        now=2_000_000.0,
                    )

    @_STATE_DACL_SKIP
    def test_reaper_stale_heartbeat(self) -> None:
        now = 2_000_000.0
        servers = [{"id": 9, "name": "hb", "status": "running", "created": _iso(now - 60),
                    "labels": {"managed-by": "ai-agents-skills",
                               "project-scope": TEST_PROJECT_SCOPE,
                               "install-scope": TEST_INSTALL_SCOPE, "job-id": "J-active",
                               "ttl": "6h", "heartbeat": str(now - 3600)}}]
        runner = _ReaperRunner(servers)
        hetzner_driver.COMMAND_RUNNER = runner
        budget_ledger.reserve(self.state, "hetzner", "J-active", 1.0, "eur")
        out = hetzner_reaper.reap(config=self.config, state_root=self.state, now=now,
                                  heartbeat_max_seconds=900.0)
        self.assertEqual(runner.deleted, ["9"])
        self.assertIn("stale_heartbeat", out["deleted"][0]["reasons"])

    def test_reaper_orphan_check_off_without_ledger(self) -> None:
        """Without a state root the reaper cannot know the active-jobs set, so it does NOT
        treat every server as orphaned; it still enforces TTL / powered-off."""
        now = 2_000_000.0
        runner = _ReaperRunner(self._servers(now))
        hetzner_driver.COMMAND_RUNNER = runner
        hetzner_reaper.reap(config=self.config, state_root=None, now=now)
        self.assertNotIn("1", runner.deleted)  # not deleted as orphan
        self.assertNotIn("4", runner.deleted)  # orphan check disabled without a ledger
        self.assertEqual(sorted(runner.deleted), ["2", "3"])  # only off + past-TTL

    def test_reaper_orphan_check_off_when_configured_ledger_is_absent(self) -> None:
        now = 2_000_000.0
        runner = _ReaperRunner(self._servers(now))
        hetzner_driver.COMMAND_RUNNER = runner
        self.assertFalse((self.state / "hetzner-reservations.jsonl").exists())

        hetzner_reaper.reap(config=self.config, state_root=self.state, now=now)

        self.assertNotIn("4", runner.deleted)
        self.assertEqual(sorted(runner.deleted), ["2", "3"])

    def test_reaper_orphan_check_off_when_ledger_is_malformed(self) -> None:
        now = 2_000_000.0
        self.state.mkdir(parents=True)
        (self.state / "hetzner-reservations.jsonl").write_text("not-json\n", encoding="utf-8")
        server = self._servers(now)[3]
        runner = _ReaperRunner([server])
        hetzner_driver.COMMAND_RUNNER = runner

        out = hetzner_reaper.reap(config=self.config, state_root=self.state, now=now)

        self.assertEqual(runner.deleted, [])
        self.assertEqual(out["planned"], [])

    def test_reaper_orphan_check_off_when_ledger_row_schema_is_malformed(self) -> None:
        now = 2_000_000.0
        self.state.mkdir(parents=True)
        (self.state / "hetzner-reservations.jsonl").write_text(
            '{"state":"reserved"}\n', encoding="utf-8"
        )
        runner = _ReaperRunner([self._servers(now)[3]])
        hetzner_driver.COMMAND_RUNNER = runner

        out = hetzner_reaper.reap(config=self.config, state_root=self.state, now=now)

        self.assertEqual(runner.deleted, [])
        self.assertEqual(out["planned"], [])

    def test_reaper_rereads_ledger_after_list_and_immediately_before_orphan_delete(self) -> None:
        now = 2_000_000.0
        server = self._servers(now)[3]
        runner = _ReaperRunner([server])
        hetzner_driver.COMMAND_RUNNER = runner
        authority_reads = iter([set(), {"J-ghost"}])

        def authoritative_after_list(*_args):
            self.assertTrue(runner.calls)
            self.assertIn("server list", runner.calls[0]["joined"])
            return next(authority_reads)

        with mock.patch.object(
            budget_ledger,
            "authoritative_reserved_job_ids",
            side_effect=authoritative_after_list,
        ) as read_authority:
            out = hetzner_reaper.reap(config=self.config, state_root=self.state, now=now)

        self.assertEqual(read_authority.call_count, 2)
        self.assertEqual(runner.deleted, [])
        self.assertEqual(out["planned"], [])

    def test_reaper_fails_closed_without_install_scope_config(self) -> None:
        runner = _ReaperRunner(self._servers(2_000_000.0))
        hetzner_driver.COMMAND_RUNNER = runner

        with self.assertRaises(hetzner_driver.HetznerDriverError):
            hetzner_reaper.reap(config=None, state_root=self.state)

        self.assertEqual(runner.calls, [])

    @_STATE_DACL_SKIP
    def test_kill_switch_deletes_all_tagged(self) -> None:
        now = 2_000_000.0
        runner = _ReaperRunner(self._servers(now))
        hetzner_driver.COMMAND_RUNNER = runner
        budget_ledger.reserve(self.state, "hetzner", "J-active", 1.0, "eur")  # active is killed too
        out = hetzner_reaper.kill_switch(
            config=self.config,
            state_root=self.state,
            confirm_project_wide=self._kill_confirmation(),
        )
        self.assertEqual(sorted(runner.deleted), ["1", "2", "3", "4"])
        self.assertEqual(len(out["killed"]), 4)

    def test_kill_cli_labels_its_scope_as_project_wide(self) -> None:
        help_text = hetzner_reaper.build_parser().format_help()
        self.assertIn("Project-wide kill switch", help_text)
        self.assertIn("this Hetzner project", help_text)
        self.assertIn("exact phrase emitted by `kill --dry-run`", help_text)

    def test_kill_switch_refuses_without_project_wide_confirmation(self) -> None:
        runner = _ReaperRunner(self._servers(2_000_000.0))
        hetzner_driver.COMMAND_RUNNER = runner

        with self.assertRaisesRegex(
            hetzner_reaper.HetznerReaperError,
            "project-wide kill requires exact inventory-bound confirmation",
        ):
            hetzner_reaper.kill_switch(
                config=self.config,
                state_root=self.state,
            )

        self.assertTrue(any("server list" in call["joined"] for call in runner.calls))
        self.assertEqual(runner.deleted, [])

    def test_kill_switch_requires_fresh_protected_reaper_evidence(self) -> None:
        runner = _ReaperRunner(self._servers(2_000_000.0))
        hetzner_driver.COMMAND_RUNNER = runner
        phrase = self._kill_confirmation()
        with (
            mock.patch.object(
                hetzner_driver,
                "REAPER_LEASE_VERIFIER",
                side_effect=hetzner_driver.HetznerDriverError("reaper lease is stale"),
            ),
            self.assertRaisesRegex(
                hetzner_driver.HetznerDriverError, "reaper lease is stale"
            ),
        ):
            hetzner_reaper.kill_switch(
                config=self.config,
                state_root=self.state,
                confirm_project_wide=phrase,
            )

        self.assertEqual(runner.deleted, [])

    def test_kill_switch_reaches_other_and_legacy_install_scopes(self) -> None:
        now = 2_000_000.0
        own = self._servers(now)[0]
        other_scope = hetzner_driver.install_scope(mock.Mock(install_id="other-install"))
        other = {
            "id": 8, "name": "other", "status": "off", "created": _iso(now - 60),
            "labels": {"managed-by": "ai-agents-skills", "project-scope": TEST_PROJECT_SCOPE,
                       "install-scope": other_scope,
                       "job-id": "other-job", "ttl": "6h"},
        }
        legacy = {
            "id": 9, "name": "legacy", "status": "off", "created": _iso(now - 60),
            "labels": {"managed-by": "ai-agents-skills", "project-scope": TEST_PROJECT_SCOPE,
                       "job-id": "legacy-job", "ttl": "6h"},
        }
        runner = _ReaperRunner([own, other, legacy])
        hetzner_driver.COMMAND_RUNNER = runner

        out = hetzner_reaper.kill_switch(
            config=self.config,
            state_root=self.state,
            confirm_project_wide=self._kill_confirmation(),
        )

        self.assertEqual(runner.deleted, ["1", "8", "9"])
        self.assertEqual(out["scanned"], 3)
        selector_call = next(call for call in runner.calls if "server list" in call["joined"])
        self.assertIn("managed-by=ai-agents-skills", selector_call["joined"])
        self.assertNotIn("install-scope=", selector_call["joined"])
        self.assertNotIn("test-install", selector_call["joined"])

    @_STATE_DACL_SKIP
    def test_foreign_scope_is_ttl_reaped_but_not_orphaned_or_locally_reconciled(self) -> None:
        now = 2_000_000.0
        other_scope = hetzner_driver.install_scope(mock.Mock(install_id="other-install"))
        foreign_job = "same-job-id"
        servers = [
            {"id": 8, "name": "foreign-active", "status": "running",
             "created": _iso(now - 60), "labels": {
                 "managed-by": "ai-agents-skills", "project-scope": TEST_PROJECT_SCOPE,
                 "install-scope": other_scope,
                 "job-id": foreign_job, "ttl": "6h"}},
            {"id": 9, "name": "foreign-expired", "status": "running",
             "created": _iso(now - 7 * 3600), "labels": {
                 "managed-by": "ai-agents-skills", "project-scope": TEST_PROJECT_SCOPE,
                 "install-scope": other_scope,
                 "job-id": foreign_job, "ttl": "6h"}},
        ]
        runner = _ReaperRunner(servers)
        hetzner_driver.COMMAND_RUNNER = runner
        budget_ledger.reserve(self.state, "hetzner", foreign_job, 1.0, "eur")

        out = hetzner_reaper.reap(config=self.config, state_root=self.state, now=now)

        self.assertEqual(runner.deleted, ["9"])
        self.assertEqual(out["deleted"][0]["reasons"], ["past_ttl"])
        self.assertEqual(budget_ledger.outstanding(self.state, "hetzner"), 1.0)

    @_STATE_DACL_SKIP
    def test_audit_failure_does_not_skip_reconcile_or_later_deletes(self) -> None:
        now = 2_000_000.0
        servers = [self._servers(now)[1], self._servers(now)[2]]
        runner = _ReaperRunner(servers)
        hetzner_driver.COMMAND_RUNNER = runner
        budget_ledger.reserve(self.state, "hetzner", "J-active", 1.0, "eur")
        budget_ledger.reserve(self.state, "hetzner", "J-second", 1.0, "eur")
        servers[1]["labels"]["job-id"] = "J-second"

        with mock.patch.object(hetzner_audit, "append", side_effect=OSError("read-only audit")):
            out = hetzner_reaper.reap(config=self.config, state_root=self.state, now=now)

        self.assertEqual(runner.deleted, ["2", "3"])
        self.assertEqual(budget_ledger.outstanding(self.state, "hetzner"), 0.0)
        self.assertEqual([error["stage"] for error in out["errors"]], ["audit", "audit"])

    def test_delete_failure_does_not_strand_later_billable_servers(self) -> None:
        now = 2_000_000.0
        servers = [self._servers(now)[1], self._servers(now)[2]]
        runner = _ReaperRunner(servers, fail_delete_ids={"2"})
        hetzner_driver.COMMAND_RUNNER = runner

        out = hetzner_reaper.reap(config=self.config, state_root=self.state, now=now)

        self.assertEqual(runner.deleted, ["3"])
        self.assertEqual(out["errors"][0]["server"], "2")
        self.assertEqual(out["errors"][0]["stage"], "delete")

    def test_reaper_writes_redacted_audit(self) -> None:
        now = 2_000_000.0
        runner = _ReaperRunner(self._servers(now))
        hetzner_driver.COMMAND_RUNNER = runner
        hetzner_reaper.reap(config=self.config, state_root=self.state, now=now)
        records = hetzner_audit.read(self.state)
        self.assertTrue(records)
        self.assertTrue(all(r["event"] == "reap" for r in records))
        self.assertNotIn(DRIVER_TOKEN, (self.state / hetzner_audit.AUDIT_FILENAME).read_text(encoding="utf-8"))

    def test_reaper_requires_token(self) -> None:
        os.environ.pop("HCLOUD_TOKEN", None)
        hetzner_driver.COMMAND_RUNNER = _ReaperRunner([])
        with self.assertRaises(hetzner_driver.HetznerDriverError):
            hetzner_reaper.reap(config=self.config, state_root=self.state)

    def test_reaper_main_dry_run_smoke(self) -> None:
        """The detached entrypoint (what systemd/cron invoke) runs a dry-run pass and returns
        0 without deleting anything."""
        import contextlib
        import io

        runner = _ReaperRunner(self._servers(2_000_000.0))
        hetzner_driver.COMMAND_RUNNER = runner
        cfg = self.tmp / "research-compute.toml"  # written by _config in setUp
        with contextlib.redirect_stdout(io.StringIO()):  # main() is a CLI: keep its JSON off the suite
            rc = hetzner_reaper.main(["--config", str(cfg), "reap", "--dry-run"])
        self.assertEqual(rc, 0)
        self.assertEqual(runner.deleted, [])


if __name__ == "__main__":
    unittest.main()
