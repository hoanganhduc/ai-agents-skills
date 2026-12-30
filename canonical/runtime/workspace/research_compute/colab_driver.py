"""Host-owned Colab attempts. No remote output is interpreted as a command."""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import shutil
import stat
import tempfile
import threading
import time
import uuid
import zipfile

from . import colab_backend, colab_policy, colab_remote, colab_service, state
from .colab_backend import ColabError, RETRYABLE
from .portable_bundle import Bundle, verify_fetched_output

TERMINAL = {"completed", "failed", "cancelled", "interrupted"}
PAUSED = {"cleanup_pending", "reconciliation_required"}
REMOTE_CODE = Path(colab_remote.__file__).read_text(encoding="utf-8")


def record_path(root, job):
    return state.job_dir(root, job) / "colab.json"


def status(root, job):
    path = record_path(root, job)
    info = state.read_json(path if path.exists() else state.status_path(root, job))
    if info.get("job_id") != job:
        raise ColabError("job_identity_mismatch")
    return info


def _save(root, record, phase, **fields):
    job = record["job_id"]
    if phase == "uploading" and "failed_operation" in record:
        # A resumed setup must not attribute a later failure to an earlier call.
        record.pop("failed_operation")
        record.pop("reason", None)
    record.update(fields, status=phase, updated_at=time.time())
    if phase == "completed":
        state.write_json(_attempt(root, record) / "results/status.json", record)
    state.write_json(record_path(root, job), record)
    state.append_event(state.job_dir(root, job) / "events.jsonl", {
        "event": phase, "job_id": job, "attempt_id": record["attempt_id"], "time": record["updated_at"],
    })


@contextmanager
def job_lock(path):
    if os.name != "posix":  # No Colab controller on Windows.
        yield
        return
    import fcntl

    path = state.ensure_root(path) / "colab.lock"
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, "r+b") as lock:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
            raise ColabError("unsafe_colab_lock")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ColabError("colab_attempt_busy") from None
        yield


def _attempt(root, record):
    return state.attempt_dir(root, record["job_id"], record["attempt_id"])


def _identity(record):
    # Derive every resource name from a locally generated UUID, never from a job or provider path.
    request = str(uuid.UUID(record["request_id"]))
    leaf = "aas-" + request
    runtime = "runtimes/" + leaf
    return leaf, runtime, runtime + "/sessions/" + leaf


def review(bundle, plan, config):
    """Fingerprint the exact provider, upload, code and limits the user reviews."""
    if not plan["accepted"] or plan.get("backend") != "colab":
        return {}
    cfg = config.colab
    fields = {k: plan[k] for k in ("owner", "tier", "project", "runtime_spec", "timeout_sec")}
    fields.update(bundle_sha256=bundle.sha256, job_id=bundle.job_id, backend="colab",
                  runner_sha256=hashlib.sha256(REMOTE_CODE.encode()).hexdigest(),
                  max_file_bytes=cfg.max_file_bytes, max_result_bytes=cfg.max_result_bytes,
                  notify_zulip=cfg.notify_zulip)
    if "arl_default" in plan:
        fields.update(arl_default=plan["arl_default"], notify_zulip=False)
    encoded = json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()
    return {**fields, "plan_sha256": hashlib.sha256(encoded).hexdigest()}


