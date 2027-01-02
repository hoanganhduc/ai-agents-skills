"""Personal Colab. Google OAuth, public v1beta discovery, hosted MCP and file transport.

Only the Ubuntu controller sees credentials. Never forward provider response bodies
or exception details to the broker, the uploaded job or the notification channel.
"""
from __future__ import annotations

import base64
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import math
from pathlib import Path
import re
import secrets
import sys
import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit
import uuid

from . import state
from .config import ColabConfig

API = "colaboratory.googleapis.com"
SCOPE = "https://www.googleapis.com/auth/colaboratory"
USAGE_SCOPE = "https://www.googleapis.com/auth/userinfo.email"
RETRYABLE = {"DEADLINE_EXCEEDED", "UNAVAILABLE", "RESOURCE_EXHAUSTED"}
MAX_REPLY = 2 * 1024**2


class ColabError(RuntimeError):
    """Only locally defined reason codes may cross the provider boundary."""


def _error_code(raw: bytes, status: int) -> str:
    for code in ("ALREADY_EXISTS", "FAILED_PRECONDITION", "INVALID_ARGUMENT", "PERMISSION_DENIED",
                 "UNAUTHENTICATED", "RESOURCE_EXHAUSTED", "NOT_FOUND", "DEADLINE_EXCEEDED", "UNAVAILABLE"):
        if code.encode("ascii") in raw:
            return code
    # The MCP endpoint reports a missing runtime as an HTTP 200 JSON-RPC result marked isError
    # with a plain message and no code. Without this, reconciling a lost create never ends.
    if b"Requested entity was not found" in raw:
        return "NOT_FOUND"
    return {401: "UNAUTHENTICATED", 403: "PERMISSION_DENIED", 404: "NOT_FOUND",
            409: "ALREADY_EXISTS", 429: "RESOURCE_EXHAUSTED", 504: "DEADLINE_EXCEEDED",
            502: "UNAVAILABLE", 503: "UNAVAILABLE"}.get(status, "PROVIDER_ERROR")


def _request(host, path, *, headers=None, body=None, method="GET", timeout=30, sink=None):
    """Direct HTTPS only; never follow redirects carrying authorization headers."""
    connection = http.client.HTTPSConnection(host, timeout=timeout)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        if not 200 <= response.status < 300:
            raise ColabError(_error_code(response.read(8192), response.status))
        if sink is not None:
            while chunk := response.read(64 * 1024):
                sink(chunk)
            return None
        if response.getheader("Content-Type", "").startswith("text/event-stream"):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                line = response.readline(MAX_REPLY + 1)
                if not line or len(line) > MAX_REPLY:
                    break
                if line.startswith(b"data:"):
                    item = json.loads(line[5:])
                    if isinstance(item, dict) and ("result" in item or "error" in item):
                        return item
            raise ColabError("UNAVAILABLE")
        raw = response.read(MAX_REPLY + 1)
        if len(raw) > MAX_REPLY:
            raise ColabError("OVERSIZE_RESPONSE")
        if host == "colab.research.google.com":
            raw = raw.removeprefix(b")]}'").lstrip()
        obj = json.loads(raw or b"{}")
        if not isinstance(obj, dict):
            raise ColabError("MALFORMED_RESPONSE")
        return obj
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        raise ColabError("UNAVAILABLE") from None
    finally:
        connection.close()


def auth_root() -> Path:
    return Path.home() / ".config" / "ai-agents-skills" / "colab"


def _private_json(name: str) -> dict:
    try:
        return state.read_json(auth_root() / name)
    except (OSError, ValueError, UnicodeError):
        raise ColabError("colab_missing_or_unsafe_" + name) from None


def _client() -> dict:
    data = _private_json("client.json").get("installed")
    if not isinstance(data, dict) or not all(isinstance(data.get(k), str) and data[k]
                                             for k in ("project_id", "client_id", "client_secret")):
        raise ColabError("colab_desktop_oauth_client_required")
    if not re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", data["project_id"]):
        raise ColabError("invalid_colab_project")
    return data


def _exchange(client: dict, **fields) -> dict:
    form = urlencode(dict(client_id=client["client_id"], client_secret=client["client_secret"], **fields))
    data = _request("oauth2.googleapis.com", "/token", method="POST", body=form,
                    headers={"Content-Type": "application/x-www-form-urlencoded"})
    if not isinstance(data.get("access_token"), str) or not data["access_token"]:
        raise ColabError("colab_login_required")
    return data


