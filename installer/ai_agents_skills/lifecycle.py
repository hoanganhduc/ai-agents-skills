from __future__ import annotations

import json
import os
import shutil
import uuid
from pathlib import Path
from typing import Any

from .capabilities import normalized_path_within, resolved_path_within
from .json_merge import (
    extract_hook_entry,
    json_array_at,
    json_path_value,
    load_json_object,
    merge_hook_entry,
    merge_json_value,
    merge_owned_strings,
    owned_string_entries,
    owned_strings_to_remove,
    remove_hook_entry,
    remove_owned_strings,
    restore_json_value,
)
from .managed_permissions import restore_managed_modes
from .openclaw_target_gate import real_openclaw_path_block_reason
from .render import SCOPE_CONSENT_SKILL, replace_or_append_block
from .state import (
    artifact_signature,
    load_state,
    run_record_path,
    save_state,
    signatures_match,
    state_for_root,
    state_dir,
    upsert_artifact,
    validate_run_id,
    write_text_atomic,
)
from .windows_security import require_handle_bound_mutation


WRITING_DOC_IDS = frozenset(
    {
        "instruction-doc:writing-style-settings",
        "instruction-doc:math-manuscript-style",
        "instruction-doc:graph-combinatorics-style",
        "instruction-doc:mathscinet-zbmath-review-style",
    }
)
WRITING_ROUTER_ID = "instruction-block:writing-instructions"


