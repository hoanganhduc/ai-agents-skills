#!/usr/bin/env python3
"""Compute policy text shared by every agent an ARL loop launches.

Why this module exists
----------------------
The heavy-compute rules live in the autonomous-research-loop skill body and in
``canonical/instructions/compute-offload-routing.md``. Neither reaches the agents
that actually run compute:

* ``iteration_prompt`` (the drive primary contract) said nothing about compute,
  so a loop could only enforce lanes by hand-wiring a suffix into a per-loop
  ``AAS_AUTOLOOP_CMD_<PROVIDER>`` wrapper.
* Panel agents are worse off. ``panel_parent`` builds their brief from
  ``recovery.md`` and the iteration artifacts alone, does not honour the command
  override, and never shows ``loop_state.standing_orders``. A panel reviewer is
  therefore structurally unable to learn the loop's compute rules.

The observed failure: a result-review agent launched a detached 90-minute local
search that outlived the iteration it belonged to, kept a core busy for its full
timeout on a saturated 4-core host, and produced nothing anyone collected. A
backend allowlist in the broker cannot prevent that, because the job never
reached the broker.

This module renders one block, injected into both prompt builders.

Rendering contract: never raise or block prompt construction. A loop with no
standing orders still gets the standing rules. The separate host execution
guard fails closed on unreadable policy, explicit empty allowlists, denied
services, changed policy bindings, or active operator controls.
"""

from __future__ import annotations

import json
import hashlib
import os
import re
import stat
import sys
from pathlib import Path
from typing import Any


