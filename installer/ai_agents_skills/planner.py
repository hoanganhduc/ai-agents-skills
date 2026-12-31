from __future__ import annotations

import functools
import importlib.util
import json
import os
import shlex
import sys
from pathlib import Path
from typing import Any, Callable

from .agents import (
    AgentTarget,
    agent_home_statuses,
    agent_supports_manifest_entry,
    antigravity_legacy_plugin_dir,
    antigravity_plugin_root,
)
from .capabilities import codewhale_skills_dir_issue, effective_install_mode_with_evidence
from .discovery import current_platform
from .manifest import REPO_ROOT
from .managed_permissions import managed_boundary_block_reason, plan_managed_parent_chain
from .openclaw_target_gate import openclaw_target_block_reason
from .openclaw_target_paths import path_leak_block_reason
from .render import (
    MANAGED_MARKER,
    SCOPE_CONSENT_SKILL,
    block_id,
    canonical_skill_dir,
    canonical_skill_path,
    render_artifact_content,
    render_instruction_block,
    render_management_notice,
    render_reference_skill_md,
    render_skill_md,
    render_support_file,
)
from .runtime import RUNTIME_SOURCE_ROOT, build_runtime_actions
from .state import artifact_signature, load_state, sha256_file, sha256_text, signatures_match


WRITING_SCHEMA = REPO_ROOT / "canonical" / "schemas" / "writing-style" / "project-settings.schema.json"
WRITING_DOCS = (
    "writing-style-settings",
    "math-manuscript-style",
    "graph-combinatorics-style",
    "mathscinet-zbmath-review-style",
)

WRITING_ROUTER_TARGETS = frozenset(
    {
        "codex",
        "claude",
        "deepseek",
        "opencode",
        "antigravity",
        "kimi",
        "chatgpt-local-coder",
    }
)

# Keep this inventory explicit and test it against canonical consumers.  A
# writing-document-only upgrade may refresh an already managed consumer, but it
# must never install a consumer that was not already present.
WRITING_CONSUMER_SKILLS = (
    "agent-group-discuss",
    "annotated-review",
    "autonomous-research-loop",
    "deep-research-workflow",
    "draft-writing",
    "paper-review",
    "prose",
    "research-briefing",
    "research-digest-wrapper",
    "research-report-reviewer",
    "research-verification-gate",
    "rss-news-digest",
    "source-grounded-decisions",
    "source-research",
    "submission-venue-selector",
)

RETIRED_WRITING_DOC = "claim-preserving-writing"

# Copilot and CodeWhale receive no per-skill instruction block except the
# scope-consent contract, which has to be in context in every session.  Copilot
# CLI loads ~/.copilot/copilot-instructions.md as personal instructions in every
# session.  CodeWhale loads one global AGENTS.md, the first of
# ~/.codewhale/AGENTS.md, ~/.agents/AGENTS.md and ~/.deepseek/AGENTS.md that
# loads; codewhale-tui 0.9.12 skips a missing, empty or whitespace-only file and
# a symlink.  Writing the block into a ~/.codewhale/AGENTS.md that CodeWhale
# skips would make that file load and hide the other two, so the block is
# written there only when CodeWhale already loads that file.
SCOPE_CONSENT_ONLY_TARGETS = frozenset({"copilot", "codewhale"})
CODEWHALE_SCOPE_CONSENT_SKIP_REASON = (
    "~/.codewhale/AGENTS.md is missing, empty or a symlink, which CodeWhale skips: "
    "it loads only the first of ~/.codewhale/AGENTS.md, ~/.agents/AGENTS.md "
    "and ~/.deepseek/AGENTS.md that loads, so writing the block there would hide the other two"
)
# Preflight refuses to read or replace a symlinked instruction file, and that
# stops the whole install.  When ~/.copilot/copilot-instructions.md is a
# symlink, the plan therefore declares the block excluded and leaves the file
# alone; on CodeWhale the reason above already covers a symlink.
COPILOT_SCOPE_CONSENT_SKIP_REASON = (
    "~/.copilot/copilot-instructions.md is a symlink, which the installer does not read or replace"
)
# The runtime of the scope-consent-runtime skill renders the host ask rules for
# the seven action groups; the planner writes exactly what it renders.  It is
# read from the source tree, so the rules depend only on the scope-consent skill
# being selected, not on the runtime skill.  The Codex rules file is owned
# whole, like the Grok hook file; the data-folder variables are the ones the
# runtime's own commands use to find the user's local list.
SCOPE_CONSENT_RUNTIME_SOURCE = (
    RUNTIME_SOURCE_ROOT / "skills" / "scope-consent-runtime" / "scope_consent_runtime.py"
)
SCOPE_CONSENT_RULES_FILE_TYPE = "native-rules-file"
SCOPE_CONSENT_DATA_HOME_VARIABLES = ("XDG_DATA_HOME", "LOCALAPPDATA")
# Expected skips of a rule action, accepted by the complete-install check like
# the scope-consent block exclusions above: a settings or config file the user
# keeps as a symlink, and a TOML file whose own permission table the managed
# block would collide with.  The user-table reasons are the runtime's.
SCOPE_CONSENT_RULES_SYMLINK_EXCLUSION = "scope-consent-rules-symlink"
SCOPE_CONSENT_RULES_USER_TABLE_EXCLUSION = "scope-consent-rules-user-table"
SCOPE_CONSENT_SYMLINK_REASONS = {
    "json-ask": "settings file is a symlink",
    "toml-block": "config file is a symlink",
}
SCOPE_CONSENT_SCAFFOLD_RETIRE_REASON = (
    "the scope-consent permissions.ask strings own this settings file now; the whole-file "
    "scaffold record is retired and the file is left as it is"
)
SCOPE_CONSENT_BLOCK_EDITED_REASON = (
    "the managed scope-consent rules block was edited since install, so it is left as it is; "
    "restore the block or delete it, and the next install writes it again"
)


def build_plan(
    root: Path,
    manifests: dict[str, Any],
    skills: list[str],
    agents: list[AgentTarget],
    adopt: bool = False,
    backup_replace: bool = False,
    migrate: bool = False,
    artifacts: list[tuple[str, str]] | None = None,
    install_mode: str = "auto",
    runtime_profile: str = "auto",
    runtime_root: Path | None = None,
    platform: str | None = None,
    requested_agents: list[str] | None = None,
) -> dict[str, Any]:
    actions: list[dict[str, Any]] = []
    skipped_agents = []
    skill_specs = manifests["skills"]["skills"]
    state = load_state(root)
    requested_skills = list(skills)
    requested_skill_set = set(requested_skills)
    writing_bundle_selected = writing_document_ids().issubset(set(artifacts or []))
    auto_refresh_skills = set(WRITING_CONSUMER_SKILLS) if writing_bundle_selected else set()
    skills = list(dict.fromkeys([*requested_skills, *sorted(auto_refresh_skills)]))
    agents, blocked_agents = plannable_agents(root, agents)
    skipped_agents.extend(blocked_agents)
    detected_agent_names = {agent.name for agent in agents}
    skipped_agent_names = {item["agent"] for item in skipped_agents}
    for status in agent_home_statuses(root, requested_agents, platform=platform):
        if status["agent"] not in detected_agent_names and status["agent"] not in skipped_agent_names:
            skipped_agents.append({"agent": status["agent"], "reason": status["reason"]})
            skipped_agent_names.add(str(status["agent"]))

    skill_actions: dict[tuple[str, str], dict[str, Any]] = {}
    artifact_paths = planned_artifact_paths(agents, artifacts, manifests)
    for skill in skills:
        spec = skill_specs[skill]
        for agent in agents:
            if not skill_supported_by_agent(spec, agent):
                continue
            skill_file = agent.skill_file_for(skill)
            previous_skill_state = managed_state_artifact_for(
                state,
                agent=agent.name,
                path=skill_file,
                artifact_type="skill-file",
            )
            if (
                skill in auto_refresh_skills
                and skill not in requested_skill_set
                and previous_skill_state is None
            ):
                continue
            source_path = canonical_skill_path(skill)
            source = source_path if source_path.exists() else None
            block_reason = target_skill_block_reason(root, agent, skill, manifests, install_mode)
            if block_reason is not None:
                file_action = blocked_file_action(
                    agent=agent.name,
                    skill=skill,
                    path=skill_file,
                    artifact_type="skill-file",
                    reason=block_reason,
                    install_mode="copy",
                    source_path=source,
                )
                actions.append(file_action)
                skill_actions[(agent.name, skill)] = file_action
                continue
            action_install_mode, mode_reason, capability_evidence = effective_install_mode(
                agent.name,
                install_mode,
                source_path,
            )
            content = skill_content_for_mode(
                skill,
                spec,
                agent.name,
                action_install_mode,
                source_path,
                antigravity_note_dirs(root, agent),
                root,
            )
            fallback_content = (
                render_reference_skill_md(
                    skill,
                    spec,
                    agent.name,
                    source_path,
                    antigravity_note_dirs(root, agent),
                    home_root=root,
                )
                if action_install_mode == "symlink" and source_path.exists()
                else None
            )
            skill_backup_replace = backup_replace if skill in requested_skill_set else False
            file_action = classify_file_action(
                agent=agent.name,
                skill=skill,
                path=skill_file,
                content=content,
                artifact_type="skill-file",
                adopt=adopt,
                backup_replace=skill_backup_replace,
                legacy_path=find_legacy_skill(
                    agent, skill, manifests, artifact_paths.get(agent.name, frozenset())
                ),
                migrate=migrate,
                install_mode=action_install_mode,
                mode_reason=mode_reason,
                capability_evidence=capability_evidence,
                source_path=source,
                fallback_content=fallback_content,
                previous_state_artifact=previous_skill_state,
                preserve_managed_drift=(
                    skill in auto_refresh_skills and skill not in requested_skill_set
                ),
            )
            block_openclaw_conflict_mode(root, agent.name, file_action)
            actions.append(file_action)
            skill_actions[(agent.name, skill)] = file_action
            if skill_action_is_active(file_action):
                if file_action["install_mode"] == "reference":
                    actions.extend(obsolete_support_file_actions(state, agent.name, skill))
                actions.extend(
                    support_file_actions(
                        agent=agent,
                        skill=skill,
                        adopt=adopt,
                        backup_replace=skill_backup_replace,
                        install_mode=file_action["install_mode"],
                        manifests=manifests,
                        platform=platform,
                        state=state,
                        preserve_managed_drift=(
                            skill in auto_refresh_skills and skill not in requested_skill_set
                        ),
                    )
                )
            if instruction_block_planned(agent, skill):
                block_exclusion = scope_consent_block_exclusion(agent, skill)
                if block_exclusion is not None:
                    actions.append(block_exclusion)
                else:
                    block = render_instruction_block(skill, spec)
                    actions.append(
                        classify_instruction_block(
                            agent,
                            skill,
                            block,
                            file_action,
                            previous_state_artifact=managed_state_skill_block_for(
                                state,
                                agent=agent.name,
                                path=agent.instructions_file,
                                skill=skill,
                            ),
                            preserve_managed_drift=(
                                skill in auto_refresh_skills and skill not in requested_skill_set
                            ),
                        )
                    )
            if migrate and skill_action_is_active(file_action) and file_action.get("legacy_path"):
                actions.append(
                    legacy_removal_action(
                        agent=agent,
                        skill=skill,
                        legacy_path=Path(file_action["legacy_path"]),
                        canonical_path=skill_file,
                    )
                )
    for artifact_type, name in artifacts or []:
        spec = manifests["artifacts"]["artifacts"][artifact_type][name]
        for agent in agents:
            if not artifact_supported_by_agent(artifact_type, spec, agent):
                continue
            action = artifact_action(
                root=root,
                agent=agent,
                artifact_type=artifact_type,
                name=name,
                spec=spec,
                skill_specs=skill_specs,
                skill_actions=skill_actions,
                adopt=adopt,
                backup_replace=backup_replace,
                state=state,
            )
            # A skipped or adopted policy keeps its own content and dependencies.
            if (
                action.get("artifact_id") == "instruction-doc:writing-style-settings"
                and action["operation"] in {"create", "update", "noop", "backup-replace"}
            ):
                schema = writing_schema_action(action, state, backup_replace)
                if schema["operation"] == "skip":
                    action.update(
                        operation="skip", classification="blocked",
                        reason="project settings schema unavailable at " + schema["path"],
                    )
                actions.append(schema)
            actions.append(action)
    router_actions = writing_router_actions(root, manifests, agents, actions, state)
    actions = [
        *[action for action in router_actions if action.get("router_phase") == "pre"],
        *actions,
        *[action for action in router_actions if action.get("router_phase") != "pre"],
    ]
    writing_only_upgrade = bool(artifacts) and not requested_skills and set(artifacts or []).issubset(
        writing_document_ids()
    )
    # Before the Antigravity scaffold, which yields settings.json to the
    # permissions.ask merge planned here.
    actions.extend(
        scope_consent_rule_actions(root, agents, skill_actions, state, platform, adopt, backup_replace)
    )
    if not writing_only_upgrade:
        actions.extend(antigravity_native_scaffold_actions(agents, actions, adopt, backup_replace, state))
    if migrate:
        actions.extend(antigravity_legacy_plugin_actions(root, agents, actions, state))
    actions.extend(
        # The same skill list the runtime install is planned from: the hook's only
        # job is to invoke a runtime script, so writing it for a skill whose files
        # this run is not installing leaves every Stop event running a command
        # against a path that does not exist.
        autoloop_stop_hook_actions(
            root,
            manifests,
            runtime_enabled_skills(requested_skills, skill_actions),
            agents,
            runtime_profile,
            runtime_root,
            platform,
            adopt,
            backup_replace,
        )
    )
    # The runtime can be shared, but Claude's settings belong to that target alone.
    if skill_action_is_active(skill_actions.get(("claude", WRITING_GATE_RUNTIME_SKILL), {})):
        actions.extend(
            writing_gate_hook_actions(
                root,
                manifests,
                runtime_enabled_skills(requested_skills, skill_actions),
                agents,
                runtime_profile,
                runtime_root,
                platform,
            )
        )
    if not writing_only_upgrade:
        actions.extend(grok_native_config_actions(agents, actions))
    actions.extend(
        build_runtime_actions(
            root=root,
            manifests=manifests,
            selected_skills=runtime_enabled_skills(requested_skills, skill_actions),
            agents=agents,
            runtime_profile=runtime_profile,
            runtime_root=runtime_root,
            platform=platform,
            backup_replace=backup_replace,
            state=state,
        )
    )
    if not writing_only_upgrade:
        # Runtime creates and records shared parents (notably AppData) with
        # the modes attested by the plan before settings create their branch.
        actions.extend(target_isolation_config_actions(root, agents, actions, platform))
    actions.extend(retired_writing_document_actions(root, manifests, agents, actions, state))
    for action in actions:
        planned_modes = plan_managed_parent_chain(root, action)
        if planned_modes:
            action["planned_parent_mode_changes"] = planned_modes
    return {
        "actions": actions,
        "skipped_agents": skipped_agents,
        "root": str(root),
        "platform": current_platform(platform),
    }