def submit(root, bundle, plan, config, *, confirm, digest, plan_digest, allow_network, allow_compute_units):
    if not plan["accepted"] or plan.get("backend") != "colab":
        # A shell bundle is not a Modal function or a registered GHA experiment.
        return {"job_id": bundle.job_id, "status": "external_driver_required" if plan["accepted"] else "rejected",
                "plan": plan, "submitted": False}
    automatic = "arl_default" in plan
    if automatic and (confirm or allow_network or allow_compute_units):
        raise ColabError("do not mix standing and manual approval")
    if (not automatic and not confirm) or digest != bundle.sha256:
        raise ColabError("confirm the exact --bundle-sha256 reported by plan")
    reviewed = review(bundle, plan, config)
    if plan_digest != reviewed["plan_sha256"]:
        raise ColabError("confirm the exact --plan-sha256 reported by plan")
    if bundle.isolation or (not automatic and not allow_network):
        raise ColabError("Colab cannot guarantee network isolation; explicit --allow-network required")
    if not automatic and not allow_compute_units:
        raise ColabError("tier does not prove zero cost; explicit --allow-compute-units required")
    if not config.colab.enabled or not colab_service.active(root):
        raise ColabError("colab_controller_not_active")
    job = bundle.job_id
    with (job_lock(root) if automatic else nullcontext()), job_lock(state.job_dir(root, job)):
        if automatic:
            colab_policy.admit(root, bundle, plan)
        if record_path(root, job).exists() or state.status_path(root, job).exists():
            raise ColabError("job_id already exists; use status or resume")
        attempt = state.next_attempt_id(root, job)
        record = {
            **reviewed, "bundle_backend_pin": bundle.backend_pin,
            "attempt_id": attempt, "session_owned": False,
            "approved": {"network": True, "compute_units": True},
            "request_id": str(uuid.uuid4()), "execution_id": str(uuid.uuid4()), "owned": False,
            "created_at": time.time(), "verified": False,
        }
        _, record["runtime_name"], record["session_name"] = _identity(record)
        directory = _attempt(root, record)
        with (directory / "bundle.zip").open("xb") as file:
            os.fchmod(file.fileno(), 0o600)
            file.write(bundle.data)
            file.flush()
            os.fsync(file.fileno())
        state.write_json(directory / "plan.json", plan)
        _save(root, record, "approved")
    return record


def wait(root, job, timeout=None, interval=5):
    started = time.monotonic()
    while True:
        record = status(root, job)
        if record["status"] in TERMINAL | PAUSED:
            return record
        delay = max(0.1, interval)
        if timeout is not None:
            remaining = timeout - (time.monotonic() - started)
            if remaining <= 0:
                return {**record, "wait_timeout": True}
            delay = min(delay, remaining)
        time.sleep(delay)


def cancel(root, job):
    record = status(root, job)
    if record["status"] not in TERMINAL and record.get("outcome") is None:
        state.write_json(_attempt(root, record) / "cancel.json", {"cancel": True})
        return {**record, "cancel_requested": True}
    return record


def resume(root, job):
    with job_lock(state.job_dir(root, job)):
        record = status(root, job)
        if record["status"] in PAUSED:
            if record.get("identity_conflict"):
                # Only an explicit resume can clear a collision, and only by
                # verifying absence. Never adopt or delete a disputed VM.
                api = colab_backend.Colab()
                if not _same_account(api, record):
                    raise ColabError("colab_account_changed")
                _, runtime, _ = _identity(record)
                try:
                    api.call("get_runtime", name=runtime)
                except ColabError as error:
                    if str(error) != "NOT_FOUND":
                        raise
                else:
                    raise ColabError("identity conflict requires manual provider reconciliation")
                cancelled = (_attempt(root, record) / "cancel.json").exists()
                _save(root, record, "cancelled" if cancelled else "interrupted",
                      owned=False, session_owned=False, identity_conflict=False, released_at=time.time(),
                      reason="confirmed_absent_after_identity_conflict",
                      elapsed_seconds=int(time.time() - record["started"]))
                return record
            _save(root, record, record["resume_phase"], reason="")
        elif record["status"] in TERMINAL - {"completed"}:
            raise ColabError("attempt already terminated; review a new submission with a new job_id")
        return record


def _download(api, runtime, path, dest, limit):
    """Stream to an exclusive sibling; only rename a complete regular file."""
    if limit < 0:
        raise ColabError("output_too_large")
    state.ensure_root(dest.parent)
    sha = hashlib.sha256()
    size = 0
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as handle:
        temp = Path(handle.name)
        def consume(chunk):
            nonlocal size
            size += len(chunk)
            if size > limit:
                raise ColabError("output_too_large")
            sha.update(chunk)
            handle.write(chunk)
        try:
            api.files(runtime, path, sink=consume)
            handle.flush()
            os.fsync(handle.fileno())
            os.replace(temp, dest)
        finally:
            temp.unlink(missing_ok=True)
    return {"bytes": size, "sha256": sha.hexdigest()}


