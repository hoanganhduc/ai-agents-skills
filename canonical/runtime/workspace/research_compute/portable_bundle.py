"""Portable research bundles. No credentials, provider imports or live operations."""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
from typing import Any
import zipfile

MAX_BUNDLE_FILES = 256
MAX_COLAB_BUNDLE_FILES = 2048
MAX_BUNDLE_BYTES = 16 * 1024 * 1024
DENIED_UPLOAD_NAMES = frozenset({".env", "kaggle.json"})
DENIED_UPLOAD_SUFFIXES = frozenset({".key", ".pem", ".p12", ".pfx"})


class BundleError(RuntimeError):
    def __init__(self, message: str, *, evidence: dict[str, Any] | None = None):
        super().__init__(message)
        self.evidence = evidence or {}


def _read_manifest(job_dir: str | Path) -> dict[str, Any]:
    path = Path(job_dir).expanduser() / "manifest.json"
    if not path.is_file():
        raise BundleError(f"job bundle manifest not found: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def _total_units(manifest: dict[str, Any]) -> int:
    """Total resumable work units the job splits into. A checkpoint file per completed unit is
    fetched back, so the loop finishes when every unit has a checkpoint. Defaults to 1."""
    return max(1, int(manifest.get("total_units") or manifest.get("chunks") or 1))


def _upload_relpaths(manifest: dict[str, Any], *, max_files: int) -> list[PurePosixPath]:
    raw = manifest.get("upload_files")
    if not isinstance(raw, list) or not raw:
        raise BundleError("manifest.upload_files must be a non-empty explicit allowlist")
    paths: list[PurePosixPath] = []
    seen: set[str] = set()
    for value in raw:
        if not isinstance(value, str) or not value:
            raise BundleError("manifest.upload_files entries must be non-empty strings")
        rel = PurePosixPath(value)
        lower_name = rel.name.lower()
        if (
            rel.is_absolute()
            or len(rel.parts) == 0
            or any(part in {"", ".", ".."} for part in rel.parts)
            or "\\" in value
            or ":" in value
            or rel.parts[0] == "out"
            or "__pycache__" in rel.parts
            or lower_name in DENIED_UPLOAD_NAMES
            or PurePosixPath(lower_name).suffix in DENIED_UPLOAD_SUFFIXES
            or any(marker in lower_name for marker in ("secret", "token", "credential"))
        ):
            raise BundleError(f"unsafe upload_files entry: {value!r}")
        normalized = rel.as_posix()
        if normalized in seen:
            raise BundleError(f"duplicate upload_files entry: {value!r}")
        seen.add(normalized)
        paths.append(rel)
    required = {"manifest.json", "run.sh"}
    if not required.issubset(seen):
        raise BundleError("manifest.upload_files must include manifest.json and run.sh")
    if len(paths) > max_files:
        raise BundleError("job bundle exceeds the upload file-count limit")
    return paths


def _read_upload_file(job_dir: Path, rel: PurePosixPath) -> bytes:
    cursor = job_dir
    for part in rel.parts[:-1]:
        cursor /= part
        try:
            directory_info = cursor.lstat()
        except OSError as exc:
            raise BundleError(f"upload directory is unavailable: {cursor.name}") from exc
        directory_attributes = int(getattr(directory_info, "st_file_attributes", 0))
        directory_reparse = int(getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
        if (
            not stat.S_ISDIR(directory_info.st_mode)
            or stat.S_ISLNK(directory_info.st_mode)
            or bool(directory_attributes & directory_reparse)
        ):
            raise BundleError(f"upload path contains a reparse directory: {part}")
    path = job_dir.joinpath(*rel.parts)
    try:
        before = path.lstat()
    except OSError as exc:
        raise BundleError(f"upload file is unavailable: {rel.as_posix()}") from exc
    attributes = int(getattr(before, "st_file_attributes", 0))
    reparse = int(getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
    if stat.S_ISLNK(before.st_mode) or bool(attributes & reparse):
        raise BundleError(f"upload file is a reparse point: {rel.as_posix()}")
    if not stat.S_ISREG(before.st_mode):
        raise BundleError(f"upload entry is not a regular file: {rel.as_posix()}")
    if int(getattr(before, "st_nlink", 1)) != 1:
        raise BundleError(f"upload file has multiple hard links: {rel.as_posix()}")
    if before.st_size > MAX_BUNDLE_BYTES:
        raise BundleError("job bundle exceeds the upload byte limit")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_CLOEXEC", 0)
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(path, flags)
    try:
        after = os.fstat(descriptor)
        after_attributes = int(getattr(after, "st_file_attributes", 0))
        if (
            not stat.S_ISREG(after.st_mode)
            or bool(after_attributes & reparse)
            or int(getattr(after, "st_nlink", 1)) != 1
            or (int(before.st_dev), int(before.st_ino))
            != (int(after.st_dev), int(after.st_ino))
            or int(before.st_size) != int(after.st_size)
        ):
            raise BundleError(f"upload file changed during snapshot: {rel.as_posix()}")
        chunks: list[bytes] = []
        remaining = int(after.st_size)
        while remaining:
            chunk = os.read(descriptor, min(remaining, 1024 * 1024))
            if not chunk:
                raise BundleError(f"upload file ended early: {rel.as_posix()}")
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)
    finally:
        os.close(descriptor)


def _zip_job_bytes(job_dir: Path, *, max_files: int = MAX_BUNDLE_FILES) -> bytes:
    buf = io.BytesIO()
    job_dir = Path(os.path.abspath(Path(job_dir).expanduser()))
    root_info = job_dir.lstat()
    root_attributes = int(getattr(root_info, "st_file_attributes", 0))
    reparse = int(getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
    if (
        not stat.S_ISDIR(root_info.st_mode)
        or stat.S_ISLNK(root_info.st_mode)
        or bool(root_attributes & reparse)
    ):
        raise BundleError("job bundle root must be a regular directory, not a reparse point")
    raw = _read_upload_file(job_dir, PurePosixPath("manifest.json"))
    manifest = json.loads(raw)
    if not isinstance(manifest, dict):
        raise BundleError("bundle manifest must be an object")
    total_bytes = 0
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel in _upload_relpaths(manifest, max_files=max_files):
            payload = raw if rel.as_posix() == "manifest.json" else _read_upload_file(job_dir, rel)
            total_bytes += len(payload)
            if total_bytes > MAX_BUNDLE_BYTES:
                raise BundleError("job bundle exceeds the upload byte limit")
            info = zipfile.ZipInfo(rel.as_posix(), date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            zf.writestr(info, payload)
    return buf.getvalue()


def output_allowlist(manifest: dict[str, Any], *, binary: bool = False) -> set[str]:
    required = {f"out/unit-{index:04d}.json" for index in range(_total_units(manifest))} | {"out/result.json"}
    extra = manifest.get("output_files", [])
    if not isinstance(extra, list) or len(extra) > 256 or len(set(map(str, extra))) != len(extra):
        raise BundleError("output_files must be a bounded unique exact allowlist")
    suffix = r"[A-Za-z0-9]{1,16}" if binary else r"(?:json|log|txt)"
    for name in extra:
        if not isinstance(name, str) or not re.fullmatch(r"out/[A-Za-z0-9][A-Za-z0-9_.-]{0,119}\." + suffix, name):
            raise BundleError("unsafe output_files path")
    return required | set(extra)


def verify_fetched_output(job_dir: str | Path, dest: str | Path, *, binary: bool = False) -> dict[str, Any]:
    job = Path(job_dir).expanduser().resolve()
    output = Path(dest).expanduser().resolve() / "out"
    if not output.is_dir():
        raise BundleError("fetched output is missing the required out/ directory")
    manifest = _read_manifest(job)
    total = _total_units(manifest)
    manifest_digest = hashlib.sha256(_read_upload_file(job, PurePosixPath("manifest.json"))).hexdigest()
    expected_names = {name.removeprefix("out/") for name in output_allowlist(manifest, binary=binary)}
    actual_names = {path.name for path in output.iterdir() if path.is_file()}
    if actual_names != expected_names:
        raise BundleError(
            "fetched output does not contain the exact checkpoint/result set"
        )
    rows: list[dict[str, Any]] = []
    for index in range(total):
        path = output / f"unit-{index:04d}.json"
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError) as exc:
            raise BundleError(f"checkpoint {path.name} is not valid JSON") from exc
        if (
            not isinstance(row, dict)
            or row.get("status") != "PASS"
            or (binary and type(row.get("unit")) is not int) or row.get("unit") != index
            or row.get("manifest_sha256") != manifest_digest
        ):
            raise BundleError(f"checkpoint {path.name} failed host verification")
        rows.append(row)
    try:
        result = json.loads((output / "result.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise BundleError("result.json is not valid JSON") from exc
    if (
        not isinstance(result, dict)
        or result.get("status") != "PASS"
        or result.get("verified") is not True
        or (binary and type(result.get("units")) is not int) or result.get("units") != total
        or result.get("manifest_sha256") != manifest_digest
    ):
        raise BundleError("result.json failed host verification")
    verify = manifest.get("verify")
    if isinstance(verify, dict) and "expected_prime_count" in verify:
        expected = int(verify["expected_prime_count"])
        if result.get("prime_count") != expected or any(
            row.get("prime_count") != expected for row in rows
        ):
            raise BundleError("prime-count result does not match manifest.verify")
    return {
        "verified": True,
        "semantic_status": "not_checked",
        "verification_scope": "manifest-bound checkpoint structure and explicit expected values only",
        "manifest_sha256": manifest_digest,
        "units": total,
        "result": result,
    }


def _safe_zip(data: bytes, *, max_files: int) -> dict[str, bytes]:
    """Read an untrusted ZIP in memory, never extract its raw names on the host."""
    members = {}
    total = 0
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if len(archive.infolist()) > max_files * 2:
            raise BundleError("too many ZIP entries")
        for info in archive.infolist():
            name = info.filename
            rel = PurePosixPath(name)
            kind = stat.S_IFMT(info.external_attr >> 16)
            if (not rel.parts or rel.is_absolute() or ".." in rel.parts or "\\" in name or ":" in name
                    or info.orig_filename != name or rel.as_posix() != name.rstrip("/")
                    or info.flag_bits & 1 or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                    or kind not in (0, stat.S_IFDIR if info.is_dir() else stat.S_IFREG)):
                raise BundleError("unsafe ZIP entry")
            if info.is_dir():
                continue
            total += info.file_size
            if name in members or len(members) >= max_files or total > MAX_BUNDLE_BYTES:
                raise BundleError("duplicate or oversized ZIP contents")
            members[name] = archive.read(info)
    return members


def snapshot(path: Path, *, backend: str | None = None) -> tuple[bytes, dict[str, Any]]:
    """One deterministic upload for both DIRECTORY and ZIP. Keep manifest bytes exact."""
    # Only the caller's pin can raise the limit, before any manifest policy is read.
    max_files = MAX_COLAB_BUNDLE_FILES if backend == "colab" else MAX_BUNDLE_FILES
    path = Path(os.path.abspath(path.expanduser()))
    if path.is_symlink() or path.resolve() != path:
        raise BundleError("bundle path must not use symlinks")
    if path.is_dir():
        raw = _zip_job_bytes(path, max_files=max_files)
    else:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 2 * MAX_BUNDLE_BYTES:
            raise BundleError("expected a bounded regular ZIP file")
        with os.fdopen(os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)), "rb") as stream:
            if not os.path.samestat(info, os.fstat(stream.fileno())):
                raise BundleError("bundle replaced while opening")
            raw = stream.read(info.st_size + 1)
            if len(raw) != info.st_size:
                raise BundleError("bundle changed while reading")
    try:
        members = _safe_zip(raw, max_files=max_files)
        manifest = json.loads(members["manifest.json"])
    except (ValueError, KeyError, zipfile.BadZipFile, RuntimeError) as exc:
        raise BundleError("invalid bundle archive or manifest") from exc
    if not isinstance(manifest, dict):
        raise BundleError("manifest must be an object")
    paths = _upload_relpaths(manifest, max_files=max_files)
    if [r.as_posix() for r in paths] != manifest["upload_files"]:
        raise BundleError("upload_files paths must be canonical")
    if {r.as_posix() for r in paths} != members.keys():
        raise BundleError("ZIP must contain exactly upload_files at its root")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for rel in paths:
            name = rel.as_posix()
            data = members[name]
            if (any(p.lower() in {".git", ".ssh", ".aws", ".config", ".netrc", ".gnupg",
                                 ".kaggle", ".kube", ".docker", "credentials", "secrets", ".secrets", ".npmrc"} or p.lower().startswith(".env")
                    or any(ord(c) < 32 for c in p) for p in rel.parts)
                    or rel.name.lower() in {"client.json", "authorized_keys", "id_rsa", "id_ed25519"}
                    or re.search(rb"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----|"
                                 rb"(?i:(?:refresh_token|client_secret|api_key|access_token|api_token|hcloud_token|"
                                 rb"modal_token_secret|github_token|private_key|password)[\"']?\s*[:=]\s*"
                                 rb"[\"']?[^\s\"'$]+)", data)):
                raise BundleError("sensitive upload rejected")
            item = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            item.compress_type = zipfile.ZIP_DEFLATED
            item.external_attr = 0o600 << 16
            archive.writestr(item, data)
    return buf.getvalue(), manifest


class Bundle:
    """Map the flat Kaggle dialect to a broker request without changing its bytes."""

    def __init__(self, path: Path, backend: str | None = None):
        import math
        from .state import validate_job_id

        self.backend_pin = backend
        self.data, m = snapshot(path, backend=backend)
        self.manifest = m
        with zipfile.ZipFile(io.BytesIO(self.data)) as archive:
            self.manifest_sha256 = hashlib.sha256(archive.read("manifest.json")).hexdigest()
        self.sha256 = hashlib.sha256(self.data).hexdigest()
        self.job_id = validate_job_id(m.get("job_id", "bundle-" + self.sha256[:20]))
        if "constraints" in m:
            raise BundleError("portable resources are flat, not under constraints")
        for key in ("enable_internet", "gpu", "allow_remote", "require_network_isolation"):
            if key in m and type(m[key]) is not bool:
                raise BundleError(f"{key} must be a boolean")
        if not isinstance(m.get("policy", {}), dict):
            raise BundleError("policy must be an object")
        policy = dict(m.get("policy", {}))
        for key in ("allow_remote", "data_locality", "require_network_isolation"):
            if key in m:
                if key in policy and policy[key] != m[key]:
                    raise BundleError(f"conflicting {key} policy")
                policy[key] = m[key]
        if "backends" in policy and "preferred_backends" in policy:
            raise BundleError("supply only one backend allowlist")
        if backend:
            if "backend" in policy and policy["backend"] != backend:
                raise BundleError("backend conflicts with bundle policy")
            allowed = policy.get("backends", policy.get("preferred_backends"))
            if allowed is not None:
                from .planner import backends_allowlist_value
                valid, error = backends_allowlist_value(policy)
                if error or backend not in (valid or []):
                    raise BundleError("backend conflicts with bundle allowlist")
                policy.pop("backends", None)
                policy.pop("preferred_backends", None)
            policy["backend"] = backend
        self.isolation = policy.get("require_network_isolation", False)
        if type(self.isolation) is not bool or self.isolation and m.get("enable_internet"):
            raise BundleError("invalid or contradictory network isolation policy")
        for key in ("cores", "parallelism", "total_units", "chunks", "memory_mb", "timeout_sec", "estimated_runtime_sec", "ephemeral_disk_mb"):
            if key in m and (type(m[key]) is not int or m[key] < (0 if key in ("memory_mb", "ephemeral_disk_mb") else 1)):
                raise BundleError(f"invalid {key}")
        for key in ("peak_ram_gb", "core_hours", "est_core_hours"):
            if key in m and (type(m[key]) not in (float, int) or not math.isfinite(m[key]) or m[key] < 0):
                raise BundleError(f"invalid {key}")
        if _total_units(m) != 1 or m.get("chunks", 1) != 1:
            raise BundleError("portable submission currently supports one unit")
        if "parallelism" in m and "cores" in m and m["parallelism"] != m["cores"]:
            raise BundleError("conflicting CPU estimates")
        self.outputs = sorted(output_allowlist(m, binary=True))
        self.cores = m.get("parallelism", m.get("cores", 1))
        self.memory_mb = max(m.get("memory_mb", 0), math.ceil(m.get("peak_ram_gb", 0) * 1024))
        self.disk_mb = m.get("ephemeral_disk_mb", 0)
        self.wall_seconds = m.get("timeout_sec")
        self.job = {
            "job_id": self.job_id, "task_family": m.get("task_family", "enumeration"),
            "task_type": m.get("task_type", ""), "policy": policy,
            "constraints": {"cores": self.cores, "memory_mb": self.memory_mb, "ephemeral_disk_mb": self.disk_mb,
                            "gpu": m.get("gpu", False), "total_units": 1,
                            "core_hours": m.get("core_hours", m.get("est_core_hours", 0)),
                            "timeout_sec": self.wall_seconds or 0},
            "provenance": {"bundle_sha256": self.sha256},
        }

    def kaggle_barrier(self, config, gpu: bool) -> str:
        if gpu:
            return "kaggle_gpu_planning_only"
        if self.manifest.get("enable_internet") and getattr(config, "kaggle_allow_internet", False) is not True:
            return "kaggle_internet_not_allowed"
        try:
            output_allowlist(self.manifest)
        except BundleError:
            return "kaggle_output_format_unsupported"
        from .kaggle_backend import _kernel_source
        try:
            _kernel_source(self.data, self.job_id)
        except BundleError:
            return "kaggle_source_too_large"
        return ""
