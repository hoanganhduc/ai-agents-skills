"""Host-owned, revocable Colab defaults for explicitly pinned ARL runs."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import shutil
import stat
import tempfile
import json
import math
import os
from pathlib import Path
import sys
import time

from . import colab_backend as backend, state
from .colab_backend import ColabError


CPU = {"variant": "VARIANT_CPU", "shape": "SHAPE_STANDARD", "accelerator": "NONE"}


def policy(root):
    value = backend._private_json("arl-default.json")
    if (value.get("schema") != "colab-arl.v1" or value.get("state_root") != str(root)
            or not all(value.get(key) is True for key in ("enabled", "network", "compute_units"))
            or not all(isinstance(value.get(key), str) and value[key] for key in ("owner", "project", "tier"))
            or not all(type(value.get(k)) is int and 0 < value[k] <= cap
                       for k, cap in (("max_job_seconds", 3600), ("max_seconds_24h", 21600)))):
        raise ColabError("colab_arl_policy_disabled_or_invalid")
    return value


def loop_binding(run_dir):
    """Reuse the host's structured pin, intersection and operator-control checks."""
    run = Path(run_dir)
    if not run.is_absolute() or run.resolve() != run or not run.is_dir() or run.stat().st_uid != os.geteuid():
        raise ColabError("colab_arl_invalid_run")
    workspace = Path(__file__).resolve().parents[1]
    skills = workspace / "skills"
    if not skills.is_dir():
        skills = workspace.parent / "skills"  # source checkout
    arl = skills / "autonomous-research-loop-runtime"
    if not (arl / "compute_policy.py").is_file():
        raise ColabError("colab_arl_runtime_required")
    if str(arl) not in sys.path:
        sys.path.insert(0, str(arl))
    try:
        from compute_policy import colab_authority
        return colab_authority(run)
    except (ImportError, OSError, ValueError, TypeError, KeyError, RuntimeError) as error:
        raise ColabError("colab_arl_run_not_authorized") from error


@contextmanager
def project_directory(project, directory):
    """Hold directory descriptors throughout reads and exports, including parents."""
    project, directory = Path(project), Path(directory)
    if not directory.is_relative_to(project) or ".." in directory.parts:
        raise ColabError("colab_arl_outside_project")
    flags = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for part in directory.parts[1:]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def project_bundle(run_dir, path):
    from .portable_bundle import Bundle, MAX_BUNDLE_BYTES

    authority = loop_binding(run_dir)
    if path.suffix != ".zip" or not path.is_absolute():
        raise ColabError("colab_arl_project_zip_required")
    with project_directory(authority["project_root"], path.parent) as directory:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as src:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid()
                    or info.st_size > 2 * MAX_BUNDLE_BYTES):
                raise ColabError("colab_arl_invalid_zip")
            data = src.read(info.st_size + 1)
            if len(data) != info.st_size or os.fstat(fd).st_mtime_ns != info.st_mtime_ns:
                raise ColabError("colab_arl_zip_changed")
    with tempfile.TemporaryDirectory() as temp:
        private = Path(temp) / "bundle.zip"
        private.write_bytes(data)
        bundle = Bundle(private, backend="colab")
    return bundle, authority


def summary(record):
    """Only job-level evidence belongs in a provider's working directory."""
    return {k: record[k] for k in (
        "ok", "job_id", "status", "attempt_id", "bundle_sha256", "plan_sha256", "runtime_spec",
        "timeout_sec", "max_file_bytes", "max_result_bytes", "notify_zulip", "upload_files", "output_files",
        "enable_internet", "bytes", "verified", "elapsed_seconds", "execution_sha256", "cancel_requested",
        "wait_timeout", "materialized_to", "manifest_path", "reason",
    ) if k in record}