def _receipt(api, runtime, leaf, attempt, digest):
    target = attempt / "receipt.json"
    try:
        _download(api, runtime, f"content/{leaf}/done.json", target, 256 * 1024)
    except ColabError as error:
        if str(error) == "NOT_FOUND":
            return None
        raise
    receipt = state.read_json(target)
    fields = {"id", "bundle_sha256", "status", "exit_code", "files", "started", "finished", "error", "resources"}
    if (receipt.get("id") != leaf or receipt.get("bundle_sha256") != digest
            or receipt.keys() - fields or not isinstance(receipt.get("files"), dict)):
        raise ColabError("receipt_identity_mismatch")
    metrics = receipt.get("resources", {})
    if not isinstance(metrics, dict) or (metrics and (
        set(metrics) != {"cpu_seconds", "largest_child_rss_kib", "disk_free_delta_bytes"}
        or any(type(v) not in (int, float) or not -1e20 < v < 1e20 for v in metrics.values())
        or metrics["cpu_seconds"] < 0 or metrics["largest_child_rss_kib"] < 0
    )):
        raise ColabError("invalid_resource_report")
    return receipt


def _await_result(api, runtime, session, leaf, attempt, bundle, record, cfg):
    """A lost reply is not permission to start another execution."""
    options = dict(id=leaf, bundle_sha256=bundle.sha256, outputs=bundle.outputs,
                   cores=bundle.cores, timeout_sec=record["timeout_sec"], max_file_bytes=record["max_file_bytes"])
    if "arl_default" in record:
        options["deadline"] = record["deadline"]
        options["timeout_sec"] = max(0, int(record["deadline"] - time.time()))
        if not options["timeout_sec"]:
            raise ColabError("deadline")
    code = REMOTE_CODE + "\nexecute(" + repr(options) + ")\n"
    replies = queue.Queue()

    def invoke():
        try:
            result = api.call("execute_code", session=session, executionId=record["execution_id"], code=code)
            replies.put("error" if result.get("executionError") else "finished")
        except ColabError as error:
            replies.put(str(error))
        except Exception:
            replies.put("UNAVAILABLE")

    running = False
    retries = 0
    checkpoint = attempt / "checkpoints/unit-0000.json"
    while True:
        _check_active(attempt, record)
        result = _receipt(api, runtime, leaf, attempt, bundle.sha256)
        if result is not None:
            return result
        if record["status"] != "running":
            raise ColabError("receipt_unavailable")
        if not running:
            _check_active(attempt, record)
            # Always the same session, execution UUID and code. The remote
            # directory claim is a second guard after Google has returned a result.
            threading.Thread(target=invoke, daemon=True).start()
            running = True
        try:
            reply = replies.get(timeout=min(10, max(0.1, record["deadline"] - time.time())))
        except queue.Empty:
            if not checkpoint.exists():
                try:
                    _download(api, runtime, f"content/{leaf}/bundle/out/unit-0000.json",
                              checkpoint, min(cfg.max_file_bytes, cfg.max_result_bytes))
                    unit = state.read_json(checkpoint)
                    if (type(unit.get("unit")) is not int or unit["unit"] != 0 or unit.get("status") != "PASS"
                            or unit.get("manifest_sha256") != bundle.manifest_sha256):
                        checkpoint.unlink()
                except (OSError, ValueError, ColabError):
                    checkpoint.unlink(missing_ok=True)
            continue
        if reply in {"UNAVAILABLE", "DEADLINE_EXCEEDED"}:
            # Long jobs normally hit Google's ten-minute response window.
            retries = 0 if reply == "DEADLINE_EXCEEDED" else retries + 1
            if retries > 3:
                raise ColabError("execution_unknown")
            time.sleep(2**retries)
            running = False
        elif reply == "error":
            raise ColabError("kernel_execution_failed")
        elif reply == "finished":
            # A replay can observe an existing claim. Only a receipt proves completion.
            result = _receipt(api, runtime, leaf, attempt, bundle.sha256)
            if result is not None:
                return result
            # A duplicate claim may still be producing its result. Poll only.
            continue
        else:
            raise ColabError(reply)