def login(port: int, *, usage: bool = False) -> dict:
    """Installed-app OAuth with PKCE and a loopback callback. Never put tokens on argv."""
    if sys.platform != "linux":
        raise ColabError("colab_requires_linux_controller")
    client = _client()
    previous_owner = None
    if usage and (auth_root() / "oauth.json").exists():
        previous_owner = _credentials()[1]["owner"]
    scopes = ["openid", SCOPE]
    if usage:
        scopes.append(USAGE_SCOPE)
    nonce = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    redirect = f"http://127.0.0.1:{port}/"
    codes: list[str] = []

    class Callback(BaseHTTPRequestHandler):
        timeout = 5

        def log_message(self, *args):
            pass

        def do_GET(self):
            parts = urlsplit(self.path)
            fields = parse_qs(parts.query)
            if (self.headers.get("Host") != f"127.0.0.1:{port}" or parts.path != "/"
                    or fields.get("state") != [nonce] or len(fields.get("code", [])) != 1):
                self.send_error(400)
                return
            codes.append(fields["code"][0])
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"Code received. Return to the controller to check the result.")

    if not 1024 <= port <= 65535:
        raise ColabError("invalid_loopback_port")
    with HTTPServer(("127.0.0.1", port), Callback) as server:
        server.timeout = 2
        url = "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
            "client_id": client["client_id"], "redirect_uri": redirect, "response_type": "code",
            "access_type": "offline", "scope": " ".join(scopes), "prompt": "consent",
            "code_challenge": challenge, "code_challenge_method": "S256", "state": nonce,
        })
        print("Open this URL in your browser (forward the loopback port if using SSH):\n" + url,
              file=sys.stderr, flush=True)
        end = time.monotonic() + 300
        while not codes and time.monotonic() < end:
            server.handle_request()
    if not codes:
        raise ColabError("colab_login_timeout")
    data = _exchange(client, code=codes[0], code_verifier=verifier, redirect_uri=redirect,
                     grant_type="authorization_code")
    if not data.get("refresh_token"):
        raise ColabError("colab_refresh_token_missing")
    owner = _owner(data["access_token"])
    if previous_owner and previous_owner != owner:
        raise ColabError("colab_account_changed")
    if usage and "scope" in data and USAGE_SCOPE not in data["scope"].split():
        raise ColabError("usage_scope_not_granted")
    state.write_json(auth_root() / "oauth.json", {
        "usage": usage,
        "client_id": client["client_id"], "refresh_token": data["refresh_token"], "owner": owner,
    })
    return {"authenticated": True, "project": client["project_id"], "owner": owner}


def _owner(token: str) -> str:
    user = _request("openidconnect.googleapis.com", "/v1/userinfo", headers={"Authorization": "Bearer " + token})
    if not isinstance(user.get("sub"), str) or not user["sub"]:
        raise ColabError("colab_account_unverified")
    return hashlib.sha256(user["sub"].encode()).hexdigest()


def _credentials() -> tuple[dict, dict]:
    client, token = _client(), _private_json("oauth.json")
    if (client["client_id"] != token.get("client_id") or not token.get("refresh_token")
            or not re.fullmatch(r"[0-9a-f]{64}", str(token.get("owner", "")))):
        raise ColabError("colab_login_required")
    return client, token


