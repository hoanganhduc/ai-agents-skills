"""Ubuntu user service: one sequential controller per broker state root."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import time

if __name__ == "__main__":
    # systemd invokes this installed script with python -I, independent of cwd.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from research_compute import state
from research_compute.config import load_config


def unit_name(root: Path) -> str:
    name = hashlib.sha256(os.fsencode(Path(os.path.abspath(root)))).hexdigest()[:16]
    return f"aas-colab-{name}.service"


def _systemctl(*args: str) -> bool:
    try:
        return subprocess.run(["/usr/bin/systemctl", "--user", *args], timeout=20,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def active(root: Path) -> bool:
    return _systemctl("is-active", "--quiet", unit_name(root))


def service(config_path: Path, workspace: Path, root: Path, *, install: bool) -> dict:
    name = unit_name(root)
    unit = Path.home() / ".config/systemd/user" / name
    # Use only controller-owned paths, never a value from a submitted job.
    args = [Path(sys.executable).resolve(), Path(__file__).resolve(), config_path.absolute(),
            workspace.absolute(), Path(os.path.abspath(root))]
    if any(not re.fullmatch(r"/[a-zA-Z0-9._/+ -]+", str(p)) for p in args):
        raise ValueError("unsupported path in Colab service")
    command = ' '.join(f'"{p}"' for p in args[1:])
    content = f"""[Unit]
Description=Research compute Colab controller
After=network-online.target

[Service]
Type=simple
UMask=0077
NoNewPrivileges=yes
ExecStart="{args[0]}" -I -B {command}
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
"""
    if install:
        if sys.platform != "linux" or not load_config(config_path).colab.enabled:
            raise ValueError("enable Colab on a Linux controller before installing its service")
        from research_compute.colab_backend import _credentials
        _credentials()
        if unit.parent.resolve() != unit.parent or unit.is_symlink():
            raise ValueError("unsafe user service path")
        unit.parent.mkdir(parents=True, exist_ok=True)
        if unit.exists():
            if unit.read_text(encoding="utf-8") != content:
                raise ValueError("refusing to overwrite a different controller unit")
        else:
            with unit.open("x", encoding="utf-8") as handle:
                handle.write(content)
        if not (_systemctl("daemon-reload") and _systemctl("enable", "--now", name) and active(root)):
            raise RuntimeError("colab_service_start_failed")
    return {"unit": name, "unit_path": str(unit), "active": active(root), "definition": content}


def notify(record: dict) -> bool:
    runtime = Path(__file__).resolve().parents[2]
    launcher = runtime / "run_skill.sh"
    if not launcher.is_file() or not (runtime / "workspace/skills/remote-bridge/run_remote_bridge.sh").is_file():
        return False
    env = {"HOME": str(Path.home()), "PATH": "/usr/bin:/bin", "AAS_REMOTE_STRICT_NOTIFY_CHANNEL": "zulip"}
    job = record["job_id"]
    hardware = record.get("hardware", {})
    # Hardware text originates on the VM. Send only validated numbers and
    # the configured accelerator name after the hardware check succeeded.
    actual = "hardware unverified"
    if hardware:
        actual = (f"{hardware['cores']} CPU cores, {hardware['memory_mb']} MiB available RAM, "
                  f"GPU {record['runtime_spec']['accelerator']}")
    elapsed = record.get("elapsed_seconds", int(time.time() - record.get("started", time.time())))
    location = f"jobs/{job}/attempts/{record['attempt_id']}"
    if record.get("verified"):
        location += "/results"
    message = (f"Colab {job} / {record['attempt_id']} — {record['status']}. "
               f"{actual}, {elapsed} s. Files verified = {bool(record.get('verified'))}. "
               f"Broker path {location}")
    try:
        proc = subprocess.run([str(launcher), "skills/remote-bridge/run_remote_bridge.sh",
                               "send", "--channel", "zulip", "--job", job, "--text", message],
                              timeout=60, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def watch(config_path: Path, workspace: Path, root: Path) -> None:
    from research_compute import colab_driver

    while True:
        config = load_config(config_path)
        if Path(os.path.abspath(config.state_root(workspace))) != Path(os.path.abspath(root)):
            raise RuntimeError("controller state root changed")
        # Resolve owned and uncertain attempts before admitting another VM.
        queued = []
        blocked = False
        for file in sorted((root / "jobs").glob("*/colab.json")):
            try:
                job = state.validate_job_id(file.parent.name)
                entry = colab_driver.status(root, job)
                if entry["status"] == "approved":
                    queued.append((entry["created_at"], job))
                    continue
                result = colab_driver.process(root, job, config)
                blocked |= result["status"] not in colab_driver.TERMINAL
            except (OSError, ValueError, RuntimeError, KeyError) as err:
                blocked = True
                print(f"Colab controller: {type(err).__name__}", file=sys.stderr, flush=True)
        for _, job in sorted(queued):
            try:
                entry = colab_driver.status(root, job)
                cancelled = state.attempt_dir(root, job, entry["attempt_id"]) / "cancel.json"
                if not blocked or cancelled.exists():
                    result = colab_driver.process(root, job, config)
                    blocked |= result["status"] not in colab_driver.TERMINAL
            except (OSError, ValueError, RuntimeError, KeyError) as err:
                blocked = True
                print(f"Colab controller: {type(err).__name__}", file=sys.stderr, flush=True)
        time.sleep(max(1, config.defaults.wait_poll_seconds))


if __name__ == "__main__":
    watch(*(Path(arg) for arg in sys.argv[1:]))