def plannable_agents(root: Path, agents: list[AgentTarget]) -> tuple[list[AgentTarget], list[dict[str, str]]]:
    plannable = []
    skipped = []
    for agent in agents:
        reason = target_plan_block_reason(root, agent)
        if reason is None:
            plannable.append(agent)
        else:
            skipped.append({"agent": agent.name, "reason": reason})
    return plannable, skipped


def target_plan_block_reason(root: Path, agent: AgentTarget) -> str | None:
    if agent.name == "openclaw":
        reason = openclaw_target_block_reason(root, operation="plan", agent=agent.name)
        if reason is not None:
            return reason
    return managed_boundary_block_reason(root, agent)


def skill_supported_by_agent(spec: dict[str, Any], agent: AgentTarget) -> bool:
    return agent_supports_manifest_entry(agent.name, spec["supported_agents"])


def instruction_block_planned(agent: AgentTarget, skill: str) -> bool:
    """Say whether ``skill`` gets its managed instruction block on ``agent``."""
    if agent.instruction_blocks_enabled:
        return True
    return skill == SCOPE_CONSENT_SKILL and agent.name in SCOPE_CONSENT_ONLY_TARGETS


def codewhale_loads_instructions_file(path: Path) -> bool:
    """Say whether CodeWhale loads ``path`` as its global ``AGENTS.md``.

    codewhale-tui 0.9.12 skips a missing, empty or whitespace-only file and a
    symlink, and tries the next candidate.
    """
    if path.is_symlink() or not path.is_file():
        return False
    return bool(path.read_text(encoding="utf-8", errors="replace").strip())


def scope_consent_block_exclusion(agent: AgentTarget, skill: str) -> dict[str, Any] | None:
    """Return the declared exclusion for a scope-consent block left unwritten, if any.

    The block is excluded, and the instruction file is left as it is, when
    CodeWhale does not load ``~/.codewhale/AGENTS.md`` or when Copilot's
    instruction file is a symlink.  ``cli.declared_install_exclusion`` accepts
    the action only with the agent, skill, path and reason planned here.
    """
    if skill != SCOPE_CONSENT_SKILL:
        return None
    path = agent.instructions_file
    if agent.name == "codewhale" and not codewhale_loads_instructions_file(path):
        reason = CODEWHALE_SCOPE_CONSENT_SKIP_REASON
        exclusion_code = "codewhale-instructions-file-not-loaded"
    elif agent.name == "copilot" and path.is_symlink():
        reason = COPILOT_SCOPE_CONSENT_SKIP_REASON
        exclusion_code = "copilot-instructions-file-symlink"
    else:
        return None
    return blocked_file_action(
        agent=agent.name,
        skill=skill,
        path=path,
        artifact_type="instruction-block",
        reason=reason,
        declared_exclusion=True,
        exclusion_code=exclusion_code,
    )


def artifact_supported_by_agent(artifact_type: str, spec: dict[str, Any], agent: AgentTarget) -> bool:
    if agent.name == "openclaw":
        return False
    if agent.name == "copilot" and artifact_type != "agent-persona":
        return False
    # No management notice for CodeWhale: writing one into a ~/.codewhale/AGENTS.md
    # that CodeWhale skips would make that file load and hide ~/.agents/AGENTS.md
    # and ~/.deepseek/AGENTS.md.
    if agent.name == "codewhale" and artifact_type == "management-notice":
        return False
    # Kimi has no commands/ or discrete hooks/ loader surfaces; do not fall back
    # to skills_dir and create stray files via adapter inheritance.
    if agent.name == "kimi" and artifact_type in {"entrypoint-alias", "native-hook-file", "command"}:
        return False
    return agent_supports_manifest_entry(agent.name, spec["supported_agents"])


def antigravity_native_scaffold_actions(
    agents: list[AgentTarget],
    actions: list[dict[str, Any]],
    adopt: bool,
    backup_replace: bool,
    state: dict[str, Any],
) -> list[dict[str, Any]]:
    antigravity_agents = [agent for agent in agents if agent.name == "antigravity"]
    if not antigravity_agents:
        return []
    active_antigravity_actions = [
        action for action in actions
        if action.get("agent") == "antigravity" and skill_action_is_active(action)
    ]
    if not active_antigravity_actions:
        return []
    agent = antigravity_agents[0]
    plugin_dir = agent.target_dir_for("plugin")
    scaffold_specs = [
        (
            plugin_dir / "plugin.json",
            "plugin",
            "plugin:ai-agents-skills",
            "ai-agents-skills",
            {
                "name": "ai-agents-skills",
                "version": "0.1.1",
                "description": "Managed ai-agents-skills plugin payload for Antigravity CLI.",
                "author": "ai-agents-skills",
                "components": ["skills", "agents", "rules", "templates", "tools", "mcp", "hooks"],
            },
        ),
        (
            plugin_dir / "mcp_config.json",
            "mcp-config",
            "mcp-config:ai-agents-skills",
            "ai-agents-skills",
            {"mcpServers": {}},
        ),
        (
            plugin_dir / "hooks.json",
            "hook-config",
            "hook-config:ai-agents-skills",
            "ai-agents-skills",
            {},
        ),
        (
            agent.home / "settings.json",
            "settings-file",
            "settings-file:antigravity",
            "antigravity",
            {},
        ),
    ]
    scaffold_actions = []
    for path, artifact_type, artifact_id, artifact_name, data in scaffold_specs:
        if artifact_type == "settings-file":
            if settings_list_merge_owns(actions, state, agent.name, path):
                # The scope-consent merge owns its permissions.ask strings in
                # this file. A whole-file scaffold record beside it would fail
                # verify after every merge, and the empty scaffold the plan
                # would create first is the file the merge writes anyway.  A
                # scaffold record an earlier run left is retired.
                retirement = antigravity_settings_scaffold_retirement(actions, state, agent, path, artifact_id)
                if retirement is not None:
                    scaffold_actions.append(retirement)
                continue
            action = antigravity_settings_file_action(agent, path, artifact_id, artifact_name, data)
            scaffold_actions.append(action)
            continue
        action = classify_file_action(
            agent=agent.name,
            skill="repo-management",
            path=path,
            content=json.dumps(data, indent=2, sort_keys=True) + "\n",
            artifact_type=artifact_type,
            adopt=adopt,
            backup_replace=backup_replace,
        )
        action["artifact_id"] = artifact_id
        action["artifact_name"] = artifact_name
        scaffold_actions.append(action)
    return scaffold_actions


def antigravity_settings_scaffold_retirement(
    actions: list[dict[str, Any]],
    state: dict[str, Any],
    agent: AgentTarget,
    path: Path,
    artifact_id: str,
) -> dict[str, Any] | None:
    """Plan dropping the whole-file scaffold record of a settings file the merge owns.

    An install made before the scope-consent merge, or before scope-consent
    joined the selection, recorded ``settings.json`` as a whole-file scaffold.
    Once the merge writes ``permissions.ask`` that record no longer matches the
    file, so verify would fail and uninstall would leave it behind.  Only the
    record goes, the file stays as it is, and a rollback of the run brings the
    record back.  It is kept while no merge records ownership of the file: when
    this plan skips the merge and no earlier merge record exists.
    """
    previous = managed_state_artifact_for(
        state,
        agent=agent.name,
        path=path,
        artifact_type="settings-file",
        artifact_id=artifact_id,
    )
    if previous is None:
        return None
    target = os.path.normcase(os.path.abspath(path))
    merging = any(
        action.get("kind") == "json-list-merge"
        and action.get("agent") == agent.name
        and action.get("operation") != "skip"
        and isinstance(action.get("path"), str)
        and os.path.normcase(os.path.abspath(action["path"])) == target
        for action in actions
    )
    recorded = managed_state_artifact_for(
        state,
        agent=agent.name,
        path=path,
        artifact_type="settings-list-merge",
    )
    if not merging and recorded is None:
        return None
    return {
        "kind": "managed-file-remove",
        "agent": agent.name,
        "skill": previous.get("skill", "repo-management"),
        "path": str(path),
        "classification": "managed",
        "operation": "retire-record",
        "artifact_type": "settings-file",
        "artifact_id": artifact_id,
        "artifact_name": previous.get("artifact_name"),
        "current_signature": artifact_signature(path),
        "reason": SCOPE_CONSENT_SCAFFOLD_RETIRE_REASON,
    }