def _collect(api, runtime, leaf, attempt, bundle, receipt, cfg, record):
    files = receipt["files"]
    allowed = {*bundle.outputs, "stdout.txt", "stderr.txt"}
    if files.keys() - allowed:
        raise ColabError("undeclared_result")
    dest = state.ensure_root(attempt / "results")
    total = 0
    for name in sorted(files):
        _check_active(attempt, record)
        expected = files[name]
        limit = min(cfg.max_file_bytes, cfg.max_result_bytes - total)
        if not isinstance(expected, dict) or type(expected.get("bytes")) is not int or not 0 <= expected["bytes"] <= limit:
            raise ColabError("invalid_file_size")
        remote = ("bundle/" if name.startswith("out/") else "") + name
        actual = _download(api, runtime, f"content/{leaf}/{remote}", dest / name, limit)
        if actual != expected:
            raise ColabError("file_digest_mismatch")
        total += actual["bytes"]
    if (receipt.get("status") != "completed" or type(receipt.get("exit_code")) is not int
            or receipt["exit_code"] != 0
            or files.keys() != allowed):
        raise ColabError("worker_failure_or_missing_output")
    with zipfile.ZipFile(attempt / "bundle.zip") as archive:
        state._write_atomic(dest / "manifest.json", archive.read("manifest.json"))
    return dest


def _release(api, runtime, session, record):
    try:
        info = api.call("get_runtime", name=runtime)
    except ColabError as error:
        if str(error) == "NOT_FOUND":
            return
        raise
    if info.get("name") != runtime or info.get("runtimeSpec") != record["runtime_spec"]:
        raise ColabError("runtime_identity_mismatch")
    if record["session_owned"]:
        try:
            api.call("delete_session", name=session)
        except ColabError:
            # A vanished session must not strand the VM.
            pass
    try:
        api.call("delete_runtime", name=runtime)
    except ColabError as error:
        if str(error) != "NOT_FOUND":
            raise


@contextmanager
def _setup_step(record, operation):
    """Keep the controller's operation name without storing provider responses."""
    try:
        yield
    except Exception:
        record["failed_operation"] = operation
        raise


def _hardware(api, session, spec, bundle):
    result = api.call("execute_code", session=session, executionId=str(uuid.uuid4()),
                      code=REMOTE_CODE + "\nprint(json.dumps(hardware()))\n")
    if result.get("executionError") or result.get("outputTruncated"):
        raise ColabError("hardware_probe_failed")
    hardware = json.loads(result["stdout"])
    if (not isinstance(hardware, dict) or not isinstance(hardware.get("gpu"), str)
            or any(type(hardware.get(k)) is not int or hardware[k] < 0
                   for k in ("cores", "memory_mb", "disk_mb"))):
        raise ColabError("hardware_probe_failed")
    if (hardware["cores"] < bundle.cores or hardware["memory_mb"] < bundle.memory_mb
            or hardware["disk_mb"] < bundle.disk_mb):
        raise ColabError("colab_insufficient_resources")
    if spec["variant"] == "VARIANT_GPU" and not re.search(
            r"\b" + re.escape(spec["accelerator"]) + r"\b", hardware["gpu"], re.I):
        raise ColabError("colab_gpu_mismatch")
    gpu_memory = hardware.get("gpu_memory", [])
    if not isinstance(gpu_memory, list) or not all(
        isinstance(m, dict) and set(m) == {"total_mib", "free_mib"}
        and all(type(v) is int and v >= 0 for v in m.values()) and m["free_mib"] <= m["total_mib"]
        for m in gpu_memory
    ):
        raise ColabError("hardware_probe_failed")
    return {**{k: hardware[k] for k in ("cores", "memory_mb", "disk_mb", "gpu")}, "gpu_memory": gpu_memory}


