"""Self-contained code sent to a dedicated Colab kernel, with no host credentials."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import stat
import subprocess
import time
import zipfile


def _limit(name, default):
    try:
        return int((Path("/sys/fs/cgroup") / name).read_text(encoding="ascii").strip())
    except (ValueError, OSError):
        return default


def hardware():
    cpu = len(os.sched_getaffinity(0))
    try:
        quota, period = Path("/sys/fs/cgroup/cpu.max").read_text(encoding="ascii").split()
        if quota != "max":
            cpu = min(cpu, max(1, int(quota) // int(period)))
    except (OSError, ValueError):
        quota = _limit("cpu/cpu.cfs_quota_us", -1)
        if quota > 0:
            cpu = min(cpu, max(1, quota // _limit("cpu/cpu.cfs_period_us", 100000)))
    memory = {line.split(":")[0]: int(line.split()[1]) * 1024
              for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines()
              if line.startswith(("MemTotal:", "MemAvailable:"))}
    available = min(memory["MemAvailable"], _limit("memory.max", 2**62) - _limit("memory.current", 0),
                    _limit("memory/memory.limit_in_bytes", 2**62) - _limit("memory/memory.usage_in_bytes", 0))
    names, devices = [], []
    if shutil.which("nvidia-smi"):
        result = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total,memory.free",
                                 "--format=csv,noheader,nounits"], capture_output=True, timeout=15, encoding="utf-8")
        if result.returncode == 0:
            for line in result.stdout.splitlines():
                name, total, free = (value.strip() for value in line.rsplit(",", 2))
                names.append(name)
                if total.isdecimal() and free.isdecimal():
                    devices.append({"total_mib": int(total), "free_mib": int(free)})
    return {"cores": cpu, "memory_mb": available // 1024**2, "gpu": ", ".join(names)[:128],
            "gpu_memory": devices, "disk_mb": shutil.disk_usage("/content").free // 1024**2}


def _publish(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value), encoding="utf-8")
    tmp.replace(path)


def _describe(path, limit):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
        raise ValueError("invalid result file")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024**2):
            digest.update(chunk)
    return {"bytes": info.st_size, "sha256": digest.hexdigest()}


def execute(options, root=Path("/content")):
    """An atomic claim survives result delivery loss, including retries of execute_code."""
    folder = root / options["id"]
    try:
        folder.mkdir(mode=0o700)
    except FileExistsError:
        # Never run the payload a second time, even in a new kernel.
        return
    receipt = {"id": options["id"], "bundle_sha256": options["bundle_sha256"],
               "status": "failed", "files": {}, "started": time.time()}
    try:
        archive = folder.with_suffix(".zip")
        if hashlib.sha256(archive.read_bytes()).hexdigest() != options["bundle_sha256"]:
            raise ValueError("bundle digest mismatch")
        # Only the host's canonical ZIP can reach extraction.
        work = folder / "bundle"
        with zipfile.ZipFile(archive) as z:
            z.extractall(work)
        out = work / "out"
        out.mkdir(mode=0o700)
        env = {k: os.environ[k] for k in ("PATH", "LD_LIBRARY_PATH", "LANG", "CUDA_VISIBLE_DEVICES")
               if k in os.environ}
        env.update(CHUNK_IDX="0", NUM_CHUNKS="1", CORES=str(options["cores"]), OUT=str(out),
                   HOME=str(work), PYTHONUNBUFFERED="1")
        import resource
        initial = resource.getrusage(resource.RUSAGE_CHILDREN)
        space = shutil.disk_usage(work).free
        with (folder / "stdout.txt").open("wb") as stdout, (folder / "stderr.txt").open("wb") as stderr:
            timeout = options["timeout_sec"]
            if "deadline" in options:
                timeout = min(timeout, options["deadline"] - time.time())
                if timeout <= 0:
                    raise ValueError("job deadline passed")
            proc = subprocess.Popen(["/bin/bash", "run.sh"], cwd=work, env=env, stdin=subprocess.DEVNULL,
                                    stdout=stdout, stderr=stderr, start_new_session=True)
            try:
                receipt["exit_code"] = proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
                receipt["exit_code"] = -1
                receipt["error"] = "timeout"
        used = resource.getrusage(resource.RUSAGE_CHILDREN)
        receipt["resources"] = {
            "cpu_seconds": round(used.ru_utime + used.ru_stime - initial.ru_utime - initial.ru_stime, 6),
            "largest_child_rss_kib": used.ru_maxrss,
            "disk_free_delta_bytes": shutil.disk_usage(work).free - space,
        }
        if out.resolve() != out:
            raise ValueError("redirected output directory")
        for name in ("stdout.txt", "stderr.txt", *options["outputs"]):
            file = (work if name.startswith("out/") else folder) / name
            if file.exists() and file.resolve() == file:
                receipt["files"][name] = _describe(file, options["max_file_bytes"])
        if receipt["exit_code"] == 0 and set(options["outputs"]) <= receipt["files"].keys():
            receipt["status"] = "completed"
    except Exception as exc:
        receipt["error"] = type(exc).__name__
    finally:
        receipt["finished"] = time.time()
        _publish(folder / "done.json", receipt)