def execution_policy_snapshot(run_dir: Path, service: str) -> dict[str, Any]:
    """Bind a host effect to every explicit run allowlist and denylist.

    This supplements an independently authorized backend request. Absence of a
    run restriction is not itself dispatch authorization. Empty structured
    allowlists remain empty; prose cannot grant machine-readable permission.
    """
    from state_transaction import _read_bytes_nofollow
    from goal_focus import _compute_services

    documents: dict[str, Any] = {}
    for name in ("compute_policy.json", "loop_state.json", "current_plan.json"):
        try:
            raw = _read_bytes_nofollow(Path(run_dir) / name)
        except FileNotFoundError:
            documents[name] = None
            continue
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError(f"compute policy source {name} must be an object")
        documents[name] = value
    external = documents["compute_policy.json"]
    if external is not None and "policy" in external:
        external = external["policy"]
    state = documents["loop_state.json"] or {}
    orders = state.get("standing_orders") or {}
    if not isinstance(orders, dict):
        raise ValueError("compute standing orders must be an object")
    standing = orders.get("compute")
    plan = documents["current_plan.json"] or {}
    selected = plan.get("compute_policy")
    policies = {"compute_policy.json": external, "standing_orders.compute": standing,
                "current_plan.compute_policy": selected}
    allowed: list[set[str]] = []
    forbidden: set[str] = set()
    for name, policy in policies.items():
        if policy is None:
            continue
        if not isinstance(policy, dict):
            raise ValueError(f"{name} requires structured compute policy before remote execution")
        for field in ("allowed_services", "backends", "user_allowed_services", "pinned_allowed_services", "backend", "forbidden_services"):
            if field not in policy:
                continue
            value = policy[field]
            if not isinstance(value, (str, list)) or (isinstance(value, list) and any(not isinstance(item, str) or not item.strip() for item in value)):
                raise ValueError(f"{name}.{field} is not a valid compute service list")
            lanes = _compute_services(value)
            if field == "forbidden_services":
                forbidden.update(lanes)
            else:
                allowed.append(lanes)
    if service in forbidden or any(service not in lanes for lanes in allowed):
        raise ValueError(f"compute service {service} is not permitted by the current run policy")
    revision = plan.get("plan_revision")
    if revision is not None and (type(revision) is not int or revision < 0):
        raise ValueError("compute policy plan revision is invalid")
    binding = {"service": service, "policies": policies, "plan_revision": revision}
    return {"schema_version": "execution_policy_binding.v1", "service": service,
            "policy_sha256": hashlib.sha256(json.dumps(binding, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
            "plan_revision": revision, "explicit_restrictions": bool(allowed or forbidden)}


def require_execution_policy(run_dir: Path, service: str, *, expected: dict[str, Any] | None = None) -> dict[str, Any]:
    """Immediately pre-effect control/policy check; never changes authority."""
    if any((Path(run_dir) / name).exists() for name in ("STOP_REQUESTED", "PAUSE", "BLOCKED")):
        raise ValueError("operator control blocks remote compute execution")
    current = execution_policy_snapshot(run_dir, service)
    if expected is not None and current != expected:
        raise ValueError("compute policy changed after host execution registration")
    return current


def host_colab_default() -> bool:
    """Only opt new loops in. The broker rechecks the full grant on every job."""
    if sys.platform != "linux":
        return False
    from state_transaction import _read_bytes_nofollow

    path = Path.home() / ".config/ai-agents-skills/colab/arl-default.json"
    try:
        settings = json.loads(_read_bytes_nofollow(
            path, max_bytes=16384, require_private=True, require_single_link=True,
            require_current_owner=True))
    except (OSError, ValueError, RuntimeError):
        return False
    return (isinstance(settings, dict) and settings.get("schema") == "colab-arl.v1"
            and all(settings.get(k) is True for k in ("enabled", "network", "compute_units")))


def colab_authority(run_dir: Path) -> dict[str, Any]:
    """Standing consent only narrows the reviewed host pin and active loop."""
    from goal_focus import _pinned_compute_policy, _policy_allowed, _read_object
    from datetime import datetime, timezone
    import math

    snapshot = require_execution_policy(run_dir, "colab")
    plan = _read_object(run_dir / "current_plan.json", required=True)
    state = _read_object(run_dir / "loop_state.json", required=True)
    budget = _read_object(run_dir / "budget.json", required=True)
    # Require an independent operator pin, even for plans created by older
    # versions that preserved candidate-supplied user_allowed_services.
    pinned, _, _ = _pinned_compute_policy(run_dir, {})
    selected = plan.get("compute_policy")
    if (not isinstance(selected, dict) or "colab" not in _policy_allowed(selected) or "colab" not in pinned
            or state.get("status") not in {"initialized", "running"}
            or not isinstance(state.get("run_id"), str) or not state["run_id"]):
        raise ValueError("Colab requires an active loop and an explicit user pin and plan")
    if plan.get("state") != "active":
        raise ValueError("the current plan is inactive")
    horizon = plan.get("valid_through_iteration")
    completed = state.get("last_iteration", 0)
    if type(completed) is not int or completed < 0 or (
            horizon is not None and (type(horizon) is not int or horizon <= completed)):
        raise ValueError("the current plan has expired")
    for unit in ("tokens", "usd", "iterations"):
        cap, used = budget.get("max_" + unit, 0), budget.get("spent_" + unit, 0)
        if not all(type(v) in (float, int) and math.isfinite(v) and v >= 0 for v in (cap, used)):
            raise ValueError("invalid loop budget")
        if cap and (used >= cap or (unit == "iterations" and completed >= cap)):
            raise ValueError("loop budget exhausted")
    limit = budget.get("max_wall_time_seconds", 0)
    if type(limit) not in (int, float) or not math.isfinite(limit) or limit < 0:
        raise ValueError("invalid loop time budget")
    deadline = None
    if limit:
        started = datetime.fromisoformat(state["created_at"].replace("Z", "+00:00"))
        deadline = (started if started.tzinfo else started.replace(tzinfo=timezone.utc)).timestamp() + limit
        if deadline <= datetime.now(timezone.utc).timestamp():
            raise ValueError("loop wall limit exhausted")
    # Only the host's default registry can authorize unattended dispatch.
    # An arbitrary loop folder or a caller-selected registry cannot do so.
    from state_transaction import _read_bytes_nofollow

    run_id = state["run_id"]
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}", run_id):
        raise ValueError("invalid loop identity")
    registry = Path.home() / ".local/share/ai-agents-skills/autoloop/active.d"
    row = json.loads(_read_bytes_nofollow(registry / (run_id + ".json"), max_bytes=1_000_000,
                                          require_private=True, require_single_link=True,
                                          require_current_owner=True))
    project = Path(row["project_root"])
    if (row["loop_dir"] != str(run_dir) or row["run_id"] != run_id or row["driver"] is not True
            or type(row["pid"]) is not int or row["pid"] <= 0 or not row["registration_id"]
            or not project.is_absolute() or project.resolve() != project or not project.is_dir()):
        raise ValueError("no matching Colab driver registration")
    os.kill(row["pid"], 0)
    require_execution_policy(run_dir, "colab", expected=snapshot)
    return {"run_id": run_id, "loop_policy_sha256": snapshot["policy_sha256"], "project_root": str(project),
            "registration_id": row["registration_id"], "loop_deadline": deadline}


# Host-accepted job_ref charset (append-iteration / Goal-Focus compute rows).
_JOB_REF_SAFE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@-]{0,199}$")