def _check_active(attempt, record):
    if "arl_default" in record:
        # attempts live at ROOT/jobs/JOB/attempts/ATTEMPT.
        colab_policy.check_live(attempt.parents[3], record["arl_default"])
    if (attempt / "cancel.json").exists():
        raise ColabError("cancelled")
    if time.time() >= record.get("deadline", float("inf")):
        raise ColabError("deadline")


def _same_account(api, record):
    return api.owner == record["owner"] and api.client["project_id"] == record["project"]


def _run(api, root, record, config):
    cfg = config.colab
    attempt = _attempt(root, record)
    leaf, runtime, session = _identity(record)
    phase = record["status"]
    if (runtime, session) != (record["runtime_name"], record["session_name"]):
        raise ColabError("runtime_identity_mismatch")
    if not _same_account(api, record):
        raise ColabError("colab_account_changed")
    if phase == "releasing":
        return
    spec = record["runtime_spec"]
    if phase == "provisioning":
        # A previous create may have reached Google. Never issue another create.
        # Only reconcile the randomly generated name on the same account and spec.
        if record.get("identity_conflict"):
            raise ColabError("runtime_identity_mismatch")
        found = api.call("get_runtime", name=runtime)
        if found.get("name") != runtime or found.get("runtimeSpec") != spec:
            raise ColabError("runtime_identity_mismatch")
        _save(root, record, "uploading", owned=True)
    _check_active(attempt, record)
    if not cfg.enabled or record["approved"] != {"network": True, "compute_units": True}:
        raise ColabError("colab_disabled_or_not_approved")
    if (record["timeout_sec"] > cfg.max_wall_seconds or record["max_file_bytes"] > cfg.max_file_bytes
            or record["max_result_bytes"] > cfg.max_result_bytes
            or spec["variant"] == "VARIANT_GPU" and spec["accelerator"] not in cfg.gpu_families):
        raise ColabError("controller_limits_changed")
    bundle = Bundle(attempt / "bundle.zip", backend=record.get("bundle_backend_pin"))
    saved_plan = state.read_json(attempt / "plan.json")
    reviewed = review(bundle, saved_plan, config)
    if (not reviewed or ("arl_default" in record) != ("arl_default" in saved_plan)
            or any(record.get(k) != v for k, v in reviewed.items())):
        raise ColabError("snapshot_changed")
    if phase == "approved":
        info = api.discover()
        if info["tier"] != record["tier"] or spec not in info["specs"]:
            raise ColabError("colab_eligibility_changed")
        _check_active(attempt, record)
        record["usage_samples"] = {"before": colab_backend.usage_snapshot(api)}
        if "arl_default" in record:
            forecast = colab_backend.forecast(info, spec, bundle, record["timeout_sec"],
                                              record["usage_samples"]["before"])
            colab_policy.admit(root, bundle, {**saved_plan, "forecast": forecast}, current_job=record["job_id"])
            record["dispatch_forecast"] = forecast
        _check_active(attempt, record)
        started = time.time()
        deadline = started + record["timeout_sec"]
        loop_deadline = record.get("arl_default", {}).get("loop_deadline")
        if loop_deadline is not None:
            deadline = min(deadline, loop_deadline)
        _save(root, record, "provisioning", started=started, deadline=deadline)
        if "arl_default" in record:
            api.deadline = deadline
        created = api.call("create_runtime", requestId=record["request_id"], runtimeId=leaf,
                           runtime={"runtimeSpec": spec})
        if created.get("name") != runtime or created.get("runtimeSpec") != spec:
            raise ColabError("runtime_identity_mismatch")
        _save(root, record, "uploading", owned=True)
    if not record["owned"]:
        raise ColabError("unowned_runtime")
    _check_active(attempt, record)
    if record["status"] == "uploading":
        if not record["session_owned"]:
            with _setup_step(record, "create_session"):
                opened = api.call("create_session", parent=runtime, sessionId=leaf)
                if opened.get("name") != session:
                    raise ColabError("session_identity_mismatch")
            _save(root, record, "uploading", session_owned=True)
        _check_active(attempt, record)
        with _setup_step(record, "hardware_probe"):
            hardware = _hardware(api, session, spec, bundle)
            if "arl_default" in record and (hardware["gpu"].strip() or hardware["gpu_memory"]):
                raise ColabError("colab_arl_unexpected_gpu")
        record.setdefault("usage_samples", {})["during"] = colab_backend.usage_snapshot(api)
        if "arl_default" in record:
            colab_policy.check_running(record["usage_samples"]["during"], record["deadline"] - time.time())
        _check_active(attempt, record)
        with _setup_step(record, "upload_bundle"):
            api.files(runtime, f"content/{leaf}.zip", data=bundle.data)
        _save(root, record, "running", hardware=hardware)
    receipt = _await_result(api, runtime, session, leaf, attempt, bundle, record, cfg)
    _save(root, record, "collecting")
    dest = _collect(api, runtime, leaf, attempt, bundle, receipt, cfg, record)
    _check_active(attempt, record)
    _save(root, record, "verifying")
    verification = verify_fetched_output(dest, dest, binary=True)
    verification.pop("result", None)
    state.write_json(dest / "verification.json", verification)
    state.write_json(dest / "execution.json", {**receipt, "hardware": record["hardware"]})
    _save(root, record, "releasing", outcome="completed", verified=True, materialized_to=str(dest),
          resources=receipt.get("resources", {}),
          execution_sha256=hashlib.sha256((dest / "execution.json").read_bytes()).hexdigest())


