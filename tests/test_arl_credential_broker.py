"""Offline tests for the ARL credential broker's provider config projection."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import ModuleType
from unittest import mock

sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parents[1]
RUNNERS_DIR = REPO_ROOT / "canonical" / "runtime" / "runners"
sys.path.insert(0, str(RUNNERS_DIR))

if os.name == "nt":
    raise unittest.SkipTest("the ARL credential broker is POSIX-only (pwd, AF_UNIX)")

import arl_credential_broker as broker  # noqa: E402


def _bare_state(provider_config: dict[str, str]) -> broker.CredentialState:
    """Build a state without __init__: the projection only reads provider_config."""
    state = broker.CredentialState.__new__(broker.CredentialState)
    state.provider_config = provider_config
    return state


class PrepareConfigProjectionTests(unittest.TestCase):
    def test_seed_state_provider_gets_writable_seeded_copy_without_mounts(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "real-grok"
            child_home = root / "child-home"
            source.mkdir()
            child_home.mkdir()
            (source / "auth.json").write_text("{}", encoding="utf-8")
            (source / "config.toml").write_text("", encoding="utf-8")
            (source / "sessions.log").write_text("private", encoding="utf-8")
            state = _bare_state({"GROK_CONFIG_DIR": str(source)})
            projected, mounts = state._prepare_config_projection("grok", child_home)
            target = child_home / ".grok"
            self.assertEqual(projected, {"GROK_CONFIG_DIR": str(target)})
            self.assertEqual(mounts, {})
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o700)
            self.assertEqual(
                sorted(item.name for item in target.iterdir()),
                ["auth.json", "config.toml"],
            )
            for name in ("auth.json", "config.toml"):
                self.assertEqual(
                    stat.S_IMODE((target / name).stat().st_mode), 0o600
                )
            self.assertTrue(os.access(target, os.W_OK))

    def test_symlinked_seed_state_file_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "real-grok"
            child_home = root / "child-home"
            source.mkdir()
            child_home.mkdir()
            secret = root / "outside-secret"
            secret.write_text("{}", encoding="utf-8")
            (source / "auth.json").symlink_to(secret)
            state = _bare_state({"GROK_CONFIG_DIR": str(source)})
            with self.assertRaisesRegex(ValueError, "seed state"):
                state._prepare_config_projection("grok", child_home)

    def test_non_seed_provider_keeps_read_only_mount_contract(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "real-codewhale"
            child_home = root / "child-home"
            source.mkdir()
            child_home.mkdir()
            state = _bare_state({"CODEWHALE_HOME": str(source)})
            projected, mounts = state._prepare_config_projection(
                "codewhale", child_home
            )
            target = child_home / ".codewhale"
            self.assertEqual(projected, {"CODEWHALE_HOME": str(target)})
            self.assertEqual(mounts, {str(target): str(source)})
            self.assertFalse(target.exists())


class StartupSecretSchemaTests(unittest.TestCase):
    def test_nonconforming_compute_file_fails_closed_without_traceback(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            root.chmod(0o700)
            loader = root / "load_secret_env.py"
            shutil.copyfile(RUNNERS_DIR / loader.name, loader)
            loader.chmod(0o644)
            secret_file = root / "compute.env"
            secret_file.write_text("TOTALLY_BOGUS_KEY=x\n", encoding="utf-8")
            secret_file.chmod(0o600)
            captured = io.StringIO()
            with (
                mock.patch.object(broker, "_runtime_root", return_value=root),
                mock.patch.dict(
                    os.environ,
                    {"HOME": str(root), broker.COMPUTE_POINTER: str(secret_file)},
                    clear=True,
                ),
                contextlib.redirect_stderr(captured),
            ):
                rc = broker.main(["--entry", "/bin/true"])
            self.assertEqual(rc, 2)
            self.assertIn("secret env rejected", captured.getvalue())
            self.assertIn("TOTALLY_BOGUS_KEY", captured.getvalue())
            self.assertNotIn("Traceback", captured.getvalue())

    def test_compute_schema_covers_every_advertised_lane(self) -> None:
        self.assertTrue(broker.COMPUTE_PROJECTION_KEYS <= broker.COMPUTE_KEYS)


class OwnerControlledBrokerTests(unittest.TestCase):
    def setUp(self) -> None:
        previous_umask = os.umask(0o077)
        self.addCleanup(os.umask, previous_umask)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.root.chmod(0o700)
        self.env = {"HOME": str(self.root), "PATH": "/usr/bin:/bin"}

    def _module(self) -> Path:
        path = self.root / "dependency.py"
        path.write_text("value = 42\n", encoding="utf-8")
        path.chmod(0o644)
        return path

    def _state(self, *, installed: bool = False) -> tuple[broker.CredentialState, Path]:
        skills = self.root / "workspace" / "skills" if installed else self.root / "skills"
        driver = skills / "kaggle-research-compute" / "kaggle_research_compute.py"
        driver.parent.mkdir(parents=True)
        driver.write_text(
            "import json, os, sys\n"
            "print(json.dumps({'prefix': sys.prefix, 'executable': sys.executable, "
            "'real': os.readlink('/proc/self/exe'), 'path': os.environ['PATH'], "
            "'driver': __file__, 'retained': os.environ.get('AAS_SKILL_VENV')}))\n",
            encoding="utf-8",
        )
        driver.chmod(0o644)
        state = broker.CredentialState.__new__(broker.CredentialState)
        state.runtime_root = self.root
        state.private_root = self.root
        state.capabilities = {"capability": (frozenset({"kaggle"}), self.root)}
        state.lock = threading.Lock()
        state.compute = {}
        state.providers = {}
        return state, driver

    def _run(self, state: broker.CredentialState) -> dict:
        return state.compute_run(
            {"lane": "kaggle", "arguments": [], "cwd": str(self.root)}, "capability"
        )

    def test_colab_proxy_uses_only_bound_host_commands(self) -> None:
        controller, _ = self._state(installed=True)
        project = self.root / "project"
        project.mkdir()
        run_dir = self.root / "run"
        run_dir.mkdir()
        controller.capabilities["capability"] = (frozenset({"colab"}), project)
        controller.colab_runs = {"capability": (run_dir, {"run_id": "expected", "project_root": str(project)})}
        launcher = self.root / "run_skill.sh"
        launcher.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        launcher.chmod(0o700)
        (project / "job.zip").write_bytes(b"fixture")
        (self.root / "outside.zip").write_bytes(b"other")
        (project / "link.zip").symlink_to(self.root / "outside.zip")

        def call(*args):
            return controller.compute_run(
                {"lane": "colab", "arguments": list(args), "cwd": str(project)}, "capability")

        policy = ModuleType("compute_policy")
        policy.colab_authority = mock.Mock(return_value={"run_id": "expected", "project_root": str(project)})
        with mock.patch.dict(sys.modules, {"compute_policy": policy}), \
                mock.patch.object(broker.subprocess, "run", return_value=subprocess.CompletedProcess(
                    [], 0, '{"ok": true, "owner": "private", "usage": {"balance": 0}}', "")) as run, mock.patch.dict(os.environ, {"GOOGLE_SECRET_TEST": "private"}):
            for args in (("colab-login",), ("colab-service", "--install"), ("submit", "--confirm"),
                         ("plan", "--bundle", "../outside.zip"), ("plan", "--bundle", "link.zip"),
                         ("status", "../other"), ("wait", "job", "--config", "config"),
                         ("fetch", "job", "--dest", "/tmp"), ("submit", "--bundle", "job.zip",
                          "--bundle-sha256", "0"*64, "--plan-sha256", "fake")):
                with self.assertRaises(ValueError):
                    call(*args)
            run.assert_not_called()
            self.assertEqual(json.loads(call("plan", "--bundle", "job.zip")["stdout"]), {"ok": True})
            self.assertEqual(call("submit", "--bundle", "job.zip", "--bundle-sha256", "c"*64,
                                  "--plan-sha256", "f"*64)["returncode"], 0)
            self.assertEqual(run.call_args.args[0][-2:], ["--arl-run", str(run_dir)])
            self.assertNotIn("--confirm", run.call_args.args[0])
            self.assertNotIn("GOOGLE_SECRET_TEST", run.call_args.kwargs["env"])
            self.assertEqual(call("fetch", "result")["returncode"], 0)
            self.assertIn(str(project), run.call_args.args[0])
            policy.colab_authority.return_value = {"run_id": "different"}
            with self.assertRaisesRegex(ValueError, "changed"):
                call("status", "result")

    def test_owner_controlled_module_is_loaded(self) -> None:
        module = broker._load_module_file(self._module(), "owner_dependency")
        self.assertEqual(module.value, 42)

    def test_group_writable_module_is_refused(self) -> None:
        path = self._module()
        self.assertEqual(broker._load_module_file(path, "owner_dependency").value, 42)
        path.chmod(0o664)
        with self.assertRaisesRegex(RuntimeError, "^untrusted broker dependency: dependency.py$"):
            broker._load_module_file(path, "owner_dependency")

    @unittest.skipIf(os.getuid() == 0, "root-owned hard links are intentionally allowed")
    def test_hard_linked_module_is_refused(self) -> None:
        path = self._module()
        self.assertEqual(broker._load_module_file(path, "owner_dependency").value, 42)
        os.link(path, self.root / "alias.py")
        with self.assertRaisesRegex(RuntimeError, "^untrusted broker dependency: dependency.py$"):
            broker._load_module_file(path, "owner_dependency")

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux interpreter probe required")
    def test_group_writable_compute_driver_is_refused(self) -> None:
        state, driver = self._state()
        with mock.patch.dict(os.environ, self.env, clear=True):
            result = self._run(state)
        self.assertEqual(result["returncode"], 0, result["stderr"])
        driver.chmod(0o664)
        with self.assertRaisesRegex(ValueError, "^exact compute driver is untrusted$"):
            self._run(state)

    @unittest.skipUnless(sys.platform.startswith("linux") and Path("/usr/bin/python3").is_file(), "Linux system Python required")
    def test_compute_run_executes_the_attested_interpreter_under_the_venv_argv0(self) -> None:
        state, _ = self._state()
        venv = self.root / "venv"
        created = subprocess.run(
            ["/usr/bin/python3", "-I", "-m", "venv", "--without-pip", str(venv)],
            env=self.env, capture_output=True, text=True, encoding="utf-8", timeout=60,
        )
        self.assertEqual(created.returncode, 0, created.stderr)
        fd = os.open("/usr/bin/python3", os.O_RDONLY)
        self.addCleanup(os.close, fd)
        env = dict(self.env, AAS_RUNTIME_PYTHON=f"/proc/self/fd/{fd}",
                   AAS_RUNTIME_PYTHON_PREFIX=str(venv), AAS_SKILL_VENV=str(venv))
        with mock.patch.dict(os.environ, env, clear=True):
            result = self._run(state)
        self.assertEqual(result["returncode"], 0, result["stderr"])
        report = json.loads(result["stdout"])
        self.assertEqual(report["prefix"], str(venv))
        self.assertEqual(report["executable"], str(venv / "bin" / "python"))
        self.assertEqual(report["path"], f"{venv}/bin:/usr/bin:/bin")
        self.assertEqual(report["retained"], str(venv))
        self.assertRegex(report["real"], r"^/usr/bin/python3(\.[0-9]+)?$")
        self.assertNotIn("/proc/self/fd/", report["real"])
        invalid = dict(env, AAS_RUNTIME_PYTHON_PREFIX=str(self.root))
        with mock.patch.dict(os.environ, invalid, clear=True):
            with self.assertRaisesRegex(ValueError, "^skill Python venv is not admissible$"):
                self._run(state)
        invalid = dict(env, AAS_RUNTIME_PYTHON="/bin/sh")
        with mock.patch.dict(os.environ, invalid, clear=True):
            with self.assertRaisesRegex(ValueError, "not the attested system Python"):
                self._run(state)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux interpreter probe required")
    def test_skills_root_prefers_installed_layout(self) -> None:
        for installed in (False, True):
            with self.subTest(installed=installed):
                state, driver = self._state(installed=installed)
                skills = driver.parent.parent
                self.assertEqual(broker._skills_root(self.root), skills)
                fake_modules = {name: ModuleType(name) for name in ("autonomous_research_loop_runtime", "panel_parent")}
                with mock.patch.dict(sys.modules, fake_modules), mock.patch.object(sys, "path", list(sys.path)):
                    initialized = broker.CredentialState(self.root, {}, {}, {}, "token", "socket", self.root)
                self.assertEqual(initialized.skill_dir, skills / "autonomous-research-loop-runtime")
                with mock.patch.dict(os.environ, self.env, clear=True):
                    result = self._run(state)
                self.assertEqual(result["returncode"], 0, result["stderr"])
                self.assertEqual(json.loads(result["stdout"])["driver"], str(driver))

    def test_safe_environment_retains_the_admitted_venv_metadata(self) -> None:
        source = dict(self.env, AAS_RUNTIME_PYTHON_PREFIX="/venv", AAS_SKILL_VENV="/venv", PYTHONPATH="/hostile")
        child = broker._safe_environment(source)
        self.assertEqual(child["AAS_RUNTIME_PYTHON_PREFIX"], "/venv")
        self.assertEqual(child["AAS_SKILL_VENV"], "/venv")
        self.assertNotIn("PYTHONPATH", child)

    @unittest.skipUnless(sys.platform.startswith("linux") and Path("/usr/bin/python3").is_file(), "Linux launcher required")
    def test_entry_launch_from_installed_layout_through_the_launcher(self) -> None:
        runtime = self.root / "runtime"
        runtime.mkdir()
        for name in ("run_skill.sh", "load_secret_env.py", "arl_credential_broker.py"):
            target = runtime / name
            shutil.copyfile(RUNNERS_DIR / name, target)
            target.chmod(0o755 if name.endswith(".sh") else 0o644)
        relative = Path("skills/autonomous-research-loop-runtime")
        shutil.copytree(REPO_ROOT / "canonical" / "runtime" / relative, runtime / "workspace" / relative,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        for path in (runtime / "workspace").rglob("*"):
            path.chmod(0o755 if path.is_dir() or path.suffix == ".sh" else 0o644)
        pointer = self.root / "compute.env"
        pointer.write_text("", encoding="utf-8")
        pointer.chmod(0o600)
        result = subprocess.run(
            [str(runtime / "run_skill.sh"), str(relative / "run_autonomous_research_loop.sh"), "selftest"],
            env=dict(self.env, AAS_COMPUTE_SECRETS_FILE=str(pointer)),
            capture_output=True, text=True, encoding="utf-8", timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["smoke_mode"], "offline")


# Runs in a subprocess with both TOML parsers blocked, standing in for the
# declared Python 3.10 floor on a host that never installed tomli.
_FLOOR_PROBE = """
import builtins, importlib.util, json, sys