class Colab:
    def __init__(self):
        self.client, self.credentials = _credentials()
        self.owner = self.credentials["owner"]
        self.expiry = 0.0
        self.lock = threading.Lock()

    def headers(self) -> dict:
        with self.lock:
            if time.monotonic() >= self.expiry:
                data = _exchange(self.client, grant_type="refresh_token",
                                 refresh_token=self.credentials["refresh_token"])
                if _owner(data["access_token"]) != self.owner:
                    raise ColabError("colab_account_changed")
                self.access = data["access_token"]
                self.expiry = time.monotonic() + max(0, int(data.get("expires_in", 0)) - 120)
            return {"Authorization": "Bearer " + self.access,
                    "x-goog-user-project": self.client["project_id"]}

    def usage(self) -> dict:
        """Account snapshot from the same first-party source as google-colab-cli 0.8.1."""
        if self.credentials.get("usage") is not True:
            raise ColabError("colab_login_with_usage_required")
        auth = self.headers()["Authorization"]
        data = _request("colab.research.google.com", "/tun/m/ccu-info?authuser=0",
                        headers={"Authorization": auth, "Accept": "application/json",
                                 "X-Colab-Client-Agent": "colab-cli"}, timeout=self._timeout(10))
        balance, rate, count = (data.get(key) for key in
                                ("currentBalance", "consumptionRateHourly", "assignmentsCount"))
        if (type(count) is not int or count < 0
                or any(type(x) not in (int, float) or not math.isfinite(x) or x < 0 for x in (rate, balance))):
            raise ColabError("invalid_colab_usage")
        return {"available": True, "scope": "account", "time": time.time(),
                "balance_cu": balance, "cu_per_hour": rate, "active_assignments": count}

    def discover(self) -> dict:
        subscription = _request(API, "/v1beta/subscription", headers=self.headers())
        response = _request(API, "/v1beta/runtimespecs", headers=self.headers())
        candidates = response.get("runtimeSpecs", [])
        if not isinstance(candidates, list):
            raise ColabError("MALFORMED_RESPONSE")
        specs = [s["key"] for s in candidates if isinstance(s, dict)
                 and s.get("eligible") is True and isinstance(s.get("key"), dict)]
        tier = subscription.get("tier")
        if tier not in ("SUBSCRIPTION_TIER_FREE", "SUBSCRIPTION_TIER_PRO", "SUBSCRIPTION_TIER_PRO_PLUS"):
            raise ColabError("colab_unknown_tier")
        return {"tier": tier, "specs": specs, "owner": self.owner, "project": self.client["project_id"]}

    def _timeout(self, seconds):
        deadline = getattr(self, "deadline", None)
        if deadline is None:
            return seconds
        remaining = deadline - time.time()
        if remaining <= 0:
            raise ColabError("deadline")
        return min(seconds, remaining)

    def call(self, tool: str, **args) -> dict:
        request_id = str(uuid.uuid4())
        body = json.dumps({"jsonrpc": "2.0", "id": request_id, "method": "tools/call",
                           "params": {"name": tool, "arguments": args}}).encode()
        response = _request(API, "/mcp", headers={**self.headers(), "Content-Type": "application/json",
                            "Accept": "application/json, text/event-stream"}, method="POST", body=body,
                            timeout=self._timeout(630 if tool in ("execute_code", "create_runtime") else 45))
        if response.get("id") != request_id:
            raise ColabError("MALFORMED_RESPONSE")
        result = response.get("result")
        if "error" in response or not isinstance(result, dict) or result.get("isError"):
            raise ColabError(_error_code(json.dumps(response).encode(), 200))
        data = result.get("structuredContent")
        if data is None and result.get("content"):
            try:
                data = json.loads(result["content"][0]["text"])
            except (TypeError, KeyError, IndexError, ValueError):
                raise ColabError("MALFORMED_RESPONSE") from None
        if data is None and tool in {"delete_session", "delete_runtime"}:
            return {}
        if not isinstance(data, dict):
            raise ColabError("MALFORMED_RESPONSE")
        return data

    def files(self, name: str, path: str, *, data=None, sink=None):
        """Get a fresh short-lived proxy token. Never send OAuth headers to the VM."""
        if not re.fullmatch(r"content/[A-Za-z0-9_./-]+", path) or "." in path.split("/") or ".." in path.split("/"):
            raise ColabError("unsafe_colab_path")
        runtime = self.call("get_runtime", name=name)
        if runtime.get("name") != name:
            raise ColabError("runtime_identity_mismatch")
        info = runtime.get("connectionInfo")
        if (not isinstance(info, dict) or not isinstance(info.get("token"), str)
                or not isinstance(info.get("url"), str)):
            raise ColabError("unsafe_colab_proxy")
        try:
            url = urlsplit(info["url"])
            port = url.port
        except ValueError:
            raise ColabError("unsafe_colab_proxy") from None
        host = url.hostname or ""
        # Personal Colab's Jupyter proxy uses a port-prefixed runtime label and a region.
        runtime_proxy = re.fullmatch(
            r"8080-[a-z0-9](?:[a-z0-9-]{0,56}[a-z0-9])?\.[a-z]+-[a-z]+[0-9]+\.prod\.r\.colab\.dev", host
        )
        trusted = host.endswith((".googleusercontent.com", ".googleapis.com", ".colab.google.com"))
        if (url.scheme != "https" or url.username is not None or url.password is not None
                or port not in (443, None) or url.query or url.fragment or not info["token"]
                or not (trusted or runtime_proxy)):
            raise ColabError("unsafe_colab_proxy")
        headers = {"X-Colab-Runtime-Proxy-Token": info["token"]}
        prefix = url.path.rstrip("/")
        if data is not None:
            body = json.dumps({"type": "file", "format": "base64",
                               "content": base64.b64encode(data).decode("ascii")}).encode()
            return _request(url.hostname, prefix + "/api/contents/" + path, method="PUT",
                            headers={**headers, "Content-Type": "application/json"}, body=body, timeout=self._timeout(30))
        return _request(url.hostname, prefix + "/files/" + path, headers=headers, sink=sink, timeout=self._timeout(30))