def export_results(dest, record, results, names):
    job = record["job_id"]
    project = record["arl_default"]["project_root"]
    with project_directory(project, dest) as folder:
        try:
            os.mkdir("results", 0o700, dir_fd=folder)
        except FileExistsError:
            pass
        fd = os.open("results", os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW, dir_fd=folder)
        try:
            os.mkdir(job, 0o700, dir_fd=fd)
            child = os.open(job, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
        finally:
            os.close(fd)
    try:
        os.mkdir("out", 0o700, dir_fd=child)
        output = os.open("out", os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW, dir_fd=child)
        try:
            for name in names:
                file = Path(name)
                if file.parent not in (Path("."), Path("out")) or file.name in ("", ".", ".."):
                    raise ColabError("unsafe_result_path")
                parent = output if file.parent == Path("out") else child
                fd = os.open(file.name, os.O_WRONLY | os.O_EXCL | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=parent)
                with os.fdopen(fd, "wb") as stream:
                    if name == "status.json":
                        stream.write(json.dumps(summary(record)).encode())
                    else:
                        with (results / name).open("rb") as source:
                            shutil.copyfileobj(source, stream)
        finally:
            os.close(output)
    finally:
        os.close(child)


def binding(root, run_dir, bundle):
    p = policy(root)
    permitted = bundle.job["policy"]
    if (bundle.isolation or bundle.manifest.get("gpu", False)
            or permitted.get("allow_remote") is not True or permitted.get("data_locality") != "public"):
        raise ColabError("colab_arl_public_remote_cpu_only")
    if not bundle.wall_seconds or bundle.wall_seconds > p["max_job_seconds"]:
        raise ColabError("colab_arl_explicit_wall_limit_required")
    return {"run_dir": str(run_dir), **loop_binding(run_dir),
            "host_policy_sha256": hashlib.sha256(json.dumps(p, sort_keys=True).encode()).hexdigest()}


def check_live(root, authority):
    current = loop_binding(authority["run_dir"])
    p = policy(root)
    if authority != {"run_dir": authority["run_dir"], **current,
                     "host_policy_sha256": hashlib.sha256(json.dumps(p, sort_keys=True).encode()).hexdigest()}:
        raise ColabError("colab_arl_policy_changed")
    return p


def check_window(root, seconds, limit, *, current_job=None):
    """Under the controller lock only one automatic reservation can be pending.

    Each approved record reserves the entire wall limit. At terminal state use
    actual time from provisioning through release, including failures.
    """
    now = time.time()
    used = 0
    for path in (root / "jobs").glob("*/colab.json"):
        if path.parent.name == current_job:
            continue
        record = state.read_json(path)
        if record.get("job_id") != path.parent.name:
            raise ColabError("colab_arl_invalid_history")
        if record.get("status") not in {"completed", "failed", "cancelled", "interrupted"}:
            if "arl_default" in record or record.get("status") != "approved":
                raise ColabError("colab_arl_controller_busy")
            continue
        if "arl_default" not in record or "started" not in record:
            continue
        start, end = record["started"], record.get("released_at")
        if (not all(type(v) in (float, int) and math.isfinite(v) for v in (start, end))
                or not 0 <= start <= end <= now):
            raise ColabError("colab_arl_invalid_history")
        used += math.ceil(max(0, end - max(start, now - 86400)))
    if used + seconds > limit:
        raise ColabError("colab_arl_rolling_time_exhausted")
    return limit - used


def check_cost(forecast, seconds):
    account = forecast.get("account", {})
    rate = forecast.get("last_observed_cu_per_hour")
    if (account.get("available") is not True or account.get("active_assignments") != 0
            or type(rate) not in (int, float) or not math.isfinite(rate) or rate <= 0
            or forecast.get("sufficient_at_wall_limit") is not True
            or forecast.get("wall_limit_sec") != seconds):
        raise ColabError("colab_arl_cost_unknown_busy_or_insufficient")
    if forecast.get("fits_last_hardware") is False or forecast.get("within_wall_limit") is not True:
        raise ColabError("colab_arl_estimate_exceeds_capacity")


def admit(root, bundle, plan, *, current_job=None):
    authority = plan["arl_default"]
    p = check_live(root, authority)
    if (plan.get("runtime_spec") != CPU or plan.get("backend") != "colab" or plan.get("accepted") is not True
            or any(plan.get(key) != p[key] for key in ("owner", "project", "tier"))
            or plan.get("timeout_sec") != bundle.wall_seconds
            or binding(root, authority["run_dir"], bundle) != authority):
        raise ColabError("colab_arl_account_or_spec_changed")
    seconds = plan["timeout_sec"]
    if authority["loop_deadline"] is not None and time.time() + seconds > authority["loop_deadline"]:
        raise ColabError("colab_arl_insufficient_loop_time")
    check_cost(plan["forecast"], seconds)
    return check_window(root, seconds, p["max_seconds_24h"], current_job=current_job)


def check_running(usage, remaining):
    if (usage.get("available") is not True or usage.get("active_assignments") != 1
            or usage["cu_per_hour"] <= 0 or usage["balance_cu"] < usage["cu_per_hour"] * remaining / 3600):
        raise ColabError("colab_arl_runtime_cost_unconfirmed")