blocked = {"tomllib", "tomli"}
real = builtins.__import__


def guard(name, *args, **kwargs):
    if name.split(".")[0] in blocked:
        raise ModuleNotFoundError("No module named %r" % name.split(".")[0])
    return real(name, *args, **kwargs)


builtins.__import__ = guard
sys.dont_write_bytecode = True

result = {}
spec = importlib.util.spec_from_file_location("arl_credential_broker", sys.argv[1])
module = importlib.util.module_from_spec(spec)
try:
    spec.loader.exec_module(module)
except BaseException as exc:
    print(json.dumps({"imported": False, "error": "%s: %s" % (type(exc).__name__, exc)}))
    raise SystemExit(0)
result["imported"] = True
result["verbs"] = sorted(v for v in ("main", "serve", "_load_modal_authority") if hasattr(module, v))
try:
    module._toml_parser()
except BaseException as exc:
    result["parser_error_type"] = type(exc).__name__
    result["parser_error"] = str(exc)
print(json.dumps(result))
"""


class TomlParserResolvesLateTests(unittest.TestCase):
    """The Modal authority is the only TOML the broker reads.

    Importing the parser at module scope made tomli a hard requirement for every
    broker verb on the declared Python 3.10 floor (manifest/dependencies.yaml
    pins ">=3.10"), so a host without it could not start the broker at all --
    not even for provider projections, Hetzner env files or Kaggle JSON, none of
    which are TOML. research_compute/config.py already deferred its own import
    for exactly this reason; the broker did not.
    """

    BROKER = RUNNERS_DIR / "arl_credential_broker.py"

    def _floor(self) -> dict:
        completed = subprocess.run(
            [sys.executable, "-c", _FLOOR_PROBE, str(self.BROKER)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return json.loads(completed.stdout.strip().splitlines()[-1])

    def test_the_broker_imports_without_any_toml_parser(self) -> None:
        result = self._floor()
        self.assertTrue(result["imported"], result.get("error"))
        self.assertIn("main", result["verbs"])
        self.assertIn("_load_modal_authority", result["verbs"])

    def test_the_missing_parser_is_reported_with_the_way_out(self) -> None:
        result = self._floor()
        self.assertEqual("RuntimeError", result.get("parser_error_type"), result)
        message = result["parser_error"]
        self.assertIn("tomli", message)
        self.assertIn("3.10", message)
        self.assertIn("3.11", message)
        self.assertNotIn("Traceback", message)

    def test_a_host_with_a_parser_is_unaffected(self) -> None:
        parser = broker._toml_parser()
        self.assertIn(parser.__name__, {"tomllib", "tomli"})
        self.assertEqual({"a": 1}, parser.loads("a = 1"))

    def test_the_parser_is_not_bound_at_module_scope(self) -> None:
        """A module-level name would make the late resolution decorative."""
        self.assertFalse(hasattr(broker, "tomllib"), "tomllib rebound at import")
        self.assertFalse(hasattr(broker, "tomli"), "tomli rebound at import")

    def test_the_dependency_record_names_every_consumer(self) -> None:
        """The table said tomli was a Docling concern; four other lanes need it."""
        record = json.loads((REPO_ROOT / "manifest" / "system-dependencies.yaml").read_text(
            encoding="utf-8"
        ))["python_packages"]["tomli"]
        for consumer in (
            "docling",
            "modal-research-compute",
            "hetzner-research-compute",
            "kaggle-research-compute",
        ):
            self.assertIn(consumer, record["used_by"], record["used_by"])
        self.assertTrue(
            any("ARL" in entry for entry in record["used_by"]), record["used_by"]
        )
        self.assertNotIn("Docling TOML config parsing", record["requirement"])


if __name__ == "__main__":
    unittest.main()