def uninstall(
    root: Path,
    skills: set[str] | None = None,
    agents: set[str] | None = None,
    artifacts: set[str] | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    if not dry_run:
        require_handle_bound_mutation("installer uninstall")
    state = load_state(root)
    targets = filter_artifacts(lifecycle_records(state), skills, agents, artifacts)
    actions = [plan_uninstall_action(item, root) for item in targets]
    mark_created_instruction_file_groups(actions)
    mark_created_settings_file_groups(actions)
    if dry_run:
        return {"dry_run": True, "actions": actions}
    preflight_uninstall_actions(root, actions)
    completed_keys: set[str | None] = set()
    removed = []
    results = []
    created_parent_dirs: list[str] = []
    for action in actions:
        result = apply_uninstall_action(action, root)
        if result.get("completed"):
            result["restored_permission_modes"] = restore_managed_modes(
                root, action.get("permission_origin", [])
            )
        results.append(result)
        if result.get("completed"):
            completed_keys.add(action.get("key"))
            removed.append(action)
            created_parent_dirs.extend(action.get("created_parent_dirs", []))
            state["artifacts"] = [
                item for item in state.get("artifacts", [])
                if item.get("key") != action.get("key")
            ]
            state["uninstall_records"] = [
                item for item in state.get("uninstall_records", [])
                if item.get("key") != action.get("key")
            ]
            save_state(root, state)
    cleanup_created_dirs(root, created_parent_dirs)
    return {"dry_run": False, "actions": results, "removed": removed}


def rollback(
    root: Path,
    run_id: str | None = None,
    skills: set[str] | None = None,
    agents: set[str] | None = None,
    artifacts: set[str] | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    if not dry_run:
        require_handle_bound_mutation("installer rollback")
    state = load_state(root)
    lifecycle_scope = state.get("artifacts", [])
    if run_id:
        actions = load_run_actions(root, state, run_id)
    else:
        actions = lifecycle_scope
    filter_scope = lifecycle_scope
    targets = [
        item for item in filter_artifacts(actions, skills, agents, artifacts, lifecycle_scope=filter_scope)
        if rollback_target_item(item)
    ]
    targets = reverse_writing_router_pairs_for_rollback(targets)
    mark_created_instruction_file_groups(targets)
    mark_created_settings_file_groups(targets)
    if dry_run:
        return {"dry_run": True, "actions": [{"operation": "rollback", **item} for item in targets]}
    preflight_rollback_targets(root, state, targets)
    restored = []
    created_parent_dirs: list[str] = []
    for item in targets:
        rollback_artifact(item, root)
        item["restored_permission_modes"] = restore_managed_modes(
            root,
            [
                *item.get("normalized_parent_modes", []),
                *(
                    [item["normalized_file_mode"]]
                    if isinstance(item.get("normalized_file_mode"), dict)
                    else []
                ),
            ],
        )
        restored.append(item)
        created_parent_dirs.extend(item.get("created_parent_dirs", []))
    target_keys = {target.get("key") for target in targets}
    remaining = [
        item for item in state.get("artifacts", [])
        if item.get("key") not in target_keys
    ]
    state["artifacts"] = remaining
    # A tombstone describes a removal this rollback has just undone.  Left in
    # place it outlives every artifact record, so a later uninstall either keeps
    # reporting a conflict for a path already in its pre-install state, or -- if
    # the user has since deleted that path themselves -- restores it from the old
    # backup, resurrecting what they deleted at a point when nothing is
    # installed.  Uninstall already retires its own records this way.
    state["uninstall_records"] = [
        item for item in state.get("uninstall_records", [])
        if item.get("key") not in target_keys
    ]
    for target in targets:
        previous = target.get("previous_state_artifact")
        if previous:
            upsert_artifact(state, previous)
    cleanup_created_dirs(root, created_parent_dirs)
    save_state(root, state)
    return {"dry_run": False, "restored": restored}


def reverse_writing_router_pairs_for_rollback(
    targets: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    result = list(targets)
    positions_by_key: dict[str, list[int]] = {}
    for index, item in enumerate(result):
        if (
            item.get("artifact_id") == WRITING_ROUTER_ID
            and item.get("router_phase") in {"pre", "post"}
        ):
            positions_by_key.setdefault(str(item.get("key")), []).append(index)
    for positions in positions_by_key.values():
        if len(positions) < 2:
            continue
        values = [result[index] for index in positions]
        for index, value in zip(positions, reversed(values)):
            result[index] = value
    return result


def filter_artifacts(
    artifacts: list[Any],
    skills: set[str] | None,
    agents: set[str] | None,
    artifact_ids: set[str] | None = None,
    lifecycle_scope: list[Any] | None = None,
) -> list[dict[str, Any]]:
    selected = []
    for item in artifacts:
        if not isinstance(item, dict):
            if not skills and not agents and not artifact_ids:
                selected.append({"managed": False, "invalid_record": item})
            continue
        if skills and item.get("skill") not in skills:
            continue
        if agents and item.get("agent") not in agents:
            continue
        if artifact_ids and item.get("artifact_id") not in artifact_ids:
            continue
        selected.append(item)
    if artifact_ids:
        return expand_writing_router_scope(
            lifecycle_scope or artifacts,
            selected,
        )
    return expand_runtime_lifecycle_scope(lifecycle_scope or artifacts, selected)


def expand_writing_router_scope(
    artifacts: list[Any],
    selected: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    affected_agents = {
        str(item.get("agent"))
        for item in selected
        if item.get("artifact_id") in WRITING_DOC_IDS and item.get("agent")
    }
    if not affected_agents:
        return selected
    selected_keys = {item.get("key") for item in selected}
    selected_doc_ids = {
        agent: {
            str(item.get("artifact_id"))
            for item in selected
            if item.get("agent") == agent and item.get("artifact_id") in WRITING_DOC_IDS
        }
        for agent in affected_agents
    }
    for agent in affected_agents:
        candidates = [
            item
            for item in artifacts
            if isinstance(item, dict)
            and item.get("agent") == agent
            and item.get("artifact_id") == WRITING_ROUTER_ID
        ]
        paired = any(item.get("router_phase") in {"pre", "post"} for item in candidates)
        if paired and selected_doc_ids[agent] != WRITING_DOC_IDS:
            candidates = [item for item in candidates if item.get("router_phase") == "post"]
        for item in candidates:
            identity = (item.get("key"), item.get("router_phase"))
            existing = {
                (current.get("key"), current.get("router_phase"))
                for current in selected
            }
            if identity in existing:
                continue
            selected.append(item)
            selected_keys.add(item.get("key"))
    return selected


def rollback_target_item(item: dict[str, Any]) -> bool:
    if item.get("managed") is not True:
        return False
    if item.get("applied", True):
        return True
    return item.get("uninstall", {}).get("action") == "unmanage-only"


def expand_runtime_lifecycle_scope(artifacts: list[Any], selected: list[dict[str, Any]]) -> list[dict[str, Any]]:
    selected_keys = {item.get("key") for item in selected}
    selected_skills = {
        item.get("skill")
        for item in selected
        if item.get("artifact_type") != "runtime-file" and isinstance(item.get("skill"), str)
    }
    if not selected_keys and not selected_skills:
        return selected

    remaining_skill_consumers: set[str] = set()
    runtime_skill_records = []
    runtime_runner_records = []
    for item in artifacts:
        if not isinstance(item, dict):
            continue
        skill = item.get("skill")
        if item.get("artifact_type") == "runtime-file":
            if skill == "runtime-runner":
                runtime_runner_records.append(item)
            else:
                runtime_skill_records.append(item)
            continue
        if item.get("key") not in selected_keys and isinstance(skill, str):
            remaining_skill_consumers.add(skill)

    for item in runtime_skill_records:
        skill = item.get("skill")
        if item.get("key") in selected_keys:
            continue
        if skill in selected_skills and skill not in remaining_skill_consumers:
            selected.append(item)
            selected_keys.add(item.get("key"))

    # A hook is recorded under the skill it serves, which is not the skill whose
    # script it runs, so the loop above never reaches it.  Removing a runtime
    # without it leaves the entry in place invoking a path this same scope just
    # deleted, and it fires on every Stop event from then on.  The record names
    # the runtime it depends on; that is what decides.
    removed_runtime_skills = {
        item.get("skill")
        for item in runtime_skill_records
        if item.get("key") in selected_keys and isinstance(item.get("skill"), str)
    }
    if removed_runtime_skills:
        for item in artifacts:
            if not isinstance(item, dict) or item.get("key") in selected_keys:
                continue
            if item.get("runtime_skill") in removed_runtime_skills:
                selected.append(item)
                selected_keys.add(item.get("key"))

    remaining_runtime_skills = [
        item for item in runtime_skill_records
        if item.get("key") not in selected_keys
    ]
    if remaining_runtime_skills:
        return [
            item for item in selected
            if not (item.get("artifact_type") == "runtime-file" and item.get("skill") == "runtime-runner")
        ]
    if not remaining_runtime_skills:
        for item in runtime_runner_records:
            if item.get("key") not in selected_keys:
                selected.append(item)
                selected_keys.add(item.get("key"))
    return selected


def lifecycle_records(state: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        *state.get("artifacts", []),
        *state.get("uninstall_records", []),
    ]


def load_run_actions(root: Path, state: dict[str, Any], run_id: str) -> list[dict[str, Any]]:
    run_id = validate_run_id(run_id)
    known_run_ids = {
        item.get("run_id")
        for item in state.get("runs", [])
        if isinstance(item, dict)
    }
    if run_id not in known_run_ids:
        raise ValueError(f"unknown run id: {run_id}")
    path = run_record_path(root, run_id)
    if not path.exists():
        raise ValueError(f"missing run record for run id: {run_id}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"run record is not valid JSON: {path}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("actions"), list):
        raise ValueError(f"invalid run record: {path}")
    if payload.get("run_id") not in {None, run_id}:
        raise ValueError(f"run record id mismatch: {path}")
    translated = state_for_root(
        {"artifacts": payload["actions"], "runs": [], "uninstall_records": []},
        root,
    )
    return translated["artifacts"]


def lifecycle_record_schema_issue(item: Any) -> str | None:
    if not isinstance(item, dict):
        return "state record is not an object"
    if item.get("managed") is not True:
        return "state record is not marked managed"
    for key in ("key", "artifact", "artifact_type"):
        if not item.get(key):
            return f"state record is missing required field: {key}"
    return None


def plan_uninstall_action(item: dict[str, Any], root: Path | None = None) -> dict[str, Any]:
    action = dict(item)
    schema_issue = lifecycle_record_schema_issue(item)
    if schema_issue:
        action["operation"] = "skip-conflict"
        action["reason"] = schema_issue
        return action
    origin = item.get("uninstall", {})
    path = Path(item["artifact"])
    if root is not None and not path_within(root, path):
        action["operation"] = "skip-conflict"
        action["reason"] = "artifact path outside selected root"
        return action
    action["current_signature"] = artifact_signature(path)
    if item.get("artifact_type") in {"instruction-block", "management-notice"}:
        safety_reason = instruction_file_safety_reason(path)
        if safety_reason is not None:
            action["operation"] = "skip-conflict"
            action["reason"] = safety_reason
            return action
        action["operation"] = plan_block_uninstall(item)
        return action
    origin_action = origin.get("action")
    if origin_action == "unmanage-only":
        action["operation"] = "unmanage-only"
    elif origin_action == "restore-removed":
        # Each conflict carries the reason it was detected for.  Without one the
        # record's own install-time reason is reported instead, describing why
        # the artifact was written rather than why uninstall left it alone.
        if not path.exists() and not path.is_symlink():
            action["operation"] = "restore-removed"
        else:
            action["operation"] = "skip-conflict"
            action["reason"] = "something else now occupies the path to restore"
    elif origin_action == "restore-backup":
        installed = item.get("installed_signature")
        current = artifact_signature(path)
        if not current.get("exists") or signatures_match(current, installed):
            action["operation"] = "restore-backup"
        else:
            action["operation"] = "skip-conflict"
            action["reason"] = "artifact changed since install"
    elif origin_action == "delete-created":
        current = artifact_signature(path)
        if not current.get("exists"):
            action["operation"] = "forget-missing"
        elif signatures_match(current, item.get("installed_signature")):
            action["operation"] = "delete-created"
        else:
            action["operation"] = "skip-conflict"
            action["reason"] = "artifact changed since install"
    elif origin_action == "merge-remove":
        if not path.exists():
            action["operation"] = "forget-missing"
        else:
            try:
                current, _ = load_json_object(path)
            except ValueError:
                action["operation"] = "skip-conflict"
                action["reason"] = "settings file is not valid JSON"
                return action
            if extract_hook_entry(current, origin.get("event"), origin.get("managed_id")) is None:
                action["operation"] = "forget-missing"
            else:
                action["operation"] = "merge-remove"
    elif origin_action == "toml-block-remove":
        from .toml_merge import load_toml_text, managed_block_span

        if not path.exists():
            action["operation"] = "forget-missing"
        else:
            current, _ = load_toml_text(path)
            if managed_block_span(current, origin.get("managed_id")) is None:
                action["operation"] = "forget-missing"
            else:
                action["operation"] = "toml-block-remove"
    elif origin_action == "json-setting-restore":
        if not path.exists():
            action["operation"] = "forget-missing"
        else:
            try:
                current, _ = load_json_object(path)
            except ValueError:
                action["operation"] = "skip-conflict"
                action["reason"] = "settings file is not valid JSON"
                return action
            exists, value = json_path_value(current, list(origin.get("setting_path") or []))
            if not exists:
                action["operation"] = "forget-missing"
            elif value != origin.get("installed_value"):
                action["operation"] = "skip-conflict"
                action["reason"] = "managed setting changed since install"
            else:
                action["operation"] = "json-setting-restore"
    elif origin_action == "json-list-remove":
        operation, reason = json_list_uninstall_operation(item, path)
        action["operation"] = operation
        if reason is not None:
            action["reason"] = reason
    elif origin_action == "forget-missing":
        action["operation"] = "forget-missing"
    else:
        action["operation"] = "skip-conflict"
        action["reason"] = "missing uninstall origin metadata"
    return action


def json_list_uninstall_operation(item: dict[str, Any], path: Path) -> tuple[str, str | None]:
    """Return how to uninstall a list merge, and why when it cannot be done.

    Only strings the record shows this installer added, and that are still in
    the array, are taken out. A symlinked or unreadable file is left alone, as
    the merge refused to write through one.
    """
    if path.is_symlink():
        return "skip-conflict", "settings file is a symlink"
    if not path.exists():
        return "forget-missing", None
    if not path.is_file():
        return "skip-conflict", "settings path is not a regular file"
    try:
        current, _ = load_json_object(path)
    except ValueError:
        return "skip-conflict", "settings file is not valid JSON"
    try:
        removable = owned_strings_to_remove(
            current,
            list(item.get("setting_path") or []),
            owned_string_entries(item),
        )
    except ValueError as exc:
        return "skip-conflict", str(exc)
    if not removable:
        return "forget-missing", None
    return "json-list-remove", None


def json_list_rollback_issue(item: dict[str, Any], state: dict[str, Any] | None = None) -> str | None:
    """Return why a list merge cannot be rolled back, or ``None`` when it can.

    With ``state``, rolling back an older run is refused while the record of a
    later run owns strings that run did not: the rollback would take out only
    the older run's strings and drop the record, leaving the later ones in the
    array with no owner.  Rolling back the later run first avoids that.
    """
    path = Path(item["artifact"])
    if path.is_symlink():
        return "settings file is a symlink"
    if not path.is_file():
        return "settings file is missing"
    for field in ("added_strings", "removed_strings"):
        strings = item.get(field)
        if not isinstance(strings, list) or not all(isinstance(value, str) for value in strings):
            return f"installer state record field `{field}` is not a list of strings"
    try:
        current, _ = load_json_object(path)
        entries = owned_string_entries(item)
        array = json_array_at(current, list(item.get("setting_path") or []))
    except ValueError as exc:
        return str(exc)
    if array is None:
        return "managed settings array is missing"
    latest = next(
        (
            record
            for record in (state or {}).get("artifacts", [])
            if isinstance(record, dict) and record.get("key") == item.get("key")
        ),
        None,
    )
    if latest is not None and latest.get("run_id") != item.get("run_id"):
        owned_here = {entry["value"] for entry in entries if not entry["existed_before"]}
        try:
            later = [
                entry["value"]
                for entry in owned_string_entries(latest)
                if not entry["existed_before"] and not entry["user_removed"] and entry["value"] not in owned_here
            ]
        except ValueError as exc:
            return str(exc)
        if later:
            return (
                f"a later run added owned strings {json.dumps(later)} to this array; "
                "roll that run back first"
            )
    return None


def plan_block_uninstall(item: dict[str, Any]) -> str:
    path = Path(item["artifact"])
    if not path.exists():
        return "forget-missing"
    text = path.read_text(encoding="utf-8", errors="replace")
    issue = managed_block_issue(text, item["skill"])
    if issue == "missing":
        return "forget-missing"
    if issue is not None:
        return "skip-conflict"
    if (
        item.get("uninstall", {}).get("action") == "restore-backup"
        and signatures_match(artifact_signature(path), item.get("installed_signature"))
    ):
        if text.count("<!-- ai-agents-skills:") == 2:
            return "restore-backup"
    current_block = extract_managed_block(text, item["skill"])
    if current_block is None:
        return "forget-missing"
    expected = item.get("managed_block")
    if expected is not None and current_block.strip() != expected.strip():
        return "skip-conflict"
    return "remove-managed-block"


def instruction_file_safety_reason(path: Path) -> str | None:
    if path.is_symlink():
        return "instruction file is symlinked"
    if path.exists() and not path.is_file():
        return "instruction file is not a regular file"
    return None


def apply_uninstall_action(action: dict[str, Any], root: Path | None = None) -> dict[str, Any]:
    result = dict(action)
    operation = action["operation"]
    result["completed"] = False
    if operation == "skip-conflict":
        result["reason"] = result.get("reason", "artifact changed since install")
        return result
    if root is not None and not path_within(root, Path(action["artifact"])):
        result["operation"] = "skip-conflict"
        result["reason"] = "artifact path outside selected root"
        return result
    if (
        operation in {"delete-created", "restore-backup", "restore-removed"}
        and action.get("artifact_type") not in {"instruction-block", "management-notice"}
        and not uninstall_pre_state_unchanged(action)
    ):
        result["operation"] = "skip-conflict"
        result["reason"] = "artifact changed since uninstall planning"
        return result
    if operation in {"unmanage-only", "forget-missing"}:
        result["completed"] = True
        return result
    if operation == "remove-managed-block":
        remove_managed_block_precise(action)
        result["completed"] = True
        return result
    if operation == "delete-created":
        remove_artifact(action, root)
        result["completed"] = True
        return result
    if operation in {"restore-backup", "restore-removed"}:
        backup = action.get("uninstall", {}).get("backup") or action.get("backup")
        if not backup or not Path(backup).exists() and not Path(backup).is_symlink():
            result["operation"] = "skip-conflict"
            result["reason"] = "backup missing"
            return result
        if root is not None and not path_within(state_dir(root) / "backups", Path(backup)):
            result["operation"] = "skip-conflict"
            result["reason"] = "backup path outside installer backup directory"
            return result
        if not backup_integrity_ok(action, Path(backup)):
            result["operation"] = "skip-conflict"
            result["reason"] = "backup signature changed since it was recorded"
            return result
        restore_backup(Path(backup), Path(action["artifact"]))
        result["completed"] = True
        return result
    if operation == "merge-remove":
        _apply_merge_remove(action)
        result["completed"] = True
        return result
    if operation == "toml-block-remove":
        _apply_toml_block_remove(action)
        result["completed"] = True
        return result
    if operation == "json-setting-restore":
        _apply_json_setting_restore(action)
        result["completed"] = True
        return result
    if operation == "json-list-remove":
        _apply_json_list_remove(action)
        result["completed"] = True
        return result
    raise ValueError(f"unknown uninstall operation: {operation}")


def remove_artifact(item: dict[str, Any], root: Path | None = None) -> None:
    path = Path(item["artifact"])
    if item.get("artifact_type") == "skill-file":
        remove_file(path)
        cleanup_recorded_parent_dirs(root, item)
        return
    if item.get("artifact_type") == "skill-support-file":
        remove_file(path)
        cleanup_recorded_parent_dirs(root, item)
        return
    if item.get("artifact_type") == "runtime-file":
        remove_file(path)
        cleanup_recorded_parent_dirs(root, item)
        return
    if item.get("artifact_type") in {"instruction-block", "management-notice"}:
        remove_managed_block(path, item["skill"], delete_if_empty=item.get("created_file", False))
        cleanup_recorded_parent_dirs(root, item)
        return
    if item.get("artifact_type") in {
        "template",
        "instruction-doc",
        "agent-persona",
        "entrypoint-alias",
        "command",
        "tool-shim",
        "plugin",
        "mcp-config",
        "hook-config",
        "settings-file",
        "native-hook-file",
        "native-rules-file",
        "legacy-skill-file",
    }:
        remove_file(path)
        cleanup_recorded_parent_dirs(root, item)
        return
    # Falling off the end would report the artifact removed without touching it.
    raise ValueError(f"no removal handler for artifact type: {item.get('artifact_type')!r}")


def _apply_merge_remove(action: dict[str, Any]) -> None:
    path = Path(action["artifact"])
    origin = action.get("uninstall", {})
    if not path.exists():
        return
    current, _ = load_json_object(path)
    merged, changed = remove_hook_entry(
        current,
        origin.get("event"),
        origin.get("managed_id"),
        origin.get("created_containers"),
    )
    if not changed:
        return
    if merged == {} and (origin.get("created_file") or action.get("delete_settings_file_if_empty")):
        remove_file(path)
        return
    write_text_atomic(path, json.dumps(merged, indent=2, sort_keys=True) + "\n")


def _apply_toml_block_remove(action: dict[str, Any]) -> None:
    from .toml_merge import load_toml_text, remove_managed_block

    path = Path(action["artifact"])
    origin = action.get("uninstall", {})
    if not path.exists():
        return
    current, _ = load_toml_text(path)
    merged, changed = remove_managed_block(current, origin.get("managed_id"))
    if not changed:
        return
    if not merged.strip() and (origin.get("created_file") or action.get("delete_settings_file_if_empty")):
        remove_file(path)
        return
    write_text_atomic(path, merged)


def _apply_json_setting_restore(action: dict[str, Any]) -> None:
    path = Path(action["artifact"])
    origin = action.get("uninstall", {})
    if not path.exists():
        return
    current, _ = load_json_object(path)
    merged, changed = restore_json_value(
        current,
        list(origin.get("setting_path") or []),
        installed_value=origin.get("installed_value"),
        original_exists=bool(origin.get("original_exists")),
        original_value=origin.get("original_value"),
        created_containers=list(origin.get("created_containers") or []),
    )
    if not changed:
        return
    if merged == {} and origin.get("created_file"):
        path.unlink()
        return
    write_text_atomic(path, json.dumps(merged, indent=2, ensure_ascii=False) + "\n")


def _apply_json_list_remove(action: dict[str, Any]) -> None:
    path = Path(action["artifact"])
    origin = action.get("uninstall", {})
    if path.is_symlink():
        raise ValueError(f"refusing to edit symlinked settings file: {path}")
    if not path.exists():
        return
    current, _ = load_json_object(path)
    setting_path = list(action.get("setting_path") or [])
    removable = owned_strings_to_remove(current, setting_path, owned_string_entries(action))
    merged, changed = remove_owned_strings(
        current,
        setting_path,
        removable,
        list(origin.get("created_containers") or []),
    )
    if not changed:
        return
    created = (
        origin.get("created_file")
        or origin.get("inherited_created_file")
        or action.get("delete_settings_file_if_empty")
    )
    if merged == {} and created:
        remove_file(path)
        return
    write_text_atomic(path, json.dumps(merged, indent=2, sort_keys=True) + "\n")


def _apply_json_list_rollback(item: dict[str, Any]) -> None:
    """Undo what one run did to its owned strings, and nothing else.

    The run's own record says which strings it added and which it took out
    because they had left the owned set. Those added are removed again and those
    taken out go back, so the array holds the previous owned set; a string the
    user removed or wrote after the run stays as the user left it.
    """
    path = Path(item["artifact"])
    if path.is_symlink():
        raise ValueError(f"refusing to edit symlinked settings file: {path}")
    if not path.exists():
        return
    current, _ = load_json_object(path)
    setting_path = list(item.get("setting_path") or [])
    merged, removed = remove_owned_strings(
        current,
        setting_path,
        list(item.get("added_strings") or []),
        list(item.get("created_containers") or []),
    )
    restored = merge_owned_strings(merged, setting_path, list(item.get("removed_strings") or []))
    if not removed and not restored.changed:
        return
    if restored.settings == {} and (item.get("created_file") or item.get("delete_settings_file_if_empty")):
        remove_file(path)
        return
    write_text_atomic(path, json.dumps(restored.settings, indent=2, sort_keys=True) + "\n")


def remove_managed_block(path: Path, skill: str, delete_if_empty: bool = False) -> None:
    safety_reason = instruction_file_safety_reason(path)
    if safety_reason is not None:
        raise ValueError(f"refusing to edit instruction file because {safety_reason}: {path}")
    if not path.exists():
        return
    marker = f"ai-agents-skills:{skill}"
    start = f"<!-- {marker}:start -->"
    end = f"<!-- {marker}:end -->"
    text = path.read_text(encoding="utf-8")
    if managed_block_issue(text, skill) is not None:
        return
    before, rest = text.split(start, 1)
    _, after = rest.split(end, 1)
    cleaned = (before.rstrip() + "\n" + after.lstrip()).strip()
    if delete_if_empty and not cleaned:
        path.unlink()
        return
    write_text_atomic(path, cleaned + "\n")


def remove_managed_block_precise(item: dict[str, Any]) -> None:
    path = Path(item["artifact"])
    safety_reason = instruction_file_safety_reason(path)
    if safety_reason is not None:
        raise ValueError(f"refusing to edit instruction file because {safety_reason}: {path}")
    text = path.read_text(encoding="utf-8")
    span = managed_block_span(text, item["skill"])
    if span is None:
        return
    start, end = span
    if end < len(text) and text[end] == "\n":
        end += 1
    cleaned = text[:start] + text[end:]
    if (
        item.get("uninstall", {}).get("action") == "delete-created"
        or item.get("delete_instruction_file_if_empty")
    ) and not cleaned.strip():
        path.unlink()
        return
    write_text_atomic(path, cleaned)


def extract_managed_block(text: str, skill: str) -> str | None:
    span = managed_block_span(text, skill)
    if span is None:
        return None
    start, end = span
    return text[start:end]


def managed_block_span(text: str, skill: str) -> tuple[int, int] | None:
    marker = f"ai-agents-skills:{skill}"
    start_marker = f"<!-- {marker}:start -->"
    end_marker = f"<!-- {marker}:end -->"
    if text.count(start_marker) != 1 or text.count(end_marker) != 1:
        return None
    start = text.find(start_marker)
    if start == -1:
        return None
    end = text.find(end_marker, start)
    if end == -1:
        return None
    return start, end + len(end_marker)


def managed_block_issue(text: str, skill: str) -> str | None:
    marker = f"ai-agents-skills:{skill}"
    start_marker = f"<!-- {marker}:start -->"
    end_marker = f"<!-- {marker}:end -->"
    start_count = text.count(start_marker)
    end_count = text.count(end_marker)
    if start_count == 0 and end_count == 0:
        return "missing"
    if start_count != 1 or end_count != 1:
        return "malformed-or-duplicated"
    if text.find(start_marker) > text.find(end_marker):
        return "malformed-or-duplicated"
    return None


def rollback_artifact(item: dict[str, Any], root: Path | None = None) -> None:
    if item.get("uninstall", {}).get("action") == "unmanage-only":
        return
    path = Path(item["artifact"])
    if item.get("artifact_type") in {"instruction-block", "management-notice"}:
        previous = item.get("previous_state_artifact")
        if (
            item.get("artifact_id") == WRITING_ROUTER_ID
            and item.get("router_phase") == "pre"
            and previous
            and isinstance(previous.get("managed_block"), str)
        ):
            before = path.read_text(encoding="utf-8") if path.exists() else ""
            restored = replace_or_append_block(
                before,
                "writing-instructions",
                previous["managed_block"],
            )
            path.parent.mkdir(parents=True, exist_ok=True)
            write_text_atomic(path, restored)
            return
        if previous and item.get("backup"):
            if not backup_integrity_ok(item, Path(item["backup"])):
                raise ValueError(f"refusing rollback because backup changed since it was recorded: {item['backup']}")
            restore_backup(Path(item["backup"]), path)
        else:
            remove_managed_block_precise(item)
        return
    # Settings files are only partially owned. Roll back the managed region or
    # scalar so unrelated edits made after install survive; the whole-file
    # backup is evidence/recovery material, not the normal rollback mechanism.
    if item.get("artifact_type") == "settings-hook-merge":
        _apply_merge_remove(item)
        _restore_previous_partial_setting(item)
        return
    if item.get("artifact_type") == "settings-compat-merge":
        _apply_toml_block_remove(item)
        _restore_previous_partial_setting(item)
        return
    if item.get("artifact_type") == "settings-value-merge":
        _apply_json_setting_restore(item)
        _restore_previous_partial_setting(item)
        return
    if item.get("artifact_type") == "settings-list-merge":
        _apply_json_list_rollback(item)
        return
    backup = item.get("backup")
    installed_signature = item.get("installed_signature")
    current_signature = artifact_signature(path)
    if installed_signature and current_signature.get("exists") and not signatures_match(current_signature, installed_signature):
        raise ValueError(f"refusing rollback because artifact changed since install: {path}")
    if backup:
        backup_path = Path(backup)
        path.parent.mkdir(parents=True, exist_ok=True)
        if not backup_integrity_ok(item, backup_path):
            raise ValueError(f"refusing rollback because backup changed since it was recorded: {backup}")
        restore_backup(backup_path, path)
        return
    # A merged settings file holds the user's own configuration around the entry
    # this run added, so undoing the run means removing that entry, not deleting
    # the file.  remove_artifact has no case for either type: it would return
    # having done nothing while the caller counted the artifact as restored,
    # leaving a Stop hook pointing at a script this same rollback deleted, or a
    # compat block still disabling the target's own surfaces.
    remove_artifact(item, root)


def _restore_previous_partial_setting(item: dict[str, Any]) -> None:
    """Reinstall the previous managed region when rolling back an update."""
    previous = item.get("previous_state_artifact")
    if not isinstance(previous, dict):
        return
    path = Path(item["artifact"])
    artifact_type = item.get("artifact_type")
    if artifact_type == "settings-hook-merge":
        entry = previous.get("managed_entry")
        event = previous.get("event")
        managed_id = previous.get("managed_id")
        if not isinstance(entry, dict) or not isinstance(event, str) or not isinstance(managed_id, str):
            return
        current, _ = load_json_object(path)
        merged, changed, _ = merge_hook_entry(current, event, entry, managed_id)
        if changed:
            path.parent.mkdir(parents=True, exist_ok=True)
            write_text_atomic(path, json.dumps(merged, indent=2, sort_keys=True) + "\n")
        return
    if artifact_type == "settings-compat-merge":
        from .toml_merge import load_toml_text, merge_managed_block

        body = previous.get("managed_body")
        managed_id = previous.get("managed_id")
        if not isinstance(body, str) or not isinstance(managed_id, str):
            return
        current, _ = load_toml_text(path)
        merged, changed = merge_managed_block(current, managed_id, body)
        if changed:
            path.parent.mkdir(parents=True, exist_ok=True)
            write_text_atomic(path, merged)
        return
    if artifact_type == "settings-value-merge":
        setting_path = previous.get("setting_path")
        if not isinstance(setting_path, list) or not all(isinstance(key, str) for key in setting_path):
            return
        current, _ = load_json_object(path)
        merged, changed, _, _, _ = merge_json_value(
            current,
            setting_path,
            previous.get("setting_value"),
        )
        if changed:
            path.parent.mkdir(parents=True, exist_ok=True)
            write_text_atomic(path, json.dumps(merged, indent=2, ensure_ascii=False) + "\n")


def restore_backup(backup_path: Path, path: Path) -> None:
    temp = materialize_backup_temp(backup_path, path)
    if path.exists() or path.is_symlink():
        previous = unique_sibling(path, "previous")
        path.rename(previous)
        try:
            temp.rename(path)
        except Exception:
            previous.rename(path)
            raise
        remove_any(previous)
        return
    temp.rename(path)


def materialize_backup_temp(backup_path: Path, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = unique_sibling(path, "restore")
    if backup_path.is_symlink():
        os.symlink(os.readlink(backup_path), temp)
    elif backup_path.is_dir():
        copy_tree(backup_path, temp)
    else:
        shutil.copy2(backup_path, temp)
    return temp


def unique_sibling(path: Path, label: str) -> Path:
    for _ in range(100):
        candidate = path.parent / f".{path.name}.{label}.{uuid.uuid4().hex}"
        if not candidate.exists() and not candidate.is_symlink():
            return candidate
    raise FileExistsError(f"could not allocate temporary path near {path}")


def remove_any(path: Path) -> None:
    if path.exists() or path.is_symlink():
        if path.is_dir() and not path.is_symlink():
            remove_tree(path)
        else:
            path.unlink()


def remove_file(path: Path) -> None:
    if path.exists() or path.is_symlink():
        if path.is_dir() and not path.is_symlink():
            raise ValueError(f"refusing to remove directory as managed file: {path}")
        path.unlink()


def remove_tree(path: Path) -> None:
    shutil.rmtree(path)


def copy_tree(source: Path, destination: Path) -> None:
    shutil.copytree(source, destination, symlinks=True)


def cleanup_empty_parents(path: Path, stop_at: Path) -> None:
    current = path
    while current != stop_at.parent and current.exists():
        try:
            current.rmdir()
        except OSError:
            return
        if current == stop_at:
            return
        current = current.parent


def cleanup_recorded_parent_dirs(root: Path | None, item: dict[str, Any]) -> None:
    if root is None:
        return
    cleanup_created_dirs(root, item.get("created_parent_dirs", []))


def cleanup_created_dirs(root: Path, relative_dirs: list[str]) -> None:
    for relative in sorted(relative_dirs, key=lambda value: value.count("/"), reverse=True):
        path = root / relative
        if not normalized_path_within(root, path) or not resolved_path_within(root, path):
            continue
        if not path.exists() or path.is_symlink() or not path.is_dir():
            continue
        try:
            path.rmdir()
        except OSError:
            continue


def path_within(root: Path, path: Path) -> bool:
    return normalized_path_within(root, path) and resolved_path_within(root, path.parent)


def preflight_uninstall_actions(root: Path, actions: list[dict[str, Any]]) -> None:
    for action in actions:
        operation = action.get("operation")
        if operation in {"skip-conflict", "unmanage-only", "forget-missing"}:
            continue
        path = Path(action["artifact"])
        if not path_within(root, path):
            raise ValueError(f"refusing uninstall for artifact outside selected root: {path}")
        openclaw_block = real_openclaw_artifact_block_reason(root, action, path, operation="uninstall")
        if openclaw_block is not None:
            raise ValueError(openclaw_block)
        if action.get("artifact_type") in {"instruction-block", "management-notice"}:
            safety_reason = instruction_file_safety_reason(path)
            if safety_reason is not None:
                raise ValueError(f"refusing uninstall because {safety_reason}: {path}")
        if operation in {"restore-backup", "restore-removed"}:
            backup = action.get("uninstall", {}).get("backup") or action.get("backup")
            if not backup:
                raise ValueError(f"refusing uninstall because backup is missing: {path}")
            backup_path = Path(backup)
            if not path_within(state_dir(root) / "backups", backup_path):
                raise ValueError(f"refusing uninstall because backup is outside installer state: {backup}")
            if not backup_path.exists() and not backup_path.is_symlink():
                raise ValueError(f"refusing uninstall because backup is missing: {backup}")


def instruction_file_was_created_by_installer(item: dict[str, Any]) -> bool:
    """Say whether this block's record shows the installer made the file it sits in.

    ``created_file`` is measured when the block is written, so a re-apply sees the
    file already there and records ``False`` for a file the installer did create.
    The uninstall origin is the durable half of the same fact: it is carried
    forward from the previous record on every re-apply, which is why removing a
    lone block already deletes the file it created.
    """
    return bool(item.get("created_file")) or item.get("uninstall", {}).get("action") == "delete-created"


def mark_created_instruction_file_groups(actions: list[dict[str, Any]]) -> None:
    """Share one file's created-by-installer fact across every block written into it.

    Only the first block written to a file records having created it, so the
    others must be told, or removing them leaves an installer-made file behind
    holding nothing.  Marking the whole group is what makes the last removal
    delete it whichever block that turns out to be.
    """
    grouped: dict[str, list[dict[str, Any]]] = {}
    for action in actions:
        if action.get("artifact_type") in {"instruction-block", "management-notice"}:
            grouped.setdefault(action["artifact"], []).append(action)
    for group in grouped.values():
        if any(instruction_file_was_created_by_installer(item) for item in group):
            for item in group:
                item["delete_instruction_file_if_empty"] = True


# Merges that can share one settings file: Claude's settings.json takes the
# autoloop Stop hook and the scope-consent ask strings, and Grok's config.toml
# takes the [compat.claude] block and the scope-consent block.
SHARED_SETTINGS_MERGE_TYPES = frozenset({
    "settings-hook-merge",
    "settings-list-merge",
    "settings-compat-merge",
})


def mark_created_settings_file_groups(records: list[dict[str, Any]]) -> None:
    """Share one settings file's created-by-installer fact across every merge into it.

    Each merge records only whether its own first write created the file, and
    the merges are removed one at a time.  When the one that created the file
    is removed first, the last removal finds the file empty without knowing the
    installer made it, and leaves the empty file behind.  Marking the whole
    group lets whichever removal empties the file delete it.  A file is marked
    when it holds a scope-consent merge or more than one merge: either makes the
    settings file shared, and the records of a file with a single other merge
    are left as they were.

    The same holds for the ``hooks`` object: only the first hook merge into a
    file records that it created that object, and the hook records are removed
    in the order they were applied.  So the fact is shared across every hook
    record of the file, and the removal that leaves the object empty deletes it.
    """
    grouped: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        if (
            isinstance(record, dict)
            and record.get("artifact_type") in SHARED_SETTINGS_MERGE_TYPES
            and isinstance(record.get("artifact"), str)
        ):
            key = os.path.normcase(os.path.abspath(record["artifact"]))
            grouped.setdefault(key, []).append(record)
    for group in grouped.values():
        hook_records = [item for item in group if item.get("artifact_type") == "settings-hook-merge"]
        if any(hook_record_created_hooks_object(item) for item in hook_records):
            for item in hook_records:
                origin = item.get("uninstall")
                if isinstance(origin, dict):
                    created = origin.get("created_containers")
                    created = dict(created) if isinstance(created, dict) else {}
                    created["hooks"] = True
                    origin["created_containers"] = created
        shared = len(group) > 1 or any(item.get("skill") == SCOPE_CONSENT_SKILL for item in group)
        if not shared:
            continue
        if any(settings_file_was_created_by_installer(item) for item in group):
            for item in group:
                item["delete_settings_file_if_empty"] = True


def hook_record_created_hooks_object(record: dict[str, Any]) -> bool:
    origin = record.get("uninstall")
    created = origin.get("created_containers") if isinstance(origin, dict) else None
    return isinstance(created, dict) and created.get("hooks") is True


def settings_file_was_created_by_installer(record: dict[str, Any]) -> bool:
    origin = record.get("uninstall")
    return record.get("delete_settings_file_if_empty") is True or (
        isinstance(origin, dict) and origin.get("created_file") is True
    )


def preflight_rollback_targets(root: Path, state: dict[str, Any], targets: list[dict[str, Any]]) -> None:
    block_groups: dict[str, list[dict[str, Any]]] = {}
    for item in targets:
        schema_issue = lifecycle_record_schema_issue(item)
        if schema_issue:
            raise ValueError(f"refusing rollback for invalid state record: {schema_issue}")
        path = Path(item["artifact"])
        if not path_within(root, path):
            raise ValueError(f"refusing rollback for artifact outside selected root: {path}")
        openclaw_block = real_openclaw_artifact_block_reason(root, item, path, operation="rollback")
        if openclaw_block is not None:
            raise ValueError(openclaw_block)
        if item.get("uninstall", {}).get("action") == "unmanage-only":
            continue
        if item.get("artifact_type") == "settings-list-merge":
            issue = json_list_rollback_issue(item, state)
            if issue is not None:
                raise ValueError(f"refusing rollback because {issue}: {path}")
            continue
        if item.get("artifact_type") in {
            "settings-hook-merge",
            "settings-compat-merge",
            "settings-value-merge",
        }:
            planned = plan_uninstall_action(item, root)
            if planned.get("operation") in {"skip-conflict", "forget-missing"}:
                raise ValueError(
                    f"refusing rollback because managed settings region changed or is missing: {path}"
                )
            continue
        backup = item.get("backup")
        if backup and not path_within(state_dir(root) / "backups", Path(backup)):
            raise ValueError(f"refusing rollback because backup is outside installer state: {backup}")
        if backup and not Path(backup).exists() and not Path(backup).is_symlink():
            raise ValueError(f"refusing rollback because backup is missing: {backup}")
        if backup and not backup_integrity_ok(item, Path(backup)):
            raise ValueError(f"refusing rollback because backup changed since it was recorded: {backup}")
        if item.get("artifact_type") in {"instruction-block", "management-notice"}:
            block_groups.setdefault(item["artifact"], []).append(item)
            continue
        installed_signature = item.get("installed_signature")
        current_signature = artifact_signature(path)
        if installed_signature and current_signature.get("exists") and not signatures_match(current_signature, installed_signature):
            raise ValueError(f"refusing rollback because artifact changed since install: {path}")
    for path_text, group in block_groups.items():
        path = Path(path_text)
        safety_reason = instruction_file_safety_reason(path)
        if safety_reason is not None:
            raise ValueError(f"refusing rollback because {safety_reason}: {path}")
        if not path.exists():
            raise ValueError(f"refusing rollback because instruction file is missing: {path}")
        text = path.read_text(encoding="utf-8", errors="replace")
        for item in group:
            issue = managed_block_issue(text, item["skill"])
            if issue == "missing":
                raise ValueError(f"refusing rollback because managed block is missing: {path}")
            if issue is not None:
                raise ValueError(f"refusing rollback because managed block is malformed or duplicated: {path}")
            current_block = extract_managed_block(text, item["skill"])
            expected_block = item.get("managed_block")
            if current_block is None:
                raise ValueError(f"refusing rollback because managed block is missing: {path}")
            if expected_block is not None and current_block.strip() != expected_block.strip():
                raise ValueError(f"refusing rollback because managed block changed since install: {path}")
        known_skills = [
            item["skill"]
            for item in state.get("artifacts", [])
            if item.get("artifact") == path_text
            and item.get("artifact_type") in {"instruction-block", "management-notice"}
        ]
        writing_router_pair = sum(
            1
            for item in group
            if item.get("artifact_id") == WRITING_ROUTER_ID
            and item.get("router_phase") in {"pre", "post"}
        ) >= 2
        if (
            any(item.get("created_file") for item in group)
            and not writing_router_pair
            and strip_managed_blocks(text, known_skills).strip()
        ):
            raise ValueError(f"refusing rollback because instruction file changed since install: {path}")


def real_openclaw_artifact_blocked(root: Path, item: dict[str, Any], path: Path) -> bool:
    return real_openclaw_artifact_block_reason(root, item, path, operation="apply") is not None


def real_openclaw_artifact_block_reason(
    root: Path,
    item: dict[str, Any],
    path: Path,
    *,
    operation: str,
) -> str | None:
    return real_openclaw_path_block_reason(root, path, operation=operation, agent=str(item.get("agent")))


def backup_integrity_ok(item: dict[str, Any], backup_path: Path) -> bool:
    expected = item.get("uninstall", {}).get("original_signature") or item.get("previous_signature")
    if expected is None:
        return True
    return signatures_match(artifact_signature(backup_path), expected)


def uninstall_pre_state_unchanged(action: dict[str, Any]) -> bool:
    planned = action.get("current_signature")
    if planned is None:
        return True
    return signatures_match(artifact_signature(Path(action["artifact"])), planned)


def strip_managed_blocks(text: str, skills: list[str]) -> str:
    spans = [managed_block_span(text, skill) for skill in skills]
    existing_spans = sorted((span for span in spans if span is not None), reverse=True)
    stripped = text
    for start, end in existing_spans:
        if end < len(stripped) and stripped[end] == "\n":
            end += 1
        stripped = stripped[:start] + stripped[end:]
    return stripped