def antigravity_settings_file_action(
    agent: AgentTarget,
    path: Path,
    artifact_id: str,
    artifact_name: str,
    data: dict[str, Any],
) -> dict[str, Any]:
    content = json.dumps(data, indent=2, sort_keys=True) + "\n"
    action: dict[str, Any] = {
        "kind": "file",
        "agent": agent.name,
        "skill": "repo-management",
        "path": str(path),
        "content": content,
        "expected_hash": sha256_text(content),
        "current_hash": sha256_file(path) if path.exists() else None,
        "classification": "missing",
        "operation": "create",
        "artifact_type": "settings-file",
        "install_mode": "copy",
        "mode_reason": None,
        "capability_evidence": None,
        "current_signature": artifact_signature(path),
        "artifact_id": artifact_id,
        "artifact_name": artifact_name,
    }
    if not path.exists() and not path.is_symlink():
        return action
    if path.is_symlink():
        action["classification"] = "conflict"
        action["operation"] = "skip"
        action["reason"] = "Antigravity settings file is a symlink"
        return action
    if path.is_dir():
        action["classification"] = "conflict"
        action["operation"] = "skip"
        action["reason"] = "Antigravity settings file is a directory"
        return action
    if not path.is_file():
        action["classification"] = "conflict"
        action["operation"] = "skip"
        action["reason"] = "Antigravity settings path is not a regular file"
        return action
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        action["classification"] = "conflict"
        action["operation"] = "skip"
        action["reason"] = "existing Antigravity settings file is not valid JSON"
        return action
    if not isinstance(parsed, dict):
        action["classification"] = "conflict"
        action["operation"] = "skip"
        action["reason"] = "existing Antigravity settings file is not a JSON object"
        return action
    action["classification"] = "managed"
    action["operation"] = "noop"
    action["reason"] = "existing Antigravity settings JSON preserved"
    return action


def antigravity_legacy_plugin_actions(
    root: Path,
    agents: list[AgentTarget],
    actions: list[dict[str, Any]],
    state: dict[str, Any],
) -> list[dict[str, Any]]:
    """Remove what earlier runs wrote to the pre-migration plugin directory.

    Once the plugin root follows the vendor's migration, everything installed
    under the old one stops being refreshed while still being loaded, under the
    same plugin name as the payload this run writes.  Two same-named copies is
    worse than one in the wrong place, so the records left behind at the old
    path are removed rather than abandoned.

    Only files this installer recorded are named: the removal is driven by the
    state records, and ``apply`` compares each file against the signature it was
    installed with and skips it when it no longer matches, so anything edited
    since is left alone.  Removal is also conditional on this run planning real
    work for the target, matching the scaffold pass above -- a target that is
    skipped keeps its files.

    A record is removed only when this run is writing the same file at the
    migrated root, which is what makes the move a move.  The state holds every
    artifact any past run installed, while a plan covers the profile asked for
    now, so removing on the record alone would strip the payload of every skill
    outside the current selection and put nothing in its place.  What is left
    behind is a stale managed artifact, which is what an out-of-profile artifact
    already is, and the run that installs it is the run that clears it.
    """
    if not any(agent.name == "antigravity" for agent in agents):
        return []
    if not any(
        action.get("agent") == "antigravity" and skill_action_is_active(action)
        for action in actions
    ):
        return []
    legacy_dir = antigravity_legacy_plugin_dir(root)
    if legacy_dir is None:
        return []
    migrated_dir = antigravity_plugin_root(root) / "ai-agents-skills"
    planned = {
        Path(action["path"])
        for action in actions
        if action.get("agent") == "antigravity"
        and action.get("path")
        and skill_action_is_active(action)
    }
    removals = []
    for item in state.get("artifacts", []):
        if item.get("agent") != "antigravity":
            continue
        recorded = item.get("artifact")
        if not recorded:
            continue
        path = Path(recorded)
        if not path.is_relative_to(legacy_dir):
            continue
        if migrated_dir / path.relative_to(legacy_dir) not in planned:
            continue
        removal = {
            "kind": "managed-file-remove",
            "agent": "antigravity",
            "skill": item.get("skill", "repo-management"),
            "path": str(path),
            "classification": "managed",
            "operation": "remove-obsolete",
            "artifact_type": item.get("artifact_type", "skill-support-file"),
            "install_mode": item.get("install_mode"),
            "source_path": item.get("source_path"),
            "installed_signature": item.get("installed_signature"),
            "created_parent_dirs": item.get("created_parent_dirs", []),
            "reason": "plugin payload moved to the migrated Antigravity plugin root",
        }
        # The record's key is what retires it, and for an artifact that key is
        # built from ``artifact_id`` rather than the skill.  Unlike the other
        # removal passes, this one selects by path prefix, so it reaches those
        # artifacts -- the plugin manifest, the MCP and hook configs -- and a
        # removal that dropped the id would compute a key matching no record:
        # the file goes and the record stays, and every later verify reports it
        # missing forever.
        if item.get("artifact_id"):
            removal["artifact_id"] = item["artifact_id"]
        if item.get("artifact_name"):
            removal["artifact_name"] = item["artifact_name"]
        removals.append(removal)
    return removals


AUTOLOOP_HOOK_MANAGED_ID = "autoloop-stop"
AUTOLOOP_HOOK_EVENT = "Stop"

WRITING_GATE_RUNTIME_SKILL = "writing-gate-runtime"
# (event, managed id, matcher) for the three Claude hooks of the writing gate.
WRITING_GATE_HOOKS = (
    ("PreToolUse", "writing-gate-pre-write", "Write|Edit|MultiEdit"),
    ("PostToolUse", "writing-gate-post-tool", "Read|Write|Edit|MultiEdit"),
    ("SessionStart", "writing-gate-compact", "compact"),
)

GROK_COMPAT_MANAGED_ID = "compat-claude"
GROK_COMPAT_CLAUDE_BODY = "\n".join(
    [
        "[compat.claude]",
        "skills = false",
        "agents = false",
        "rules = false",
        "hooks = false",
    ]
)

CODEWHALE_ISOLATION_MANAGED_ID = "codewhale-skill-isolation"
CODEWHALE_ISOLATION_BODY = "\n".join(
    [
        "[skills]",
        "scan_codewhale_only = true",
    ]
)


def target_isolation_config_actions(
    root: Path,
    agents: list[AgentTarget],
    actions: list[dict[str, Any]],
    platform: str | None,
) -> list[dict[str, Any]]:
    """Plan target-owned skill isolation settings for active skill installs."""
    from .json_merge import load_json_object, merge_json_value
    from .toml_merge import (
        has_unmanaged_table,
        load_toml_text,
        managed_block_issue,
        merge_managed_block,
        unmanaged_table_has_bool_values,
    )

    active_agents = {
        str(action.get("agent"))
        for action in actions
        if action.get("artifact_type") == "skill-file" and skill_action_is_active(action)
    }
    planned: list[dict[str, Any]] = []
    for agent in agents:
        if agent.name not in active_agents:
            continue
        if agent.name == "codewhale":
            config_path = agent.home / "config.toml"
            action: dict[str, Any] = {
                "kind": "toml-merge",
                "agent": agent.name,
                "skill": "repo-management",
                "path": str(config_path),
                "artifact_type": "settings-compat-merge",
                "artifact_id": f"settings-compat:{CODEWHALE_ISOLATION_MANAGED_ID}",
                "artifact_name": CODEWHALE_ISOLATION_MANAGED_ID,
                "managed_id": CODEWHALE_ISOLATION_MANAGED_ID,
                "body": CODEWHALE_ISOLATION_BODY,
                "compat_table": "skills",
                "compat_expected": {"scan_codewhale_only": True},
                "classification": "managed",
                "current_signature": artifact_signature(config_path),
            }
            existing, _ = load_toml_text(config_path)
            issue = managed_block_issue(existing, CODEWHALE_ISOLATION_MANAGED_ID)
            if issue == "malformed-or-duplicated":
                action.update(operation="skip", classification="conflict", reason="existing managed CodeWhale isolation block is malformed or duplicated")
            elif has_unmanaged_table(existing, CODEWHALE_ISOLATION_MANAGED_ID, "skills"):
                if unmanaged_table_has_bool_values(
                    existing,
                    CODEWHALE_ISOLATION_MANAGED_ID,
                    "skills",
                    {"scan_codewhale_only": True},
                ):
                    action.update(operation="noop", compat_table_policy="user-authored-compatible", managed_body=CODEWHALE_ISOLATION_BODY)
                else:
                    action.update(operation="skip", classification="conflict", reason="existing user-authored [skills] table does not enable scan_codewhale_only")
            else:
                _, changed = merge_managed_block(existing, CODEWHALE_ISOLATION_MANAGED_ID, CODEWHALE_ISOLATION_BODY)
                action["operation"] = "merge" if changed else "noop"
            planned.append(action)
        elif agent.name == "chatgpt-local-coder":
            target_platform = current_platform(platform)
            if target_platform == "windows":
                config_path = root / "AppData" / "Roaming" / "chatgpt-local-coder" / "config.json"
            elif target_platform == "macos":
                config_path = root / "Library" / "Application Support" / "chatgpt-local-coder" / "config.json"
            else:
                config_path = root / ".config" / "chatgpt-local-coder" / "config.json"
            action = {
                "kind": "json-setting-merge",
                "agent": agent.name,
                "skill": "repo-management",
                "path": str(config_path),
                "artifact_type": "settings-value-merge",
                "artifact_id": "settings-value:skills.scanHostOnly",
                "artifact_name": "skills.scanHostOnly",
                "setting_path": ["skills", "scanHostOnly"],
                "setting_value": True,
                "classification": "managed",
                "current_signature": artifact_signature(config_path),
            }
            try:
                current, _ = load_json_object(config_path)
                _, changed, _, _, _ = merge_json_value(current, ["skills", "scanHostOnly"], True)
                action["operation"] = "merge" if changed else "noop"
            except ValueError as exc:
                action.update(operation="skip", classification="conflict", reason=str(exc))
            planned.append(action)
    return planned