def usage_snapshot(api) -> dict:
    if api is None or not hasattr(api, "usage"):
        return {"available": False, "reason": "colab_usage_unavailable"}
    try:
        return api.usage()
    except ColabError as error:
        return {"available": False, "reason": str(error)}
    except (OSError, ValueError, OverflowError, TypeError):
        return {"available": False, "reason": "colab_usage_unavailable"}


def usage_summary(samples):
    """Report observed account deltas separately from attribution to a single VM."""
    before, during, after = (samples.get(key, {}) for key in ("before", "during", "after"))
    valid = before.get("available") and after.get("available")
    alone = bool(valid and during.get("available") and before["active_assignments"] == 0
                 and during["active_assignments"] == 1 and after["active_assignments"] == 0)
    return {"scope": "account", "samples": samples, "single_assignment_observed": alone,
            "balance_drop_cu": round(before["balance_cu"] - after["balance_cu"], 9) if valid else None,
            "observed_rate_cu_per_hour": during["cu_per_hour"] if alone and during["cu_per_hour"] > 0 else None}


def _profile_path(identity, spec):
    # The rate is account-specific. Never copy it from a different owner or runtime shape.
    key = [identity[k] for k in ("project", "owner", "tier")] + [spec]
    fingerprint = hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()
    return auth_root() / "measurements" / (fingerprint + ".json")


def remember_measurement(record):
    usage = record.get("usage", {})
    if not usage.get("single_assignment_observed") or not record.get("verified"):
        return
    during = usage["samples"]["during"]
    rate = usage["observed_rate_cu_per_hour"]
    if not rate or rate < 0:
        return
    sample = {"time": during["time"], "cu_per_hour": rate, "runtime_spec": record["runtime_spec"],
              "hardware": record["hardware"], "elapsed_seconds": record["elapsed_seconds"],
              "bundle_sha256": record["bundle_sha256"], "resources": record.get("resources", {})}
    state.write_json(_profile_path(record, record["runtime_spec"]), sample)


def forecast(info, spec, bundle, wall_seconds, usage):
    """Treat the last observed rate as an estimate. A missing price is never zero."""
    sample = None
    try:
        candidate = state.read_json(_profile_path(info, spec))
        rate = candidate.get("cu_per_hour")
        if (candidate.get("runtime_spec") == spec and type(rate) in (float, int)
                and math.isfinite(rate) and rate > 0):
            sample = candidate
    except (OSError, ValueError, OverflowError):
        pass
    rate = sample["cu_per_hour"] if sample else None
    hours = bundle.job["constraints"]["core_hours"]
    seconds = bundle.manifest.get("estimated_runtime_sec")
    basis = "declared_wall_time"
    if seconds is None and sample and sample["bundle_sha256"] == bundle.sha256:
        seconds = sample["elapsed_seconds"]
        basis = "previous_identical_bundle"
    if seconds is None and hours:
        seconds = math.ceil(hours * 3600 / bundle.cores)
        basis = "ideal_parallelism_excluding_setup"
    if seconds is None:
        seconds = wall_seconds
        basis = "wall_limit_only"
    known = rate is not None and usage.get("available") is True
    total_rate = rate + usage["cu_per_hour"] if known else None
    remaining = usage["balance_cu"] - seconds * total_rate / 3600 if known else None
    full = usage["balance_cu"] - wall_seconds * total_rate / 3600 if known else None
    hardware = sample.get("hardware") if sample else None
    fits = None if not hardware else (bundle.cores <= hardware["cores"] and bundle.memory_mb <= hardware["memory_mb"]
                                      and bundle.disk_mb <= hardware["disk_mb"])
    return {"account": usage, "last_observed_cu_per_hour": rate,
            "observation_time": sample["time"] if sample else None, "last_hardware": hardware,
            "last_bundle_resources": (sample.get("resources") if sample and sample["bundle_sha256"] == bundle.sha256
                                      else None),
            "requested": {"cores": bundle.cores, "memory_mb": bundle.memory_mb, "disk_mb": bundle.disk_mb},
            "fits_last_hardware": fits, "runtime_sec": seconds, "runtime_basis": basis,
            "within_wall_limit": seconds <= wall_seconds, "wall_limit_sec": wall_seconds,
            "estimated_compute_units": round(rate * seconds / 3600, 9) if rate is not None else None,
            "compute_units_at_wall_limit": round(rate * wall_seconds / 3600, 9) if rate is not None else None,
            "projected_account_balance_cu": round(remaining, 9) if known else None,
            "sufficient_at_estimate": remaining >= 0 if known else None,
            "sufficient_at_wall_limit": full >= 0 if known else None,
            "estimate_only": True, "approval_required": True}