def _notify(root, record, config):
    phase = record["status"]
    if (not config.colab.notify_zulip or not record["notify_zulip"]
            or record.get("notified_status") == phase):
        return
    # Reserve before transport. On ambiguous delivery, do not send twice.
    _save(root, record, phase, notified_status=phase, notification="sending")
    sent = colab_service.notify(record)
    _save(root, record, phase, notification="sent" if sent else "failed")


def _pause(root, record, config, phase, reason, *, cleanup=False, conflict=False):
    retries = record.get("retries", 0) + 1
    _save(root, record, "cleanup_pending" if cleanup else "reconciliation_required",
          resume_phase=phase, reason=reason, retries=retries, identity_conflict=conflict,
          retry_at=time.time() + min(60, 2 ** min(6, retries)))
    _notify(root, record, config)
    return record


def process(root, job, config):
    """Run or reconcile exactly the locally recorded attempt, holding its controller lock."""
    with job_lock(root), job_lock(state.job_dir(root, job)):
        record = status(root, job)
        phase = record["status"]
        if phase in TERMINAL:
            _notify(root, record, config)
            return record
        cancelled = (_attempt(root, record) / "cancel.json").exists()
        if phase in PAUSED:
            if record.get("identity_conflict") or (time.time() < record["retry_at"]
                                                   and (not cancelled or record.get("missing_reads"))):
                _notify(root, record, config)
                return record
            phase = record["resume_phase"]
            _save(root, record, phase)
        api = None
        try:
            if phase == "approved" and cancelled:
                raise ColabError("cancelled")
            api = colab_backend.Colab()
            if "arl_default" in record and phase not in ("provisioning", "releasing"):
                api.deadline = record.get("deadline")
            _run(api, root, record, config)
        except Exception as error:
            reason = str(error) if isinstance(error, ColabError) else type(error).__name__
            phase = record["status"]
            if phase == "releasing":
                return _pause(root, record, config, phase, reason, cleanup=True)
            if phase == "provisioning" and reason not in ("FAILED_PRECONDITION", "INVALID_ARGUMENT"):
                conflict = reason in ("ALREADY_EXISTS", "runtime_identity_mismatch")
                # A pending create can be invisible briefly. Require consecutive
                # authenticated misses through the creation grace period.
                misses = record.get("missing_reads", 0) + 1 if reason == "NOT_FOUND" else 0
                record["missing_reads"] = misses
                if misses < 3 or time.time() < record["started"] + 600:
                    return _pause(root, record, config, phase, reason, conflict=conflict)
                reason = "cancelled" if cancelled else "NOT_FOUND"
            if record["owned"] and reason in ("ALREADY_EXISTS", "session_identity_mismatch", "runtime_identity_mismatch"):
                return _pause(root, record, config, phase, reason, conflict=True)
            if (record["owned"] and time.time() < record["deadline"] and not cancelled
                    and reason in RETRYABLE | {"execution_unknown", "colab_account_changed", "receipt_unavailable",
                                              "UNAUTHENTICATED", "colab_login_required"}):
                return _pause(root, record, config, phase, reason)
            outcome = {"cancelled": "cancelled", "NOT_FOUND": "interrupted", "deadline": "interrupted"}.get(reason, "failed")
            _save(root, record, "releasing", reason=reason, outcome=outcome)
        if record["owned"]:
            _, runtime, session = _identity(record)
            try:
                if api is None or not _same_account(api, record):
                    raise ColabError("owner_not_authenticated")
                # Expiry must never prevent reconciliation or release.
                api.deadline = None
                _release(api, runtime, session, record)
            except Exception:
                return _pause(root, record, config, "releasing", "release_unconfirmed", cleanup=True)
        if "arl_default" in record:
            record["released_at"] = time.time()
        elapsed = int(time.time() - record.get("started", record["created_at"]))
        if record.get("usage_samples") and api is not None and _same_account(api, record):
            samples = record.pop("usage_samples")
            samples["after"] = colab_backend.usage_snapshot(api)
            record["usage"] = colab_backend.usage_summary(samples)
            rate = record["usage"]["observed_rate_cu_per_hour"]
            record["usage"]["estimated_job_cu"] = round(rate * elapsed / 3600, 9) if rate is not None else None
        _save(root, record, record["outcome"], owned=False, session_owned=False, elapsed_seconds=elapsed)
        try:
            colab_backend.remember_measurement(record)
        except (OSError, ValueError):
            _save(root, record, record["status"], measurement_cache="unavailable")
        _notify(root, record, config)
        return record