# Kept short on purpose: it is prepended to every panel brief and iteration
# contract, and panel briefs are truncated at max_chars.
STANDING_RULES = (
    "## Compute policy (binding)\n"
    "\n"
    "1. Do not launch detached or backgrounded heavy compute. No `nohup`, no "
    "trailing `&`, no bare `timeout ... &`. Your session ends when this "
    "iteration or review ends; a detached job outlives it, holds a core for its "
    "whole timeout, and no gate ever collects its output.\n"
    "2. Route heavy computation (enumeration, exhaustive or prescribed-endpoint "
    "search, censuses, sweeps, certificate suites) through the compute broker "
    "rather than running it inline. Use `run plan` as the **routing** decision "
    "boundary and let its adequacy and self-preservation policy choose among "
    "permitted lanes. `run plan` does **not** execute Hetzner or Kaggle work.\n"
    "3. After a plan selects (or the loop allowlists) Hetzner or Kaggle, execute "
    "via the **lane skill**: Hetzner free `preflight` then `oneshot --confirm` "
    "(up→push→run→wait→fetch→down with guaranteed teardown); Kaggle free "
    "offline `preflight`, then reviewed one-unit CPU `push --bundle-sha256 HEX --confirm`, "
    "status/wait/fetch bound to the recorded submission intent. Live GPU and multi-run "
    "remain disabled. Prefer disjoint dual-lane shards when "
    "both lanes are allowed and the work partitions. Host-verify fetched "
    "`out/` / runner logs before banking; never bank agent summary alone.\n"
    "3b. For user-pinned Colab CPU, use the host's standing policy when available. "
    "Run the Colab plan and submit with both returned hashes through the compute proxy "
    "(or the managed launcher with --arl-run on the host). No per-job questions for "
    "eligible public bundles. Never supply consent flags yourself or bypass a refusal. "
    "Wait, fetch and verify results. Record the service as colab.\n"
    "4. Ensure lane credentials are in the **process environment** before "
    "lifecycle verbs: Hetzner needs `HCLOUD_TOKEN` set (env only; never print, "
    "never argv, never an `hcloud` context file). If it is unset, use an "
    "installation- or loop-owned secret loader — do not invent a store path in "
    "prompt prose. Kaggle uses guarded KAGGLE_API_TOKEN environment projection, "
    "never a token pathname copied into a job. "
    "Note: `doctor`/`preflight` may run without a Hetzner token, but "
    "`available`/`api_unreachable` without a loaded token is not a final "
    "infrastructure verdict.\n"
    "5. Treat user-named compute resources as a strict allowlist. When the loop "
    "names lanes, encode them as `policy.backends` on the job and use only "
    "those. Do not fall through to local or to an unlisted lane while any "
    "listed lane is still available. Known hard exhaustion or user exclusions "
    "must not trigger retries or account probes. Inspect retained host evidence "
    "and offline same-bundle adequacy first; live account diagnostics require "
    "explicit authorization. Record availability, budget and unresolved causes; "
    "a diagnostic never widens the allowlist or authorizes a heavy substitute.\n"
    "6. Local compute is for work that finishes in about a minute on one core: "
    "smoke tests, bundle validation, reading a result a lane already produced, "
    "or short `lake build` / `lake exe axiom_audit` when the loop allowlists "
    "`local`. Run it under the loop's guard or the throttled local queue, never bare.\n"
    "6b. When reporting compute with `--compute-run` / staged provenance, "
    "`job_ref` must be a short **slug** (letters, digits, `._:/@-` only — "
    "**no spaces**), e.g. `lake-build-artifact` or `axiom-audit`. Put the full "
    "command or log path in `detail`, not in `job_ref`. The host may slugify a "
    "command-like job_ref, but prefer correct slugs.\n"
    "7. A refusal from a guard or the broker is an instruction, not a result. It "
    "means partition the work and send it remote (or recheck lane preflight per "
    "rule 5); it never means retry heavy work unthrottled locally.\n"
    "8. Interpret preflight carefully: `ok: true` is not availability. Use "
    "`available`, `adequate`, `within_auto_approve`, and `budget_verdict` "
    "together. Prefer `oneshot` over ad-hoc up/run without teardown; if a run "
    "crashes mid-lifecycle use the lane `down --orphans --confirm` path. "
    "See `skills/hetzner-research-compute/references/agent-loop-integration.md`."
)


def normalize_compute_job_ref(value: object) -> tuple[str | None, str | None]:
    """Return ``(safe_job_ref, residual_detail)`` for a compute run row.

    Agents often put full shell commands (with spaces) in ``job_ref``. The host
    contract only allows a bounded safe identifier. This helper slugifies unsafe
    values and returns the original text so callers can preserve it in
    ``detail`` instead of failing the whole iteration submit.
    """

    if value in (None, ""):
        return None, None
    if not isinstance(value, str):
        value = str(value)
    raw = value.strip()
    if not raw:
        return None, None
    if _JOB_REF_SAFE.fullmatch(raw) is not None:
        return raw, None

    slug = re.sub(r"\s+", "-", raw)
    slug = re.sub(r"[^A-Za-z0-9._:/@-]+", "-", slug)
    slug = re.sub(r"-{2,}", "-", slug).strip("-._:/@")
    if not slug:
        slug = "compute-run"
    if re.match(r"^[A-Za-z0-9]", slug) is None:
        slug = f"j-{slug}"
    slug = slug[:200]
    if _JOB_REF_SAFE.fullmatch(slug) is None:
        slug = re.sub(r"[^A-Za-z0-9._:/@-]", "", slug)[:200]
        if not slug or re.match(r"^[A-Za-z0-9]", slug) is None:
            slug = "compute-run"
    residual = raw if raw != slug else None
    return slug, residual