def grok_native_config_actions(
    agents: list[AgentTarget],
    actions: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    # Grok's ``[compat.claude]`` ride-along is default-on, so when both claude
    # and grok are installed grok double-loads every managed surface from both
    # homes. Merging a managed ``[compat.claude]`` block (skills/agents/rules/
    # hooks = false) into ~/.grok/config.toml gives the native install a single
    # self-contained view. The block is written only when grok has an active
    # managed surface, is idempotent, and is removed on uninstall.
    from .toml_merge import (
        has_unmanaged_table,
        load_toml_text,
        managed_block_issue,
        merge_managed_block,
        unmanaged_table_has_bool_values,
    )

    grok_agents = [agent for agent in agents if agent.name == "grok"]
    if not grok_agents:
        return []
    active_grok_actions = [
        action for action in actions
        if action.get("agent") == "grok" and skill_action_is_active(action)
    ]
    if not active_grok_actions:
        return []
    config_actions: list[dict[str, Any]] = []
    for agent in grok_agents:
        config_path = agent.home / "config.toml"
        action: dict[str, Any] = {
            "kind": "toml-merge",
            "agent": agent.name,
            "skill": "repo-management",
            "path": str(config_path),
            "artifact_type": "settings-compat-merge",
            "artifact_id": f"settings-compat:{GROK_COMPAT_MANAGED_ID}",
            "artifact_name": GROK_COMPAT_MANAGED_ID,
            "managed_id": GROK_COMPAT_MANAGED_ID,
            "body": GROK_COMPAT_CLAUDE_BODY,
            "classification": "managed",
            "current_signature": artifact_signature(config_path),
        }
        existing_text, _existed = load_toml_text(config_path)
        if managed_block_issue(existing_text, GROK_COMPAT_MANAGED_ID) == "malformed-or-duplicated":
            action["operation"] = "skip"
            action["classification"] = "conflict"
            action["reason"] = "existing managed compat block is malformed or duplicated"
            config_actions.append(action)
            continue
        if has_unmanaged_table(existing_text, GROK_COMPAT_MANAGED_ID, "compat.claude"):
            expected = {"skills": False, "agents": False, "rules": False, "hooks": False}
            if unmanaged_table_has_bool_values(
                existing_text,
                GROK_COMPAT_MANAGED_ID,
                "compat.claude",
                expected,
            ):
                action["operation"] = "noop"
                action["compat_table_policy"] = "user-authored-compatible"
                action["managed_body"] = GROK_COMPAT_CLAUDE_BODY
                config_actions.append(action)
                continue
            # A user-authored [compat.claude] table already exists (the documented
            # harness-compat mechanism). Appending the managed block would declare
            # the table twice, which Grok's strict TOML parser rejects and would
            # corrupt the entire config. Skip rather than clobber the user's table.
            action["operation"] = "skip"
            action["classification"] = "conflict"
            action["reason"] = "existing user-authored [compat.claude] table"
            config_actions.append(action)
            continue
        _, changed = merge_managed_block(existing_text, GROK_COMPAT_MANAGED_ID, GROK_COMPAT_CLAUDE_BODY)
        action["operation"] = "merge" if changed else "noop"
        config_actions.append(action)
    return config_actions


def autoloop_stop_hook_actions(
    root: Path,
    manifests: dict[str, Any],
    skills: list[str],
    agents: list[AgentTarget],
    runtime_profile: str,
    runtime_root: Path | None,
    platform: str | None,
    adopt: bool,
    backup_replace: bool,
) -> list[dict[str, Any]]:
    # The Stop-hook surface is meaningful only where the runtime is installed and
    # the target uses a JSON settings file with a hooks.Stop array. Today that is
    # claude; codex/opencode use TOML config and are governed by the driver.
    from .json_merge import load_json_object, merge_hook_entry
    from .runtime import default_runtime_root, resolve_runtime_skills
    from .state import artifact_signature

    runtime_manifest = manifests.get("runtime", {})
    runtime_skills = resolve_runtime_skills(skills, runtime_manifest, runtime_profile)
    if "autonomous-research-loop-runtime" not in runtime_skills:
        return []
    target_root = (runtime_root or default_runtime_root(root, agents, platform)).expanduser()
    runtime_py = (
        target_root
        / "workspace"
        / "skills"
        / "autonomous-research-loop-runtime"
        / "autonomous_research_loop_runtime.py"
    )
    # Invoke the runtime's cross-platform hook-check directly (no shell wrapper) so the
    # Stop hook behaves identically on every OS: the runtime reads the hook JSON on
    # stdin, honors the kill switches and the re-entrancy payload, and resolves the
    # project root from CLAUDE_PROJECT_DIR.
    # Prefer the absolute interpreter running this install (sys.executable): it is guaranteed
    # to exist, needs no PATH lookup when the Stop hook fires, and sidesteps both the Windows
    # "python3" -> Microsoft Store alias stub ("Python was not found") and a missing bare
    # "python3" on POSIX (pyenv/conda, or a hook subprocess whose PATH is narrower than the
    # login shell). bootstrap.sh always selects a persistent interpreter (AAS_PYTHON, the repo
    # .venv, or a system python) -- never an ephemeral one -- so the embedded path stays valid;
    # a re-apply refreshes it if Python later moves. This is only sound when planning for the
    # host we run on. For a cross-platform plan (an explicit --platform differing from the host,
    # e.g. installing into the Windows Claude home from WSL) we cannot embed a host interpreter
    # for a foreign target, so fall back to a platform-appropriate name: "py" (the Windows
    # launcher, never the Store stub) or "python3" on POSIX.
    target_platform = current_platform(platform)
    if target_platform == current_platform():
        interpreter = f'"{sys.executable}"'
    else:
        interpreter = "py" if target_platform == "windows" else "python3"
    entry = {"hooks": [{"type": "command", "command": f'{interpreter} "{runtime_py}" hook-check'}]}
    actions: list[dict[str, Any]] = []
    for agent in agents:
        if agent.name != "claude":
            continue
        settings = agent.home / "settings.json"
        action: dict[str, Any] = {
            "kind": "json-merge",
            "agent": agent.name,
            "skill": "autonomous-research-loop",
            "path": str(settings),
            "artifact_type": "settings-hook-merge",
            "artifact_id": f"settings-hook:{AUTOLOOP_HOOK_MANAGED_ID}",
            # The hook is named for the skill it serves, but what it runs belongs to
            # the runtime skill guarded above. Nothing else on the record says so,
            # so an uninstall scoped to that runtime would delete the script and
            # leave this entry firing a missing path on every Stop event.
            "runtime_skill": "autonomous-research-loop-runtime",
            "event": AUTOLOOP_HOOK_EVENT,
            "managed_id": AUTOLOOP_HOOK_MANAGED_ID,
            "entry": entry,
            "classification": "managed",
            "current_signature": artifact_signature(settings),
        }
        try:
            before, _existed = load_json_object(settings)
        except ValueError:
            action["operation"] = "skip"
            action["classification"] = "conflict"
            action["reason"] = "existing settings file is not valid JSON"
            actions.append(action)
            continue
        _, changed, _ = merge_hook_entry(before, AUTOLOOP_HOOK_EVENT, entry, AUTOLOOP_HOOK_MANAGED_ID)
        action["operation"] = "merge" if changed else "noop"
        actions.append(action)
    # Grok never reads ~/.grok/settings.json for hooks; its home-scope hook sink
    # is ~/.grok/hooks/*.json. The autoloop Stop hook therefore installs as a
    # discrete, fully-owned native hook file so uninstall can delete/restore it
    # outright rather than editing a shared settings file.
    for agent in agents:
        if agent.name != "grok":
            continue
        hook_path = agent.target_dir_for("native-hook-file") / "ai-agents-skills-autoloop.json"
        grok_hook = {"hooks": {AUTOLOOP_HOOK_EVENT: [entry]}}
        grok_action = classify_file_action(
            agent=agent.name,
            skill="autonomous-research-loop",
            path=hook_path,
            content=json.dumps(grok_hook, indent=2, sort_keys=True) + "\n",
            artifact_type="native-hook-file",
            adopt=adopt,
            backup_replace=backup_replace,
        )
        grok_action["artifact_id"] = f"native-hook-file:{AUTOLOOP_HOOK_MANAGED_ID}"
        grok_action["artifact_name"] = AUTOLOOP_HOOK_MANAGED_ID
        grok_action["runtime_skill"] = "autonomous-research-loop-runtime"
        actions.append(grok_action)
    return actions


def writing_gate_hook_actions(
    root: Path,
    manifests: dict[str, Any],
    skills: list[str],
    agents: list[AgentTarget],
    runtime_profile: str,
    runtime_root: Path | None,
    platform: str | None,
) -> list[dict[str, Any]]:
    """Plan the writing gate's three managed hooks in Claude's settings.json.

    The hooks run the writing-gate runtime, so they are planned only where that
    runtime is installed in the same run, as for the autoloop Stop hook. Claude is
    the only target whose hooks can deny a tool call and report it to the agent.
    """
    from .json_merge import load_json_object, merge_hook_entry
    from .runtime import default_runtime_root, resolve_runtime_skills
    from .state import artifact_signature

    # Only an explicit selection installs the gate: the full runtime profile alone
    # must not add hooks that deny writes.
    if WRITING_GATE_RUNTIME_SKILL not in skills:
        return []
    runtime_skills = resolve_runtime_skills(skills, manifests.get("runtime", {}), runtime_profile)
    if WRITING_GATE_RUNTIME_SKILL not in runtime_skills:
        return []
    # Windows targets get no hooks. There the command runs in Git Bash or
    # PowerShell, a WSL path such as /mnt/c/... does not resolve, and a script
    # that cannot start exits 2, which Claude reads as a block of every write.
    target_platform = current_platform(platform)
    if target_platform == "windows":
        return []
    target_root = (runtime_root or default_runtime_root(root, agents, platform)).expanduser().absolute()
    runtime_py = target_root / "workspace" / "skills" / WRITING_GATE_RUNTIME_SKILL / "writing_gate.py"
    # The interpreter choice follows autoloop_stop_hook_actions: the absolute host
    # interpreter for a host plan, a launcher name for a foreign one.
    interpreter = shlex.quote(sys.executable) if target_platform == current_platform() else "python3"
    # A script that cannot start exits 2, which Claude reads as a block of every
    # write; the gate is meant to fail open.
    fail_open = " || exit 0"
    actions: list[dict[str, Any]] = []
    for agent in agents:
        if agent.name != "claude":
            continue
        settings = agent.home / "settings.json"
        instructions_dir = agent.target_dir_for("instruction-doc").expanduser().absolute()
        command = (
            f"{interpreter} -I -B {shlex.quote(str(runtime_py))} hook claude"
            f" --instructions-dir {shlex.quote(str(instructions_dir))}{fail_open}"
        )
        # A symlinked or unreadable settings file is reported as a skip, so the
        # rest of the plan still applies.
        skip_reason = None
        before = None
        if settings.is_symlink():
            skip_reason = "settings file is a symlink"
        else:
            try:
                before, _existed = load_json_object(settings)
            except ValueError:
                skip_reason = "existing settings file is not valid JSON"
        for event, managed_id, matcher in WRITING_GATE_HOOKS:
            entry = {"matcher": matcher, "hooks": [{"type": "command", "command": command}]}
            action: dict[str, Any] = {
                "kind": "json-merge",
                "agent": agent.name,
                "skill": WRITING_GATE_RUNTIME_SKILL,
                "path": str(settings),
                "artifact_type": "settings-hook-merge",
                "artifact_id": f"settings-hook:{managed_id}",
                "runtime_skill": WRITING_GATE_RUNTIME_SKILL,
                "event": event,
                "managed_id": managed_id,
                "entry": entry,
                "classification": "managed",
                "current_signature": artifact_signature(settings),
            }
            if skip_reason is not None or before is None:
                action["operation"] = "skip"
                action["classification"] = "conflict"
                action["reason"] = skip_reason or "existing settings file is not valid JSON"
            else:
                _, changed, _ = merge_hook_entry(before, event, entry, managed_id)
                action["operation"] = "merge" if changed else "noop"
            actions.append(action)
    return actions


@functools.lru_cache(maxsize=1)
def scope_consent_runtime() -> Any:
    """Import the runtime of the scope-consent-runtime skill from the source tree, by path.

    The runtime holds the one list of action groups and every host renderer, so
    the installer writes exactly what its ``rules`` command prints.  The import
    writes no bytecode: a ``__pycache__`` beside the source would be copied
    into runtime installs, and the runtime install gate refuses it.
    """
    source = SCOPE_CONSENT_RUNTIME_SOURCE
    if source.is_symlink() or not source.is_file():
        raise ValueError(f"scope-consent runtime source is missing or a symlink: {source}")
    spec = importlib.util.spec_from_file_location("ai_agents_skills_scope_consent_runtime", source)
    if spec is None or spec.loader is None:
        raise ValueError(f"cannot load the scope-consent runtime: {source}")
    module = importlib.util.module_from_spec(spec)
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


def scope_consent_data_environ() -> dict[str, str]:
    """Return the data-folder variables the runtime may use to find the local list.

    The runtime's ``rules`` and ``doctor`` commands look for the user's local
    list under ``XDG_DATA_HOME`` or ``%LOCALAPPDATA%`` when set.  The runtime
    itself honours a value only when it is absolute and inside the home folder
    it is given, the plan's root, so a plan for a fake root never reads the list
    of the real home and the plan and the ``rules`` command read the same list.
    """
    environ: dict[str, str] = {}
    for name in SCOPE_CONSENT_DATA_HOME_VARIABLES:
        value = os.environ.get(name)
        if value:
            environ[name] = value
    return environ


def scope_consent_rule_actions(
    root: Path,
    agents: list[AgentTarget],
    skill_actions: dict[tuple[str, str], dict[str, Any]],
    state: dict[str, Any],
    platform: str | None,
    adopt: bool,
    backup_replace: bool,
) -> list[dict[str, Any]]:
    """Plan the host ask rules of the targets that install the scope-consent skill.

    A target gets rules only when this plan installs, adopts or keeps the skill
    there, and only in the form its host enforces: owned ``permissions.ask``
    strings in Claude's and Antigravity's ``settings.json``, a rules file owned
    whole for Codex, and a managed TOML block in Grok's ``config.toml`` and in
    CodeWhale's ``permissions.toml``.  Kimi and OpenCode get a snippet to paste
    instead, from the runtime's ``snippet`` command, and the other targets get
    nothing.  The user's local list adds private folders or switches groups
    off; when it is invalid, every rule action is skipped with the reason, so
    no folder the user listed is dropped without notice.
    """
    selected = [
        agent
        for agent in agents
        if skill_action_is_active(skill_actions.get((agent.name, SCOPE_CONSENT_SKILL), {}))
    ]
    if not selected:
        return []
    runtime = scope_consent_runtime()
    selected = [agent for agent in selected if agent.name in runtime.RULE_AGENTS]
    if not selected:
        return []
    config_path = runtime.local_config_path(
        root,
        scope_consent_data_environ(),
        current_platform(platform),
    )
    config_error = None
    try:
        local_config = runtime.load_local_config(config_path)
    except runtime.ScopeConsentError as exc:
        local_config = None
        config_error = f"the scope-consent local list is invalid, so no ask rule was changed: {exc}"
    actions: list[dict[str, Any]] = []
    for agent in selected:
        rendered = runtime.render_host_rules(agent.name, root, local_config, platform=current_platform(platform))
        if rendered["kind"] == "json-ask":
            action = scope_consent_ask_list_action(agent, rendered, state)
        elif rendered["kind"] == "rules-file":
            action = scope_consent_rules_file_action(
                agent,
                rendered,
                runtime.MANAGED_ID,
                state,
                adopt,
                backup_replace,
            )
        else:
            action = scope_consent_toml_block_action(agent, rendered, runtime.block_conflict_reason, state)
        if config_error is not None:
            # An invalid list is the user's to fix, so it is never a declared
            # exclusion, whatever else the action found.
            action.pop("declared_exclusion", None)
            action.pop("exclusion_code", None)
            action.update(operation="skip", classification="conflict", reason=config_error)
        actions.append(action)
    return actions


def scope_consent_ask_list_action(
    agent: AgentTarget,
    rendered: dict[str, Any],
    state: dict[str, Any],
) -> dict[str, Any]:
    """Plan the owned strings of one JSON ``permissions.ask`` array.

    The merge adds only the strings it owns, never one the user already has,
    and does not add back an owned string the user removed; which strings are
    owned is kept in the state record of the last merge.  A symlinked settings
    file is left alone as a declared exclusion.  When the merge takes over an
    Antigravity ``settings.json`` that an earlier scaffold created, it carries
    that fact, so the uninstall that empties the file still deletes it.
    """
    from .json_merge import load_json_object, merge_owned_strings, owned_string_entries, user_removed_notice

    path = Path(rendered["path"])
    setting_path = list(rendered["json_path"])
    name = ".".join(setting_path)
    action: dict[str, Any] = {
        "kind": "json-list-merge",
        "agent": agent.name,
        "skill": SCOPE_CONSENT_SKILL,
        "path": str(path),
        "artifact_type": "settings-list-merge",
        "artifact_id": f"settings-list:{name}",
        "artifact_name": name,
        "setting_path": setting_path,
        "strings": list(rendered["rules"]),
        "classification": "managed",
        "current_signature": artifact_signature(path),
    }
    if path.is_symlink():
        declare_scope_consent_rule_exclusion(
            action,
            SCOPE_CONSENT_RULES_SYMLINK_EXCLUSION,
            SCOPE_CONSENT_SYMLINK_REASONS["json-ask"],
        )
        return action
    if path.exists() and not path.is_file():
        action.update(operation="skip", classification="conflict", reason="settings path is not a regular file")
        return action
    previous = managed_state_artifact_for(
        state,
        agent=agent.name,
        path=path,
        artifact_type="settings-list-merge",
        artifact_id=action["artifact_id"],
    )
    try:
        current, _existed = load_json_object(path)
        entries = owned_string_entries(previous) if previous is not None else []
        outcome = merge_owned_strings(current, setting_path, action["strings"], entries)
    except ValueError as exc:
        action.update(operation="skip", classification="conflict", reason=str(exc))
        return action
    action["operation"] = "merge" if outcome.changed else "noop"
    if outcome.user_removed:
        action["user_removed"] = outcome.user_removed
        action["reason"] = user_removed_notice(outcome.user_removed)
    scaffold = managed_state_artifact_for(state, agent=agent.name, path=path, artifact_type="settings-file")
    if scaffold is not None and (scaffold.get("uninstall") or {}).get("action") == "delete-created":
        action["inherited_created_file"] = True
    return action


def declare_scope_consent_rule_exclusion(action: dict[str, Any], code: str, reason: str) -> None:
    """Turn a rule action into a declared exclusion: skipped, and expected.

    ``cli.declared_install_exclusion`` accepts it only with the agent, skill,
    artifact, path and reason planned here, so a complete install is not
    failed by a file the user chose to keep their own way.
    """
    action.update(
        operation="skip",
        classification="blocked",
        reason=reason,
        declared_exclusion=True,
        exclusion_code=code,
    )


def scope_consent_rules_file_action(
    agent: AgentTarget,
    rendered: dict[str, Any],
    managed_id: str,
    state: dict[str, Any],
    adopt: bool,
    backup_replace: bool,
) -> dict[str, Any]:
    """Plan Codex's rules file, owned whole like the Grok autoloop hook file.

    The previous record is passed on, so a later version of the rules replaces
    the file this installer wrote instead of treating it as the user's.
    """
    path = Path(rendered["path"])
    artifact_id = f"{SCOPE_CONSENT_RULES_FILE_TYPE}:{managed_id}"
    action = classify_file_action(
        agent=agent.name,
        skill=SCOPE_CONSENT_SKILL,
        path=path,
        content=rendered["text"],
        artifact_type=SCOPE_CONSENT_RULES_FILE_TYPE,
        adopt=adopt,
        backup_replace=backup_replace,
        previous_state_artifact=managed_state_artifact_for(
            state,
            agent=agent.name,
            path=path,
            artifact_type=SCOPE_CONSENT_RULES_FILE_TYPE,
            artifact_id=artifact_id,
        ),
    )
    action["artifact_id"] = artifact_id
    action["artifact_name"] = managed_id
    return action


def scope_consent_toml_block_action(
    agent: AgentTarget,
    rendered: dict[str, Any],
    conflict_reason: Callable[[str, str, str], str | None],
    state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Plan the managed ask-rule block of Grok's or CodeWhale's TOML file.

    The block is the runtime's text between the toml_merge markers.  A file
    whose own tables the block would collide with is left alone, with the
    reason ``conflict_reason`` gives: a second ``[permission]`` table is a TOML
    error, and a ``rules`` value that is not an array of tables cannot take
    more ``[[rules]]`` entries.  That skip, and a symlinked file, are declared
    exclusions.  A block edited since the last install, that is, one that
    matches neither the body the state recorded nor the new body, is left as
    it is with a reason rather than replaced, so lines the user added inside
    it are not dropped without notice.
    """
    from .toml_merge import (
        load_toml_text,
        managed_block_issue,
        managed_block_span,
        merge_managed_block,
        render_managed_block,
    )

    path = Path(rendered["path"])
    managed_id = rendered["managed_id"]
    body = rendered["text"]
    action: dict[str, Any] = {
        "kind": "toml-merge",
        "agent": agent.name,
        "skill": SCOPE_CONSENT_SKILL,
        "path": str(path),
        "artifact_type": "settings-compat-merge",
        "artifact_id": f"settings-compat:{managed_id}",
        "artifact_name": managed_id,
        "managed_id": managed_id,
        "body": body,
        "classification": "managed",
        "current_signature": artifact_signature(path),
    }
    if path.is_symlink():
        declare_scope_consent_rule_exclusion(
            action,
            SCOPE_CONSENT_RULES_SYMLINK_EXCLUSION,
            SCOPE_CONSENT_SYMLINK_REASONS["toml-block"],
        )
        return action
    if path.exists() and not path.is_file():
        action.update(operation="skip", classification="conflict", reason="config path is not a regular file")
        return action
    try:
        existing, _existed = load_toml_text(path)
    except (OSError, UnicodeError) as exc:
        action.update(operation="skip", classification="conflict", reason=f"cannot read the config file: {exc}")
        return action
    if managed_block_issue(existing, managed_id) == "malformed-or-duplicated":
        action.update(
            operation="skip",
            classification="conflict",
            reason="existing managed scope-consent rules block is malformed or duplicated",
        )
        return action
    reason = conflict_reason(agent.name, existing, managed_id)
    if reason is not None:
        declare_scope_consent_rule_exclusion(action, SCOPE_CONSENT_RULES_USER_TABLE_EXCLUSION, reason)
        return action
    previous = managed_state_artifact_for(
        state or {},
        agent=agent.name,
        path=path,
        artifact_type="settings-compat-merge",
        artifact_id=action["artifact_id"],
    )
    recorded = previous.get("managed_body") if previous is not None else None
    span = managed_block_span(existing, managed_id)
    if span is not None and isinstance(recorded, str):
        block = existing[span[0]:span[1]]
        if block not in {render_managed_block(managed_id, recorded), render_managed_block(managed_id, body)}:
            action.update(operation="skip", classification="conflict", reason=SCOPE_CONSENT_BLOCK_EDITED_REASON)
            return action
    _merged, changed = merge_managed_block(existing, managed_id, body)
    action["operation"] = "merge" if changed else "noop"
    if not changed:
        # The record of a no-op keeps the block it found, for verify.
        action["managed_body"] = body
    return action


def settings_list_merge_owns(
    actions: list[dict[str, Any]],
    state: dict[str, Any],
    agent: str,
    path: Path,
) -> bool:
    """Say whether owned strings of ``agent`` live in ``path``, now or from an earlier run."""
    target = os.path.normcase(os.path.abspath(path))
    if any(
        action.get("kind") == "json-list-merge"
        and action.get("agent") == agent
        and isinstance(action.get("path"), str)
        and os.path.normcase(os.path.abspath(action["path"])) == target
        for action in actions
    ):
        return True
    return managed_state_artifact_for(state, agent=agent, path=path, artifact_type="settings-list-merge") is not None


def target_skill_block_reason(
    root: Path,
    agent: AgentTarget,
    skill: str,
    manifests: dict[str, Any],
    requested_mode: str,
) -> str | None:
    if agent.name == "copilot" and requested_mode == "symlink":
        return "Copilot symlinked skill loading has not been verified"
    if agent.name == "codewhale":
        return codewhale_skills_dir_issue(root)
    if agent.name != "openclaw":
        return None
    if requested_mode in {"reference", "symlink"}:
        return openclaw_target_block_reason(
            root,
            operation="plan",
            agent=agent.name,
            action_class=requested_mode,
        )
    if skill in manifests.get("runtime", {}).get("skills", {}):
        return openclaw_target_block_reason(
            root,
            operation="plan",
            agent=agent.name,
            action_class="runtime-backed-skill",
        )
    content_reason = openclaw_skill_content_block_reason(skill)
    if content_reason is not None:
        return content_reason
    support_reason = openclaw_skill_support_block_reason(skill)
    if support_reason is not None:
        return support_reason
    return None


def openclaw_skill_content_block_reason(skill: str) -> str | None:
    source = canonical_skill_path(skill)
    if not source.exists():
        return "OpenClaw skill source is missing"
    try:
        content = source.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return "OpenClaw skill content must be UTF-8"
    # Shared machine-specific path-leak scan (strict superset of the four legacy
    # Codex markers; portable $HOME/~/$AAS_RUNTIME_ROOT refs are allowed).
    return path_leak_block_reason(content)


def openclaw_skill_support_block_reason(skill: str) -> str | None:
    canonical_dir = canonical_skill_dir(skill)
    if not canonical_dir.exists():
        return None
    has_support_files = any(
        source.is_file() and source.name != "SKILL.md"
        for source in canonical_dir.rglob("*")
    )
    if has_support_files:
        return "OpenClaw support files require target-support-file manifest metadata"
    return None


def block_openclaw_conflict_mode(root: Path, agent_name: str, action: dict[str, Any]) -> None:
    if agent_name != "openclaw":
        return
    if action.get("operation") not in {"adopt", "backup-replace", "migrate-install"}:
        return
    action_class = "migrate" if action.get("operation") == "migrate-install" else str(action.get("operation"))
    action["classification"] = "blocked"
    action["operation"] = "skip"
    action["reason"] = openclaw_target_block_reason(
        root,
        operation="plan",
        agent=agent_name,
        action_class=action_class,
    )


def runtime_enabled_skills(
    skills: list[str],
    skill_actions: dict[tuple[str, str], dict[str, Any]],
) -> list[str]:
    enabled = []
    for skill in skills:
        if any(
            action.get("agent") != "openclaw" and skill_action_is_active(action)
            for (agent_name, action_skill), action in skill_actions.items()
            if action_skill == skill
        ):
            enabled.append(skill)
    return enabled


def effective_install_mode(agent: str, requested_mode: str, source_path: Path) -> tuple[str, str, dict[str, Any]]:
    return effective_install_mode_with_evidence(agent, requested_mode, source_path)


def obsolete_support_file_actions(state: dict[str, Any], agent: str, skill: str) -> list[dict[str, Any]]:
    actions = []
    for item in state.get("artifacts", []):
        if item.get("agent") != agent:
            continue
        if item.get("skill") != skill:
            continue
        if item.get("artifact_type") != "skill-support-file":
            continue
        actions.append(
            {
                "kind": "managed-file-remove",
                "agent": agent,
                "skill": skill,
                "path": item["artifact"],
                "classification": "managed",
                "operation": "remove-obsolete",
                "artifact_type": "skill-support-file",
                "install_mode": item.get("install_mode"),
                "source_path": item.get("source_path"),
                "installed_signature": item.get("installed_signature"),
                "created_parent_dirs": item.get("created_parent_dirs", []),
                "reason": "reference install mode does not use installed support files",
            }
        )
    return actions


def artifact_action(
    root: Path,
    agent: AgentTarget,
    artifact_type: str,
    name: str,
    spec: dict[str, Any],
    skill_specs: dict[str, Any],
    skill_actions: dict[tuple[str, str], dict[str, Any]],
    adopt: bool,
    backup_replace: bool,
    state: dict[str, Any],
) -> dict[str, Any]:
    if artifact_type == "management-notice":
        classification = classify_block(agent.instructions_file, "repo-management")
        operation = "upsert"
        reason = None
        content = render_management_notice(agent.name)
        if classification == "conflict":
            operation = "skip"
            reason = "managed instruction block is malformed or duplicated"
        elif classification == "managed" and current_block(agent.instructions_file, "repo-management") == content.strip():
            operation = "noop"
        action = {
            "kind": "managed-block",
            "agent": agent.name,
            "skill": "repo-management",
            "path": str(agent.instructions_file),
            "block_id": block_id("repo-management"),
            "content": content,
            "classification": classification,
            "operation": operation,
            "artifact_type": "management-notice",
            "artifact_id": f"{artifact_type}:{name}",
            "artifact_name": name,
            "current_signature": artifact_signature(agent.instructions_file),
        }
        if reason:
            action["reason"] = reason
        return action
    dependencies = spec.get("depends_on_skills", [])
    missing = [
        skill for skill in dependencies
        if not backing_skill_available(agent, skill, skill_specs, skill_actions)
    ]
    path = artifact_target_path(agent, artifact_type, name, spec)
    if agent.name == "antigravity" and artifact_type == "entrypoint-alias" and name in skill_specs:
        artifact_id = f"{artifact_type}:{name}"
        action = blocked_file_action(
            agent=agent.name,
            skill=name,
            path=path,
            artifact_type=artifact_type,
            reason="Antigravity global skill alias name conflicts with a managed skill file",
            declared_exclusion=True,
            exclusion_code="antigravity-managed-skill-alias-collision",
        )
        action["artifact_id"] = artifact_id
        action["artifact_name"] = name
        return action
    artifact_id = f"{artifact_type}:{name}"
    content = render_artifact_content(artifact_type, name, spec, agent.name)
    action = classify_file_action(
        agent=agent.name,
        skill=dependencies[0] if len(dependencies) == 1 else name,
        path=path,
        content=content,
        artifact_type=artifact_type,
        adopt=adopt,
        backup_replace=backup_replace,
        previous_state_artifact=managed_state_artifact_for(
            state,
            agent=agent.name,
            path=path,
            artifact_type=artifact_type,
            artifact_id=artifact_id,
        ),
        preserve_managed_drift=(
            artifact_type == "instruction-doc" and name in WRITING_DOCS
        ),
    )
    action["artifact_id"] = artifact_id
    action["artifact_name"] = name
    block_openclaw_conflict_mode(root, agent.name, action)
    if missing:
        action["operation"] = "skip"
        action["classification"] = "blocked"
        action["reason"] = "missing managed backing skill: " + ", ".join(missing)
    return action


def writing_schema_action(
    policy: dict[str, Any], state: dict[str, Any], backup_replace: bool,
) -> dict[str, Any]:
    # The artifact ID selects both files for rollback and uninstall. Their
    # paths give each a separate signature and backup in installer state.
    path = Path(policy["path"]).with_name(WRITING_SCHEMA.name)
    previous = managed_state_artifact_for(
        state, agent=policy["agent"], path=path, artifact_type="instruction-doc",
        artifact_id=policy["artifact_id"],
    )
    schema = classify_file_action(
        agent=policy["agent"], skill=policy["skill"], path=path,
        content=WRITING_SCHEMA.read_text(encoding="utf-8"), artifact_type="instruction-doc",
        adopt=False, backup_replace=backup_replace, previous_state_artifact=previous,
        preserve_managed_drift=True,
    )
    schema.update(artifact_id=policy["artifact_id"], artifact_name=WRITING_SCHEMA.stem)
    return schema


def writing_document_ids() -> set[tuple[str, str]]:
    return {("instruction-doc", name) for name in WRITING_DOCS}


def writing_doc_expected(
    manifests: dict[str, Any],
    target: AgentTarget,
    name: str,
) -> tuple[Path, str, str]:
    spec = manifests["artifacts"]["artifacts"]["instruction-doc"][name]
    path = artifact_target_path(target, "instruction-doc", name, spec)
    content = render_artifact_content("instruction-doc", name, spec, target.name)
    return path, content, sha256_text(content)


def expected_writing_files(
    manifests: dict[str, Any], target: AgentTarget,
) -> dict[str, tuple[Path, str, str]]:
    expected = {name: writing_doc_expected(manifests, target, name) for name in WRITING_DOCS}
    policy_path = expected["writing-style-settings"][0]
    schema = WRITING_SCHEMA.read_text(encoding="utf-8")
    expected[WRITING_SCHEMA.stem] = (policy_path.with_name(WRITING_SCHEMA.name), schema, sha256_text(schema))
    return expected


def projected_writing_docs_are_exact(
    manifests: dict[str, Any],
    target: AgentTarget,
    actions: list[dict[str, Any]],
) -> bool:
    active_operations = {"create", "update", "noop", "backup-replace", "migrate-install"}
    for name, (path, _, expected_hash) in expected_writing_files(manifests, target).items():
        expected_path = os.path.normcase(os.path.abspath(path))
        action = next(
            (
                candidate
                for candidate in actions
                if candidate.get("agent") == target.name
                and candidate.get("artifact_type") == "instruction-doc"
                and candidate.get("artifact_name") == name
                and os.path.normcase(os.path.abspath(str(candidate.get("path", ""))))
                == expected_path
            ),
            None,
        )
        if action is None:
            if not path.is_file() or path.is_symlink():
                return False
            try:
                current_hash = sha256_text(path.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                return False
            if current_hash != expected_hash:
                return False
            continue
        operation = action.get("operation")
        if operation == "adopt":
            if action.get("current_hash") != expected_hash:
                return False
            continue
        if operation not in active_operations or action.get("expected_hash") != expected_hash:
            return False
    return True


def prompt_path(root: Path, path: Path) -> str:
    try:
        return "~/" + path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def writing_router_block(root: Path, manifests: dict[str, Any], target: AgentTarget) -> str:
    paths = {
        name: prompt_path(root, writing_doc_expected(manifests, target, name)[0])
        for name in WRITING_DOCS
    }
    bid = block_id("writing-instructions")
    body = [
        f"- Before drafting, rewriting, polishing, or reviewing prose, read `{paths['writing-style-settings']}`.",
        "- Before drafting or substantively revising LaTeX prose, apply the Strategy Choice for LaTeX Prose "
        f"section of `{paths['writing-style-settings']}`. Use the author's recorded choice when available.",
        f"- For mathematical manuscripts or LaTeX paper prose, also read `{paths['math-manuscript-style']}`.",
        f"- For graph theory or combinatorics prose, also read `{paths['graph-combinatorics-style']}`.",
        f"- For MathSciNet or zbMATH reviews, also read `{paths['mathscinet-zbmath-review-style']}` before drafting or reviewing the bibliographic review; do not infer service-supplied status from the request alone.",
        "- These are scientific-prose rules; do not apply them as code-writing rules.",
    ]
    return "\n".join(
        [f"<!-- {bid}:start -->", "# Writing Instructions", "", *body, f"<!-- {bid}:end -->"]
    )


def writing_router_actions(
    root: Path,
    manifests: dict[str, Any],
    agents: list[AgentTarget],
    actions: list[dict[str, Any]],
    state: dict[str, Any],
) -> list[dict[str, Any]]:
    planned: list[dict[str, Any]] = []
    for target in agents:
        if target.name not in WRITING_ROUTER_TARGETS:
            continue
        touched = any(
            action.get("agent") == target.name
            and action.get("artifact_type") == "instruction-doc"
            and action.get("artifact_name") in WRITING_DOCS
            for action in actions
        )
        if not touched:
            continue
        block = writing_router_block(root, manifests, target)
        classification = classify_block(target.instructions_file, "writing-instructions")
        current = current_block(target.instructions_file, "writing-instructions")
        router_state = managed_state_artifact_for(
            state,
            agent=target.name,
            path=target.instructions_file,
            artifact_type="instruction-block",
            artifact_id="instruction-block:writing-instructions",
        )
        expected_block = router_state.get("managed_block") if router_state else None
        unchanged_managed_router = (
            router_state is not None
            and classification == "managed"
            and expected_block is not None
            and current is not None
            and current.strip() == str(expected_block).strip()
        )
        operation = "upsert"
        reason = None
        if projected_writing_docs_are_exact(manifests, target, actions):
            if classification == "conflict":
                operation = "skip"
                reason = "managed writing-instructions block is malformed or duplicated"
            elif unchanged_managed_router and writing_document_mutation_planned(
                manifests, target, actions
            ):
                pre_action = writing_router_action(
                    target,
                    str(expected_block),
                    classification,
                    "remove-managed-block",
                    router_state,
                    phase="pre",
                )
                planned.append(pre_action)
                planned.append(
                    writing_router_action(
                        target,
                        block,
                        "missing",
                        "upsert",
                        None,
                        phase="post",
                    )
                )
                continue
            elif classification == "managed" and current == block:
                operation = "noop"
        else:
            if classification == "missing" and router_state is None:
                continue
            if not unchanged_managed_router:
                operation = "skip"
                reason = "existing writing-instructions block is not an unchanged managed block"
            else:
                operation = "remove-managed-block"
                block = str(expected_block)
        action = writing_router_action(
            target,
            block,
            classification,
            operation,
            router_state,
            phase="pre" if operation == "remove-managed-block" else "post",
        )
        if reason is not None:
            action["reason"] = reason
        planned.append(action)
    return planned


def writing_document_mutation_planned(
    manifests: dict[str, Any],
    target: AgentTarget,
    actions: list[dict[str, Any]],
) -> bool:
    mutating = {"create", "update", "backup-replace", "migrate-install"}
    expected_paths = {
        os.path.normcase(os.path.abspath(path))
        for path, _, _ in expected_writing_files(manifests, target).values()
    }
    return any(
        action.get("agent") == target.name
        and action.get("artifact_type") == "instruction-doc"
        and os.path.normcase(os.path.abspath(str(action.get("path", "")))) in expected_paths
        and action.get("operation") in mutating
        for action in actions
    )


def writing_router_action(
    target: AgentTarget,
    content: str,
    classification: str,
    operation: str,
    router_state: dict[str, Any] | None,
    *,
    phase: str,
) -> dict[str, Any]:
    action = {
        "kind": "managed-block",
        "agent": target.name,
        "skill": "writing-instructions",
        "path": str(target.instructions_file),
        "block_id": block_id("writing-instructions"),
        "content": content,
        "classification": classification,
        "operation": operation,
        "artifact_type": "instruction-block",
        "artifact_id": "instruction-block:writing-instructions",
        "artifact_name": "writing-instructions",
        "current_signature": artifact_signature(target.instructions_file),
        "router_phase": phase,
    }
    if operation == "remove-managed-block" and router_state is not None:
        action["delete_instruction_file_if_empty"] = bool(router_state.get("created_file"))
    return action


def visible_skill_paths(target: AgentTarget) -> set[Path]:
    paths: set[Path] = set()
    for directory in (target.skills_dir, *target.legacy_skills_dirs, *target.optional_skills_dirs):
        if not directory.exists() or not directory.is_dir():
            continue
        paths.update(path for path in directory.rglob("SKILL.md") if path.is_file())
        paths.update(path for path in directory.glob("*.md") if path.is_file())
    return paths


def projected_retired_writing_consumers(
    target: AgentTarget,
    actions: list[dict[str, Any]],
) -> list[str]:
    projected = {
        os.path.normcase(os.path.abspath(action["path"])): str(action.get("content", ""))
        for action in actions
        if action.get("agent") == target.name
        and action.get("artifact_type") == "skill-file"
        and action.get("operation") in {"create", "update", "backup-replace", "migrate-install"}
    }
    consumers: list[str] = []
    for path in visible_skill_paths(target):
        key = os.path.normcase(os.path.abspath(path))
        try:
            text = projected[key] if key in projected else path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            consumers.append(str(path))
            continue
        if f"{RETIRED_WRITING_DOC}.md" in text:
            consumers.append(str(path))
    return sorted(set(consumers))


def retired_writing_document_actions(
    root: Path,
    manifests: dict[str, Any],
    agents: list[AgentTarget],
    actions: list[dict[str, Any]],
    state: dict[str, Any],
) -> list[dict[str, Any]]:
    planned: list[dict[str, Any]] = []
    for target in agents:
        touched = any(
            action.get("agent") == target.name
            and action.get("artifact_type") == "instruction-doc"
            and action.get("artifact_name") in WRITING_DOCS
            for action in actions
        )
        if not touched or not projected_writing_docs_are_exact(manifests, target, actions):
            continue
        consumers = projected_retired_writing_consumers(target, actions)
        records = [
            item
            for item in state.get("artifacts", [])
            if isinstance(item, dict)
            and item.get("agent") == target.name
            and item.get("artifact_type") == "instruction-doc"
            and item.get("artifact_id") == f"instruction-doc:{RETIRED_WRITING_DOC}"
            and item.get("artifact_name") == RETIRED_WRITING_DOC
            and item.get("managed") is True
        ]
        allowed_paths = retired_writing_allowed_paths(root, target)
        recorded_paths: set[Path] = set()
        historical_signatures: list[dict[str, Any]] = []
        for record in records:
            path = Path(str(record.get("artifact", "")))
            recorded_paths.add(path)
            historical_signatures.extend(recorded_file_signatures(record))
            planned.append(
                retired_writing_removal_action(
                    target,
                    path,
                    record.get("installed_signature"),
                    consumers,
                    path in allowed_paths,
                    "managed",
                )
            )

        # Antigravity's vendor migration copied the old plugin tree before the
        # retired artifact disappeared from the manifest.  The copied file has
        # no current-path state record, so admit it only when its fixed target
        # path and bytes match a historical signature recorded for this exact
        # retired artifact.
        for path in sorted(allowed_paths - recorded_paths):
            current = artifact_signature(path)
            if current.get("kind") != "file":
                continue
            if not any(signatures_match(current, signature) for signature in historical_signatures):
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if MANAGED_MARKER not in text:
                continue
            planned.append(
                retired_writing_removal_action(
                    target,
                    path,
                    current,
                    consumers,
                    True,
                    "managed-migration",
                )
            )
    return planned


def retired_writing_allowed_paths(root: Path, target: AgentTarget) -> set[Path]:
    paths = {target.target_dir_for("instruction-doc") / f"{RETIRED_WRITING_DOC}.md"}
    if target.name == "antigravity":
        legacy_plugin = antigravity_legacy_plugin_dir(root)
        if legacy_plugin is not None:
            paths.add(legacy_plugin / "rules" / f"{RETIRED_WRITING_DOC}.md")
    return paths


def recorded_file_signatures(record: dict[str, Any]) -> list[dict[str, Any]]:
    signatures: list[dict[str, Any]] = []
    current: dict[str, Any] | None = record
    while isinstance(current, dict):
        signature = current.get("installed_signature")
        if isinstance(signature, dict) and signature.get("kind") == "file":
            signatures.append(signature)
        previous = current.get("previous_state_artifact")
        current = previous if isinstance(previous, dict) else None
    return signatures


def retired_writing_removal_action(
    target: AgentTarget,
    path: Path,
    installed_signature: dict[str, Any] | None,
    consumers: list[str],
    allowed_path: bool,
    classification: str,
) -> dict[str, Any]:
    current_signature = artifact_signature(path)
    operation = "remove-obsolete"
    reason = "retired writing document superseded by the canonical four-document set"
    if not allowed_path:
        operation = "skip"
        classification = "conflict"
        reason = "retired writing document path is outside the target's fixed writing directories"
    elif current_signature.get("kind") != "file":
        operation = "skip"
        classification = "conflict"
        reason = "retired writing document is not a regular file"
    elif not signatures_match(current_signature, installed_signature):
        operation = "skip"
        classification = "conflict"
        reason = "retired writing document changed since install"
    elif consumers:
        operation = "skip"
        classification = "conflict"
        reason = "retired writing document still has live skill consumers"
    return {
        "kind": "managed-file-remove",
        "agent": target.name,
        "skill": "writing-instructions",
        "path": str(path),
        "classification": classification,
        "operation": operation,
        "artifact_type": "instruction-doc",
        "artifact_id": f"instruction-doc:{RETIRED_WRITING_DOC}",
        "artifact_name": RETIRED_WRITING_DOC,
        "installed_signature": installed_signature,
        "current_signature": current_signature,
        "retired_artifact": True,
        "reason": reason,
        "blocked_consumers": consumers,
    }


def artifact_target_path(
    agent: AgentTarget,
    artifact_type: str,
    name: str,
    spec: dict[str, Any],
) -> Path:
    target_dir = agent.target_dir_for(artifact_type)
    if artifact_type == "agent-persona":
        if agent.name == "copilot":
            return target_dir / f"{name}.agent.md"
        suffix = ".toml" if agent.name == "codex" else ".md"
        return target_dir / f"{name}{suffix}"
    if artifact_type == "entrypoint-alias":
        return target_dir / f"{name}.md"
    return target_dir / spec["source"]


def backing_skill_available(
    agent: AgentTarget,
    skill: str,
    skill_specs: dict[str, Any],
    skill_actions: dict[tuple[str, str], dict[str, Any]],
) -> bool:
    action = skill_actions.get((agent.name, skill))
    if action and skill_action_is_active(action):
        return True
    path = agent.skill_file_for(skill)
    if not path.exists():
        return False
    if not path.is_file() and not path.is_symlink():
        return False
    source_path = canonical_skill_path(skill)
    if path.is_symlink() and source_path.exists() and path.resolve() == source_path.resolve():
        return True
    current = path.read_text(encoding="utf-8", errors="replace")
    if MANAGED_MARKER in current:
        return True
    return sha256_text(current) == sha256_text(render_skill_md(skill, skill_specs[skill], agent.name))


def support_file_actions(
    agent: AgentTarget,
    skill: str,
    adopt: bool,
    backup_replace: bool,
    install_mode: str,
    manifests: dict[str, Any],
    platform: str | None = None,
    state: dict[str, Any] | None = None,
    preserve_managed_drift: bool = False,
) -> list[dict[str, Any]]:
    if install_mode == "reference":
        return []
    canonical_dir = canonical_skill_dir(skill)
    if not canonical_dir.exists():
        return []
    if agent.name == "openclaw":
        return openclaw_support_file_actions(agent, skill, canonical_dir)
    actions: list[dict[str, Any]] = []
    for source in sorted(canonical_dir.rglob("*")):
        if not source.is_file() or source.name == "SKILL.md":
            continue
        relative = source.relative_to(canonical_dir)
        try:
            raw = source.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        content = render_support_file(raw, agent.name, str(relative).replace("\\", "/"))
        path = agent.support_dir_for(skill) / relative
        platform_reason = support_file_platform_block_reason(relative, platform)
        if platform_reason is not None:
            declared_exclusion = support_file_platform_exclusion_declared(
                manifests,
                skill,
                relative,
                platform,
            )
            actions.append(
                blocked_file_action(
                    agent=agent.name,
                    skill=skill,
                    path=path,
                    artifact_type="skill-support-file",
                    reason=platform_reason,
                    install_mode=install_mode,
                    source_path=source,
                    declared_exclusion=declared_exclusion,
                    exclusion_code=(
                        "platform-inapplicable-support-file"
                        if declared_exclusion
                        else None
                    ),
                )
            )
            continue
        actions.append(
            classify_file_action(
                agent=agent.name,
                skill=skill,
                path=path,
                content=content,
                artifact_type="skill-support-file",
                adopt=adopt,
                backup_replace=backup_replace,
                install_mode=install_mode,
                source_path=source,
                previous_state_artifact=managed_state_artifact_for(
                    state or {},
                    agent=agent.name,
                    path=path,
                    artifact_type="skill-support-file",
                ),
                preserve_managed_drift=preserve_managed_drift,
            )
        )
    return actions


def support_file_platform_block_reason(relative: Path, platform: str | None = None) -> str | None:
    platform_name = current_platform(platform)
    suffix = relative.suffix.lower()
    if platform_name == "windows" and suffix == ".sh":
        return "POSIX shell support file is not installed for Windows targets"
    if platform_name in {"linux", "macos", "wsl"} and suffix in {".bat", ".cmd", ".ps1"}:
        return "Windows support file is not installed for POSIX targets"
    return None


def support_file_platform_exclusion_declared(
    manifests: dict[str, Any],
    skill: str,
    relative: Path,
    platform: str | None = None,
) -> bool:
    skill_spec = manifests.get("skills", {}).get("skills", {}).get(skill, {})
    declarations = skill_spec.get("neutral_platform_support_files", {})
    if not isinstance(declarations, dict):
        return False
    declared_paths = declarations.get(current_platform(platform), [])
    if not isinstance(declared_paths, list):
        return False
    relative_text = str(relative).replace("\\", "/")
    return relative_text in declared_paths


def openclaw_support_file_actions(
    agent: AgentTarget,
    skill: str,
    canonical_dir: Path,
) -> list[dict[str, Any]]:
    actions: list[dict[str, Any]] = []
    for source in sorted(canonical_dir.rglob("*")):
        if not source.is_file() or source.name == "SKILL.md":
            continue
        relative = source.relative_to(canonical_dir)
        actions.append(
            blocked_file_action(
                agent=agent.name,
                skill=skill,
                path=agent.skills_dir / skill / relative,
                artifact_type="skill-support-file",
                reason="OpenClaw support file lacks target-support-file manifest metadata",
                install_mode="copy",
                source_path=source,
            )
        )
    return actions


def skill_content_for_mode(
    skill: str,
    spec: dict[str, Any],
    agent: str,
    install_mode: str,
    source_path: Path,
    antigravity_dirs: tuple[str, str] | None = None,
    home_root: Path | None = None,
) -> str:
    if install_mode == "reference" and source_path.exists():
        return render_reference_skill_md(
            skill,
            spec,
            agent,
            source_path,
            antigravity_dirs,
            home_root=home_root,
        )
    return render_skill_md(skill, spec, agent, antigravity_dirs)


def antigravity_note_dirs(root: Path, agent: AgentTarget) -> tuple[str, str] | None:
    """Home-relative paths for the runtime note rendered into Antigravity skill files.

    The vendor's migration moves both managed trees, so a fixed literal names the
    directory this same run empties.  The paths are written home-relative rather
    than absolute because an installed file carrying the user's real home is a
    leak, and ``verify`` checks each installed file for exactly that; a tree that
    somehow resolves outside the home yields ``None`` and the note falls back to
    describing the unmigrated layout.
    """
    if agent.name != "antigravity":
        return None
    plugin_dir = agent.artifact_dirs.get("plugin")
    if plugin_dir is None:
        return None
    try:
        return (
            "~/" + agent.skills_dir.relative_to(root).as_posix() + "/",
            "~/" + plugin_dir.relative_to(root).as_posix() + "/",
        )
    except ValueError:
        return None


def blocked_file_action(
    agent: str,
    skill: str,
    path: Path,
    artifact_type: str,
    reason: str,
    install_mode: str = "copy",
    source_path: Path | None = None,
    declared_exclusion: bool = False,
    exclusion_code: str | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "kind": "file",
        "agent": agent,
        "skill": skill,
        "path": str(path),
        "classification": "blocked",
        "operation": "skip",
        "artifact_type": artifact_type,
        "install_mode": install_mode,
        "reason": reason,
    }
    if source_path is not None:
        result["source_path"] = str(source_path)
        result["canonical_source_sha256"] = sha256_file(source_path)
    if declared_exclusion:
        result["declared_exclusion"] = True
        result["exclusion_code"] = exclusion_code
    return result


def classify_file_action(
    agent: str,
    skill: str,
    path: Path,
    content: str,
    artifact_type: str,
    adopt: bool,
    backup_replace: bool,
    legacy_path: Path | None = None,
    migrate: bool = False,
    install_mode: str = "copy",
    source_path: Path | None = None,
    fallback_content: str | None = None,
    mode_reason: str | None = None,
    capability_evidence: dict[str, Any] | None = None,
    previous_state_artifact: dict[str, Any] | None = None,
    preserve_managed_drift: bool = False,
) -> dict[str, Any]:
    can_symlink = install_mode == "symlink" and source_path is not None
    expected_hash = sha256_file(source_path) if can_symlink else sha256_text(content)
    current_hash = None
    reason = None
    if not path.exists() and not path.is_symlink():
        if legacy_path is not None:
            classification = "legacy"
            operation = "migrate-install" if migrate else "skip"
        else:
            classification = "missing"
            operation = "create"
    else:
        is_canonical_symlink = (
            source_path is not None
            and path.is_symlink()
            and path.resolve() == source_path.resolve()
        )
        if can_symlink and is_canonical_symlink:
            classification = "managed"
            operation = "noop"
        elif install_mode != "symlink" and is_canonical_symlink:
            classification = "managed"
            operation = "update"
        elif path.is_symlink():
            classification = "conflict" if backup_replace else "unmanaged"
            operation = "backup-replace" if backup_replace else "skip"
            reason = "target path is an unmanaged symlink"
        elif path.is_dir():
            classification = "conflict"
            operation = "skip"
            reason = "target path is a directory"
        elif not path.is_file():
            classification = "conflict"
            operation = "skip"
            reason = "target path is not a regular file"
        else:
            current_hash = sha256_file(path)
            current = path.read_text(encoding="utf-8", errors="replace")
            current_hash = sha256_text(current)
            current_signature = artifact_signature(path)
            if install_mode != "symlink" and current_hash == expected_hash:
                classification = "managed"
                operation = "noop"
            elif previous_state_artifact is not None and preserve_managed_drift:
                if signatures_match(
                    current_signature,
                    previous_state_artifact.get("installed_signature"),
                ):
                    classification = "managed"
                    operation = "update"
                elif backup_replace:
                    classification = "conflict"
                    operation = "backup-replace"
                    reason = "managed target changed since install"
                else:
                    classification = "conflict"
                    operation = "skip"
                    reason = "managed target changed since install"
            elif MANAGED_MARKER in current and not (
                artifact_type == "instruction-doc" and path.name == WRITING_SCHEMA.name
            ):
                classification = "managed"
                operation = "update"
            elif previous_state_artifact is not None:
                classification = "managed"
                operation = "update"
            elif adopt:
                classification = "unmanaged"
                operation = "adopt"
            elif backup_replace:
                classification = "conflict"
                operation = "backup-replace"
            else:
                classification = "unmanaged"
                operation = "skip"
    if expected_hash is None:
        expected_hash = sha256_text(content)
    result = {
        "kind": "file",
        "agent": agent,
        "skill": skill,
        "path": str(path),
        "content": content,
        "expected_hash": expected_hash,
        "current_hash": current_hash if path.exists() else None,
        "classification": classification,
        "operation": operation,
        "artifact_type": artifact_type,
        "install_mode": install_mode,
        "mode_reason": mode_reason,
        "capability_evidence": capability_evidence,
        "current_signature": artifact_signature(path),
    }
    if source_path is not None:
        result["source_path"] = str(source_path)
        result["canonical_source_sha256"] = sha256_file(source_path)
    if install_mode == "symlink":
        result["fallback_mode"] = "reference" if artifact_type == "skill-file" else "copy"
        if fallback_content is not None:
            result["fallback_content"] = fallback_content
    if legacy_path is not None:
        result["legacy_path"] = str(legacy_path)
    if reason is not None:
        result["reason"] = reason
    return result


def managed_state_artifact_for(
    state: dict[str, Any],
    *,
    agent: str,
    path: Path,
    artifact_type: str | None = None,
    artifact_id: str | None = None,
) -> dict[str, Any] | None:
    target_key = os.path.normcase(os.path.abspath(path))
    for item in state.get("artifacts", []):
        if not isinstance(item, dict) or item.get("managed") is not True:
            continue
        if item.get("agent") != agent:
            continue
        artifact = item.get("artifact")
        if not isinstance(artifact, str) or os.path.normcase(os.path.abspath(artifact)) != target_key:
            continue
        if artifact_type is not None and item.get("artifact_type") != artifact_type:
            continue
        if artifact_id is not None and item.get("artifact_id") != artifact_id:
            continue
        return item
    return None


def managed_state_skill_block_for(
    state: dict[str, Any],
    *,
    agent: str,
    path: Path,
    skill: str,
) -> dict[str, Any] | None:
    target_key = os.path.normcase(os.path.abspath(path))
    for item in state.get("artifacts", []):
        if not isinstance(item, dict) or item.get("managed") is not True:
            continue
        if item.get("agent") != agent or item.get("skill") != skill:
            continue
        if item.get("artifact_type") != "instruction-block":
            continue
        artifact = item.get("artifact")
        if isinstance(artifact, str) and os.path.normcase(os.path.abspath(artifact)) == target_key:
            return item
    return None


def find_legacy_skill(
    agent: AgentTarget,
    skill: str,
    manifests: dict[str, Any],
    claimed_paths: frozenset[Path] = frozenset(),
) -> Path | None:
    """Locate a file left behind under one of ``skill``'s former names.

    ``claimed_paths`` names the artifacts this same plan installs for this agent.
    A legacy name and an artifact name can land on one path where a target keeps
    skills and artifacts in a single flat directory, and there the file found is
    not a leftover at all but something the run just wrote: removing it deletes a
    live artifact and leaves its state record pointing at nothing.  A path the
    plan owns is therefore never legacy.
    """
    aliases = manifests["skills"].get("legacy_aliases", {}).get(skill, [])
    for name in aliases:
        candidate = agent.skill_file_for(name)
        if candidate.exists() and candidate not in claimed_paths:
            return candidate
    names = [skill, *aliases]
    for skills_dir in agent.legacy_skills_dirs:
        for name in names:
            if agent.skill_file_layout == "flat-md":
                candidate = skills_dir / f"{name}.md"
            else:
                candidate = skills_dir / name / "SKILL.md"
            if candidate.exists() and candidate not in claimed_paths:
                return candidate
    return None


def planned_artifact_paths(
    agents: list[AgentTarget],
    artifacts: list[tuple[str, str]] | None,
    manifests: dict[str, Any],
) -> dict[str, frozenset[Path]]:
    """Map each agent to the paths the selected artifacts will be installed to."""
    claimed: dict[str, set[Path]] = {agent.name: set() for agent in agents}
    for artifact_type, name in artifacts or []:
        # Management notices are written as a block inside an instructions file
        # rather than to a path of their own, so they claim nothing here.
        if artifact_type == "management-notice":
            continue
        spec = manifests["artifacts"]["artifacts"][artifact_type][name]
        for agent in agents:
            if not artifact_supported_by_agent(artifact_type, spec, agent):
                continue
            claimed[agent.name].add(artifact_target_path(agent, artifact_type, name, spec))
    return {agent_name: frozenset(paths) for agent_name, paths in claimed.items()}


def legacy_removal_action(
    agent: AgentTarget,
    skill: str,
    legacy_path: Path,
    canonical_path: Path,
) -> dict[str, Any]:
    if agent.skill_file_layout == "flat-md":
        return {
            "kind": "managed-file-remove",
            "agent": agent.name,
            "skill": skill,
            "path": str(legacy_path),
            "legacy_path": str(legacy_path),
            "canonical_path": str(canonical_path),
            "classification": "legacy",
            "operation": "remove-obsolete",
            "artifact_type": "legacy-skill-file",
            "installed_signature": artifact_signature(legacy_path),
            "current_signature": artifact_signature(legacy_path),
            "reason": "legacy alias removed after canonical migration",
        }
    return {
        "kind": "legacy-dir",
        "agent": agent.name,
        "skill": skill,
        "path": str(legacy_path.parent),
        "legacy_path": str(legacy_path),
        "canonical_path": str(canonical_path),
        "classification": "legacy",
        "operation": "remove-legacy",
        "artifact_type": "legacy-skill-dir",
        "current_signature": artifact_signature(legacy_path.parent),
        "reason": "legacy alias removed after canonical migration",
    }


def classify_block(path: Path, skill: str) -> str:
    if not path.exists():
        return "missing"
    content = path.read_text(encoding="utf-8", errors="replace")
    start_marker = f"<!-- {block_id(skill)}:start -->"
    end_marker = f"<!-- {block_id(skill)}:end -->"
    start_count = content.count(start_marker)
    end_count = content.count(end_marker)
    if start_count == 1 and end_count == 1 and content.find(start_marker) < content.find(end_marker):
        return "managed"
    if start_count or end_count:
        return "conflict"
    return "missing"


def current_block(path: Path, skill: str) -> str | None:
    if not path.exists():
        return None
    content = path.read_text(encoding="utf-8", errors="replace")
    start_marker = f"<!-- {block_id(skill)}:start -->"
    end_marker = f"<!-- {block_id(skill)}:end -->"
    start = content.find(start_marker)
    if start == -1:
        return None
    end = content.find(end_marker, start)
    if end == -1:
        return None
    return content[start:end + len(end_marker)]


def classify_instruction_block(
    agent: AgentTarget,
    skill: str,
    block: str,
    file_action: dict[str, Any],
    previous_state_artifact: dict[str, Any] | None = None,
    preserve_managed_drift: bool = False,
) -> dict[str, Any]:
    operation = "upsert" if skill_action_is_active(file_action) else "skip"
    reason = None if operation == "upsert" else "skill artifact is not installed or adopted"
    legacy_path = file_action.get("legacy_path")
    if (
        file_action["classification"] == "legacy"
        and file_action["operation"] == "skip"
        and legacy_path
        and Path(legacy_path).parent.name != skill
    ):
        operation = "skip"
        reason = "canonical skill missing; legacy alias not migrated"

    classification = classify_block(agent.instructions_file, skill)
    existing_block = current_block(agent.instructions_file, skill)
    if operation == "upsert" and classification == "conflict":
        operation = "skip"
        reason = "managed instruction block is malformed or duplicated"
    if (
        operation == "upsert"
        and classification == "managed"
        and existing_block is not None
        and existing_block.strip() == block.strip()
    ):
        operation = "noop"
    elif operation == "upsert" and classification == "managed" and preserve_managed_drift:
        previous_block = (
            previous_state_artifact.get("managed_block")
            if previous_state_artifact is not None
            else None
        )
        if previous_block is None or existing_block is None or existing_block.strip() != str(previous_block).strip():
            operation = "skip"
            classification = "conflict"
            reason = "managed instruction block changed since install"

    action = {
        "kind": "managed-block",
        "agent": agent.name,
        "skill": skill,
        "path": str(agent.instructions_file),
        "block_id": block_id(skill),
        "content": block,
        "classification": classification,
        "operation": operation,
        "artifact_type": "instruction-block",
        "current_signature": artifact_signature(agent.instructions_file),
    }
    if reason:
        action["reason"] = reason
    return action


def skill_action_is_active(action: dict[str, Any]) -> bool:
    return action.get("operation") in {
        "create",
        "update",
        "noop",
        "adopt",
        "backup-replace",
        "migrate-install",
    }