def fetch(root, job, dest):
    record = status(root, job)
    if record["status"] != "completed" or not record["verified"]:
        raise ColabError("job has no complete verified results")
    results = _attempt(root, record) / "results"
    receipt = state.read_json(results / "execution.json")
    if hashlib.sha256((results / "execution.json").read_bytes()).hexdigest() != record["execution_sha256"]:
        raise ColabError("result_changed_after_verification")
    target = Path(dest).absolute() / "results" / job if dest else results
    names = [*receipt["files"], "execution.json", "manifest.json", "verification.json", "status.json"]
    for name in names:
        file = results / name
        if file.resolve() != file or not file.is_relative_to(results) or not stat.S_ISREG(file.lstat().st_mode):
            raise ColabError("unsafe_result_path")
        if name in receipt["files"] and colab_remote._describe(file, file.stat().st_size) != receipt["files"][name]:
            raise ColabError("result_changed_after_verification")
    checked = verify_fetched_output(results, results, binary=True)
    checked.pop("result", None)
    if (checked != state.read_json(results / "verification.json")
            or state.read_json(results / "status.json").get("execution_sha256") != record["execution_sha256"]):
        raise ColabError("result_changed_after_verification")
    if target != results and "arl_default" in record:
        colab_policy.export_results(Path(dest).absolute(), record, results, names)
    elif target != results:
        if target.resolve() != target or target.exists():
            raise ColabError("unsafe or existing fetch destination")
        target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as temp:
            stage = Path(temp) / "verified"
            (stage / "out").mkdir(parents=True, mode=0o700)
            for name in names:
                shutil.copyfile(results / name, stage / name)
                (stage / name).chmod(0o600)
            stage.chmod(0o700)
            stage.rename(target)
    return {"job_id": job, "status": "completed", "attempt_id": record["attempt_id"],
            "materialized_to": str(target), "manifest_path": str(target / "manifest.json")}