def _read_regular_text(path: Path, *, max_bytes: int = 2_000_000) -> str:
    """Read one regular file without following a leaf symlink."""

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > max_bytes:
            raise OSError(f"unsafe or oversized compute-policy input: {path}")
        with os.fdopen(fd, "rb", closefd=False) as handle:
            payload = handle.read(max_bytes + 1)
        if len(payload) > max_bytes:
            raise OSError(f"oversized compute-policy input: {path}")
        return payload.decode("utf-8")
    finally:
        os.close(fd)


def _standing_orders_compute_from_state(state: Any) -> str:
    """Render compute standing orders from an already trusted document."""

    if not isinstance(state, dict):
        return ""
    orders = state.get("standing_orders")
    if not isinstance(orders, dict):
        return ""
    value = orders.get("compute")
    if isinstance(value, str):
        text = value.strip()
    elif isinstance(value, (list, tuple)):
        text = "\n".join(f"- {str(v).strip()}" for v in value if str(v).strip())
    elif isinstance(value, dict):
        allowed = value.get("allowed_services") or value.get("backends") or []
        forbidden = value.get("forbidden_services") or []
        if isinstance(allowed, str):
            allowed = [allowed]
        if isinstance(forbidden, str):
            forbidden = [forbidden]
        text = (
            "Structured allowlist: "
            + (", ".join(str(item) for item in allowed if str(item)) or "none specified")
            + "; forbidden: "
            + (", ".join(str(item) for item in forbidden if str(item)) or "none")
            + "."
        )
    else:
        return ""
    return text[:2000]


def _goal_focus_compute_policy_from_plan(value: Any) -> str:
    """Render the canonical reviewed plan policy from a trusted document."""

    if not isinstance(value, dict) or not isinstance(value.get("compute_policy"), dict):
        return ""
    policy = value["compute_policy"]
    allowed = policy.get("allowed_services") or []
    forbidden = policy.get("forbidden_services") or []
    if isinstance(allowed, str):
        allowed = [allowed]
    if isinstance(forbidden, str):
        forbidden = [forbidden]
    return (
        "Authoritative current_plan allowlist: "
        + (", ".join(str(item) for item in allowed if str(item)) or "no plan-specific restriction")
        + "; forbidden: "
        + (", ".join(str(item) for item in forbidden if str(item)) or "none")
        + ". Report each actual service in the staged record, or explicitly report no compute."
    )[:2000]


def compute_policy_block_from_documents(
    loop_state: Any = None, current_plan: Any = None
) -> str:
    """Render a panel-safe compute block from host-opened documents."""

    parts = [STANDING_RULES]
    goal_focus_policy = _goal_focus_compute_policy_from_plan(current_plan)
    orders = _standing_orders_compute_from_state(loop_state)
    if goal_focus_policy:
        parts.append("### Goal-Focus compute policy\n\n" + goal_focus_policy)
    if orders:
        parts.append(
            "### Standing orders for this loop (loop_state.standing_orders.compute)"
            "\n\n" + orders
        )
    return "\n\n".join(parts)


def compute_policy_block(run_dir: Path | str | None = None) -> str:
    """Render the compute block for an agent prompt.

    Returns a leading-newline-separated section, or the standing rules alone
    when no loop-specific orders exist. Safe to concatenate unconditionally.
    """
    if run_dir is not None:
        state: Any = None
        plan: Any = None
        try:
            state_path = Path(run_dir) / "loop_state.json"
            state = json.loads(_read_regular_text(state_path))
        except Exception:  # noqa: BLE001 — prompt construction must never fail
            state = None
        try:
            plan_path = Path(run_dir) / "current_plan.json"
            plan = json.loads(_read_regular_text(plan_path))
        except Exception:  # noqa: BLE001 — prompt construction must never fail
            plan = None
        return compute_policy_block_from_documents(state, plan)
    return compute_policy_block_from_documents()


def compute_policy_addon(run_dir: Path | str | None = None) -> str:
    """Same block, prefixed for appending to an existing prompt string."""
    return "\n\n" + compute_policy_block(run_dir)