def estimate_bundle(config, bundle):
    """An explicit read-only query works before service installation."""
    cfg = getattr(config, "colab", ColabConfig())
    policy = bundle.job["policy"]
    if (bundle.isolation or policy.get("data_locality") == "secret" or policy.get("allow_remote", True) is not True):
        raise ColabError("colab_remote_policy_forbidden")
    from .planner import GPU_TASK_MARKERS, explicit_gpu_request
    gpu, error = explicit_gpu_request(bundle.job["constraints"], policy)
    if error:
        raise ColabError("invalid_gpu_request")
    gpu = gpu or any(marker in str(bundle.job[key]).lower()
                     for marker in GPU_TASK_MARKERS for key in ("task_family", "task_type"))
    api = Colab()
    info = api.discover()
    spec = select_spec(info, cfg, gpu)
    if not spec:
        raise ColabError("colab_no_eligible_runtime")
    timeout = min(cfg.max_wall_seconds, bundle.wall_seconds or cfg.max_wall_seconds)
    return {"job_id": bundle.job_id, "runtime_spec": spec, "tier": info["tier"],
            "forecast": forecast(info, spec, bundle, timeout, usage_snapshot(api))}


def doctor(config, *, live=False) -> dict:
    cfg = getattr(config, "colab", ColabConfig())
    report = {"enabled": cfg.enabled, "supported": sys.platform == "linux", "configured": False,
              "ready": False, "google_contacted": False, "billing_changes": False}
    try:
        client, _ = _credentials()
        report.update(configured=True, project=client["project_id"])
        if live:
            report["google_contacted"] = True
            api = Colab()
            report.update(api.discover(), account=usage_snapshot(api))
        report["ready"] = cfg.enabled and report["supported"]
    except ColabError as error:
        report["reason"] = str(error)
    return report


def select_spec(info: dict, cfg: ColabConfig, gpu: bool) -> dict | None:
    for accelerator in cfg.gpu_families if gpu else ["NONE"]:
        spec = {"variant": "VARIANT_GPU" if gpu else "VARIANT_CPU", "shape": "SHAPE_STANDARD",
                "accelerator": accelerator}
        if spec in info["specs"]:
            return spec
    return None


def probe(config, estimate, bundle) -> dict:
    cfg = getattr(config, "colab", ColabConfig())

    def unavailable(reason):
        return {"available": False, "adequate": False, "backend": "colab", "reason": reason}

    if bundle is None:
        return unavailable("colab_requires_portable_bundle")
    if not cfg.enabled or sys.platform != "linux":
        return unavailable("colab_disabled" if not cfg.enabled else "colab_requires_linux_controller")
    if (bundle.isolation or estimate["data_locality"] == "secret"
            or bundle.job["policy"].get("allow_remote", True) is not True):
        return unavailable("colab_remote_policy_forbidden")
    if estimate["total_units"] != 1:
        return unavailable("colab_single_unit_only")
    timeout = min(bundle.wall_seconds or cfg.max_wall_seconds, cfg.max_wall_seconds)
    if estimate["core_hours"] * 3600 > timeout * estimate["parallelism"]:
        return unavailable("colab_wall_budget_exceeded")
    try:
        api = Colab()
        info = api.discover()
        spec = select_spec(info, cfg, estimate["gpu"])
    except ColabError as error:
        return unavailable(str(error))
    if spec is None:
        return unavailable("colab_no_eligible_runtime")
    return {"available": True, "adequate": True, "backend": "colab", "tier": info["tier"],
            "runtime_spec": spec, "owner": info["owner"], "project": info["project"],
            "forecast": forecast(info, spec, bundle, timeout, usage_snapshot(api)),
            "timeout_sec": timeout, "reason": "eligible; verify hardware before running"}
