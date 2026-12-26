"""The scope-consent host ask rules, planned and applied through the installer.

The scope-consent runtime renders the ask rules for the seven action groups,
and the planner writes exactly what it renders, only for a target that installs
the scope-consent skill: owned ``permissions.ask`` strings for Claude and
Antigravity, a rules file owned whole for Codex, and managed TOML blocks for
Grok and CodeWhale.  Kimi and OpenCode get a snippet to paste, so the installer
never writes their configs, and Copilot gets nothing.  Every test runs on a
fake root: plan, apply, re-apply, verify, uninstall and rollback.
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from installer.ai_agents_skills.agents import detect_agents, target_for
from installer.ai_agents_skills.apply import apply_plan
from installer.ai_agents_skills.cli import (
    declared_install_exclusion,
    incomplete_install_actions,
    require_complete_install_plan,
)
from installer.ai_agents_skills.lifecycle import rollback, uninstall
from installer.ai_agents_skills.manifest import load_manifests
from installer.ai_agents_skills.planner import (
    SCOPE_CONSENT_BLOCK_EDITED_REASON,
    SCOPE_CONSENT_RULES_SYMLINK_EXCLUSION,
    SCOPE_CONSENT_RULES_USER_TABLE_EXCLUSION,
    SCOPE_CONSENT_SCAFFOLD_RETIRE_REASON,
    build_plan,
    scope_consent_runtime,
)
from installer.ai_agents_skills.render import SCOPE_CONSENT_SKILL
from installer.ai_agents_skills.state import load_state
from installer.ai_agents_skills.target_surfaces import target_surface_for
from installer.ai_agents_skills.verify import verify

try:
    import tomllib
except ImportError:  # Python 3.10
    tomllib = None  # type: ignore[assignment]


NATIVE_WINDOWS_MUTATION_SKIP = unittest.skipIf(
    os.name == "nt",
    "native Windows apply/uninstall/rollback are dry-run-only until handle-bound mutation lands",
)

RUNTIME = scope_consent_runtime()
SKILLS = [SCOPE_CONSENT_SKILL]
RUNTIME_SKILL = "scope-consent-runtime"
ALL_TARGETS = (
    "codex",
    "claude",
    "deepseek",
    "codewhale",
    "copilot",
    "opencode",
    "antigravity",
    "grok",
    "kimi",
    "chatgpt-local-coder",
)
RULE_FILE_TYPES = {"settings-list-merge", "native-rules-file"}

# A settings file the user already filled: permissions of every kind, hooks, and
# one ask rule identical to a string the installer owns.
CLAUDE_USER_SETTINGS: dict[str, Any] = {
    "model": "opus",
    "permissions": {
        "allow": ["Bash(git status)"],
        "ask": ["Bash(rm *)", "Bash(git rebase *)"],
        "deny": ["WebFetch"],
    },
    "hooks": {
        "Stop": [{"hooks": [{"type": "command", "command": "user-stop"}]}],
        "PreToolUse": [{"matcher": "Write", "hooks": [{"type": "command", "command": "fmt"}]}],
    },
}
ANTIGRAVITY_USER_SETTINGS: dict[str, Any] = {
    "theme": "dark",
    "permissions": {
        "allow": ["command(git status)"],
        "ask": ["command(rm)", "command(git rebase)"],
        "deny": ["read_url(*)"],
    },
    "hooks": {"PreToolUse": [{"command": "user-check"}]},
}
USER_SETTINGS = {"claude": CLAUDE_USER_SETTINGS, "antigravity": ANTIGRAVITY_USER_SETTINGS}
IDENTICAL_USER_RULE = {"claude": "Bash(git rebase *)", "antigravity": "command(git rebase)"}


def make_homes(root: Path, agents: tuple[str, ...]) -> None:
    for agent in agents:
        target_for(root, agent).home.mkdir(parents=True, exist_ok=True)


def plan(root: Path, skills: list[str], agents: tuple[str, ...], **kwargs: Any) -> dict:
    kwargs.setdefault("runtime_profile", "none")
    return build_plan(
        root,
        load_manifests(),
        skills,
        detect_agents(root, list(agents)),
        platform="linux",
        requested_agents=list(agents),
        **kwargs,
    )


def install(root: Path, skills: list[str], agents: tuple[str, ...], **kwargs: Any) -> dict:
    return apply_plan(root, plan(root, skills, agents, **kwargs), dry_run=False)


def is_rule_action(action: dict) -> bool:
    if action.get("skill") != SCOPE_CONSENT_SKILL:
        return False
    if action.get("artifact_type") in RULE_FILE_TYPES:
        return True
    return action.get("artifact_type") == "settings-compat-merge" and action.get("managed_id") == RUNTIME.MANAGED_ID


def rule_actions(planned: dict) -> dict[str, dict]:
    """The scope-consent rule action of each agent in a plan or an apply result."""
    found: dict[str, dict] = {}
    for action in planned["actions"]:
        if is_rule_action(action):
            if action["agent"] in found:
                raise AssertionError(f"two rule actions for {action['agent']}")
            found[action["agent"]] = action
    return found


def settings_path(root: Path, agent: str) -> Path:
    return target_for(root, agent).home / "settings.json"


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=4) + "\n", encoding="utf-8")


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def write_local_list(root: Path, data: dict, base: Path | None = None) -> Path:
    environ = {} if base is None else {"XDG_DATA_HOME": str(base)}
    path = RUNTIME.local_config_path(root, environ, "linux")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def without_state(root: Path) -> dict[str, bytes]:
    """Every file under ``root`` outside the installer state, with its bytes."""
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and ".ai-agents-skills" not in path.relative_to(root).parts
    }


class PlanTests(unittest.TestCase):
    def test_each_rule_target_gets_the_form_its_host_enforces(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_homes(root, ALL_TARGETS)

            planned = plan(root, SKILLS, ALL_TARGETS)
            actions = rule_actions(planned)

            # Kimi, OpenCode, Copilot and the targets without a rule format get none.
            self.assertEqual(set(actions), set(RUNTIME.RULE_AGENTS))
            for agent in ("claude", "antigravity"):
                with self.subTest(agent=agent):
                    action = actions[agent]
                    rendered = RUNTIME.render_host_rules(agent, root, platform="linux")
                    self.assertEqual(action["kind"], "json-list-merge")
                    self.assertEqual(action["artifact_type"], "settings-list-merge")
                    self.assertEqual(Path(action["path"]), settings_path(root, agent))
                    self.assertEqual(Path(action["path"]), rendered["path"])
                    self.assertEqual(action["setting_path"], ["permissions", "ask"])
                    self.assertEqual(action["strings"], rendered["rules"])
                    self.assertEqual(action["operation"], "merge")
            codex = actions["codex"]
            self.assertEqual(codex["kind"], "file")
            self.assertEqual(codex["artifact_type"], "native-rules-file")
            self.assertEqual(
                Path(codex["path"]),
                target_for(root, "codex").home / "rules" / RUNTIME.CODEX_RULES_FILE_NAME,
            )
            self.assertEqual(codex["content"], RUNTIME.rules_for("codex", root, platform="linux"))
            self.assertEqual(codex["operation"], "create")
            for agent, name in (("grok", "config.toml"), ("codewhale", "permissions.toml")):
                with self.subTest(agent=agent):
                    action = actions[agent]
                    self.assertEqual(action["kind"], "toml-merge")
                    self.assertEqual(action["artifact_type"], "settings-compat-merge")
                    self.assertEqual(action["managed_id"], RUNTIME.MANAGED_ID)
                    self.assertEqual(Path(action["path"]), target_for(root, agent).home / name)
                    self.assertEqual(action["body"], RUNTIME.rules_for(agent, root, platform="linux"))
                    self.assertEqual(action["operation"], "merge")
            # Antigravity's settings.json goes to the merge, not to the scaffold.
            self.assertFalse(any(action.get("artifact_type") == "settings-file" for action in planned["actions"]))
            # Neither secret-bearing config is a target of any action.
            paths = {Path(action["path"]) for action in planned["actions"] if action.get("path")}
            self.assertNotIn(target_for(root, "kimi").home / "config.toml", paths)
            self.assertNotIn(target_for(root, "opencode").home / "opencode.json", paths)

    def test_nothing_is_planned_without_the_skill(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_homes(root, ALL_TARGETS)

            planned = plan(root, ["zotero"], ALL_TARGETS)

            self.assertEqual(rule_actions(planned), {})
            self.assertFalse(any(action["kind"] == "json-list-merge" for action in planned["actions"]))
            scaffold = [action for action in planned["actions"] if action.get("artifact_type") == "settings-file"]
            self.assertEqual([Path(action["path"]) for action in scaffold], [settings_path(root, "antigravity")])

    def test_the_runtime_skill_alone_plans_its_files_and_no_rule(self) -> None:
        # The rules follow the scope-consent skill only; the runtime skill
        # brings its own files and no rule.
        agents = tuple(RUNTIME.RULE_AGENTS)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_homes(root, agents)

            planned = plan(root, [RUNTIME_SKILL], agents, runtime_profile="auto")

            rule_types = RULE_FILE_TYPES | {"settings-compat-merge"}
            self.assertFalse([
                action
                for action in planned["actions"]
                if action.get("skill") == SCOPE_CONSENT_SKILL and action.get("artifact_type") in rule_types
            ])
            runtime_files = [
                action
                for action in planned["actions"]
                if action.get("artifact_type") == "runtime-file"
                and str(action.get("source_relpath", "")).startswith(f"skills/{RUNTIME_SKILL}/")
            ]
            self.assertTrue(runtime_files)
            self.assertEqual({action["skill"] for action in runtime_files}, {RUNTIME_SKILL})

    def test_the_skill_alone_plans_the_rules_and_no_runtime_file(self) -> None:
        agents = tuple(RUNTIME.RULE_AGENTS)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_homes(root, agents)

            planned = plan(root, SKILLS, agents, runtime_profile="auto")

            self.assertEqual(set(rule_actions(planned)), set(agents))
            self.assertFalse([action for action in planned["actions"] if action.get("artifact_type") == "runtime-file"])

    def test_private_folders_and_switched_off_groups_come_only_from_the_local_list(self) -> None:
        agents = tuple(RUNTIME.RULE_AGENTS)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_homes(root, agents)
            home = root.as_posix()

            before = rule_actions(plan(root, SKILLS, agents))
            self.assertFalse([rule for rule in before["claude"]["strings"] if rule.startswith("Read(")])
            self.assertIn("Edit(TASKS.md)", before["claude"]["strings"])

            data = {"private_folders": ["~/Private", "/srv/vault"], "disabled_groups": ["task-plan-files"]}
            write_local_list(root, data)
            after = rule_actions(plan(root, SKILLS, agents))

            claude = after["claude"]["strings"]
            for rule in ("Read(~/Private/**)", "Edit(~/Private/**)", "Read(//srv/vault/**)", "Edit(//srv/vault/**)"):
                self.assertIn(rule, claude)
            self.assertNotIn("Edit(TASKS.md)", claude)
            antigravity = after["antigravity"]["strings"]
            self.assertIn(f"read_file({home}/Private)", antigravity)
            self.assertIn("write_file(/srv/vault)", antigravity)
            self.assertIn(f"Read({home}/Private/**)", after["grok"]["body"])
            config = RUNTIME.validate_local_config(data)
            for agent in agents:
                with self.subTest(agent=agent):
                    expected = RUNTIME.rules_for(agent, root, config, platform="linux")
                    action = after[agent]
                    planned_rules = action.get("strings", action.get("content", action.get("body")))
                    self.assertEqual(planned_rules, expected)

    def test_an_invalid_local_list_changes_no_rule(self) -> None:
        agents = tuple(RUNTIME.RULE_AGENTS)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_homes(root, agents)
            write_local_list(root, {"private_folders": ["relative/folder"]})

            planned = plan(root, SKILLS, agents)
            actions = rule_actions(planned)

            self.assertEqual(set(actions), set(agents))
            for agent, action in actions.items():
                with self.subTest(agent=agent):
                    self.assertEqual(action["operation"], "skip")
                    self.assertEqual(action["classification"], "conflict")
                    self.assertIn("local list is invalid", action["reason"])
            apply_plan(root, planned, dry_run=True)

    @unittest.skipIf(
        os.name == "nt",
        "the plan is Linux-shaped, so XDG_DATA_HOME must be a POSIX path; the Windows "
        "LOCALAPPDATA lookup is covered in test_scope_consent_runtime",
    )
    def test_a_data_folder_inside_the_root_moves_the_local_list(self) -> None:
        agents = ("claude",)
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as elsewhere:
            root = Path(tmp)
            make_homes(root, agents)
            inside = root / "data"
            write_local_list(root, {"private_folders": ["~/Inside"]}, base=inside)
            write_local_list(root, {"private_folders": ["~/Outside"]}, base=Path(elsewhere))
            write_local_list(root, {"private_folders": ["~/Default"]})

            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(inside)}):
                moved = rule_actions(plan(root, SKILLS, agents))["claude"]["strings"]
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(elsewhere)}):
                outside = rule_actions(plan(root, SKILLS, agents))["claude"]["strings"]

            self.assertIn("Read(~/Inside/**)", moved)
            self.assertNotIn("Read(~/Default/**)", moved)
            # A data folder outside the selected root is not this root's.
            self.assertIn("Read(~/Default/**)", outside)
            self.assertNotIn("Read(~/Outside/**)", outside)

    def test_the_surface_table_names_the_targets_the_runtime_serves(self) -> None:
        mechanisms = {
            "claude": "json-list-merge",
            "antigravity": "json-list-merge",
            "codex": "copy",
            "grok": "toml-merge",
            "codewhale": "toml-merge",
        }
        self.assertEqual(set(mechanisms), set(RUNTIME.RULE_AGENTS))
        for agent, mechanism in mechanisms.items():
            row = target_surface_for(agent, "scope-consent-ask-rules")
            self.assertIsNotNone(row, agent)
            self.assertEqual((row.support, row.mechanism), ("supported", mechanism), agent)
        for agent in RUNTIME.SNIPPET_AGENTS:
            row = target_surface_for(agent, "scope-consent-ask-rules")
            self.assertIsNotNone(row, agent)
            self.assertEqual((row.support, row.mechanism), ("manual", "unsupported"), agent)
            self.assertIn(f"snippet {agent}", row.notes)
        copilot = target_surface_for("copilot", "scope-consent-ask-rules")
        self.assertIsNotNone(copilot)
        self.assertEqual(copilot.support, "unsupported")

    def test_a_windows_target_gets_no_absolute_home_path(self) -> None:
        # A WSL apply to a Windows profile plans for a root such as /mnt/c/Users/...
        # and Windows hosts would never match such paths, so none is written.
        agents = ("claude", "antigravity", "grok", "codewhale")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "mnt" / "c" / "Users" / "agent"
            make_homes(root, agents)
            planned = build_plan(
                root,
                load_manifests(),
                SKILLS,
                detect_agents(root, list(agents)),
                platform="windows",
                requested_agents=list(agents),
                runtime_profile="none",
            )
            actions = rule_actions(planned)
            home = root.as_posix()
            self.assertFalse([rule for rule in actions["antigravity"]["strings"] if home in rule])
            self.assertTrue([rule for rule in actions["antigravity"]["strings"] if rule.startswith("command(")])
            for agent in ("grok", "codewhale"):
                with self.subTest(agent=agent):
                    self.assertNotIn(home, actions[agent]["body"])
                    self.assertEqual(
                        actions[agent]["body"], RUNTIME.rules_for(agent, root, platform="windows")
                    )
            self.assertEqual(actions["claude"]["strings"], RUNTIME.rules_for("claude", root, platform="linux"))


@NATIVE_WINDOWS_MUTATION_SKIP
class JsonSettingsRoundTripTests(unittest.TestCase):
    def test_the_users_settings_survive_install_reapply_uninstall_and_rollback(self) -> None:
        for agent in ("claude", "antigravity"):
            with self.subTest(agent=agent), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                make_homes(root, (agent,))
                settings = settings_path(root, agent)
                original = USER_SETTINGS[agent]
                write_json(settings, original)
                owned = RUNTIME.rules_for(agent, root)
                identical = IDENTICAL_USER_RULE[agent]
                self.assertIn(identical, owned)

                install(root, SKILLS, (agent,))
                data = read_json(settings)
                user_ask = original["permissions"]["ask"]
                ask = data["permissions"]["ask"]
                self.assertEqual(ask[: len(user_ask)], user_ask)
                self.assertEqual(ask.count(identical), 1)
                self.assertEqual(set(ask), {*user_ask, *owned})
                for key in ("allow", "deny"):
                    self.assertEqual(data["permissions"][key], original["permissions"][key])
                self.assertEqual(data["hooks"], original["hooks"])
                self.assertEqual(verify(root)["status"], "ok")

                installed = settings.read_bytes()
                again = plan(root, SKILLS, (agent,))
                self.assertEqual(rule_actions(again)[agent]["operation"], "noop")
                apply_plan(root, again, dry_run=False)
                self.assertEqual(settings.read_bytes(), installed)

                removed = owned[-1]
                self.assertNotEqual(removed, identical)
                data["permissions"]["ask"].remove(removed)
                write_json(settings, data)
                third = plan(root, SKILLS, (agent,))
                action = rule_actions(third)[agent]
                self.assertEqual(action["operation"], "noop")
                self.assertEqual(action["user_removed"], [removed])
                self.assertIn(removed, action["reason"])
                result = apply_plan(root, third, dry_run=False)
                self.assertEqual(rule_actions(result)[agent]["user_removed"], [removed])
                self.assertNotIn(removed, read_json(settings)["permissions"]["ask"])
                self.assertEqual(verify(root)["status"], "ok")

                uninstall(root, dry_run=False)
                self.assertEqual(read_json(settings), original)
                self.assertEqual(verify(root)["status"], "no-managed-artifacts")

                result = install(root, SKILLS, (agent,))
                self.assertNotEqual(read_json(settings), original)
                rollback(root, run_id=result["run_id"], dry_run=False)
                self.assertEqual(read_json(settings), original)

    def test_a_settings_file_the_install_created_is_removed_again(self) -> None:
        for agent in ("claude", "antigravity"):
            with self.subTest(agent=agent), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                make_homes(root, (agent,))
                settings = settings_path(root, agent)
                baseline = without_state(root)

                install(root, SKILLS, (agent,))
                self.assertEqual(read_json(settings), {"permissions": {"ask": RUNTIME.rules_for(agent, root)}})
                types = {item.get("artifact_type") for item in load_state(root)["artifacts"]}
                self.assertIn("settings-list-merge", types)
                self.assertNotIn("settings-file", types)
                self.assertEqual(verify(root)["status"], "ok")
                uninstall(root, dry_run=False)
                self.assertFalse(settings.exists())
                self.assertEqual(without_state(root), baseline)

                result = install(root, SKILLS, (agent,))
                self.assertTrue(settings.exists())
                rollback(root, run_id=result["run_id"], dry_run=False)
                self.assertFalse(settings.exists())
                self.assertEqual(without_state(root), baseline)

    def test_a_later_plan_without_the_skill_leaves_the_owned_settings_file_to_the_merge(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_homes(root, ("antigravity",))
            settings = settings_path(root, "antigravity")
            install(root, SKILLS, ("antigravity",))
            installed = settings.read_bytes()

            later = plan(root, ["zotero"], ("antigravity",))
            self.assertEqual(rule_actions(later), {})
            self.assertFalse(any(action.get("artifact_type") == "settings-file" for action in later["actions"]))
            apply_plan(root, later, dry_run=False)
            self.assertEqual(settings.read_bytes(), installed)
            self.assertEqual(verify(root)["status"], "ok")

    def test_claude_settings_shared_with_the_autoloop_hook_leave_nothing_behind(self) -> None:
        skills = [SCOPE_CONSENT_SKILL, "autonomous-research-loop-runtime"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_homes(root, ("claude",))
            settings = settings_path(root, "claude")
            baseline = without_state(root)

            result = install(root, skills, ("claude",), runtime_profile="auto")
            types = [action.get("artifact_type") for action in result["actions"]]
            self.assertIn("settings-hook-merge", types)
            self.assertIn("settings-list-merge", types)
            data = read_json(settings)
            self.assertIn("Stop", data["hooks"])
            self.assertEqual(data["permissions"]["ask"], RUNTIME.rules_for("claude", root))
            self.assertEqual(verify(root)["status"], "ok")

            # The merge that created the file goes first; the last one deletes it.
            uninstall(root, skills={SCOPE_CONSENT_SKILL}, dry_run=False)
            self.assertNotIn("permissions", read_json(settings))
            uninstall(root, dry_run=False)
            self.assertFalse(settings.exists())
            self.assertEqual(without_state(root), baseline)

            result = install(root, skills, ("claude",), runtime_profile="auto")
            rollback(root, run_id=result["run_id"], dry_run=False)
            self.assertFalse(settings.exists())
            self.assertEqual(without_state(root), baseline)


@NATIVE_WINDOWS_MUTATION_SKIP
class AntigravityScaffoldUpgradeTests(unittest.TestCase):
    """An earlier install left Antigravity's settings.json as a whole-file scaffold record."""

    def artifact_types(self, root: Path) -> list[str]:
        return [str(item.get("artifact_type")) for item in load_state(root)["artifacts"]]

    def test_a_scaffold_the_installer_created_is_retired_and_still_deleted_on_uninstall(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_homes(root, ("antigravity",))
            settings = settings_path(root, "antigravity")
            baseline = without_state(root)

            install(root, ["zotero"], ("antigravity",))
            self.assertEqual(settings.read_text(encoding="utf-8"), "{}\n")
            self.assertIn("settings-file", self.artifact_types(root))

            planned = plan(root, SKILLS, ("antigravity",))
            [retire] = [action for action in planned["actions"] if action.get("operation") == "retire-record"]
            self.assertEqual(
                (retire["kind"], retire["artifact_type"], Path(retire["path"]), retire["reason"]),
                ("managed-file-remove", "settings-file", settings, SCOPE_CONSENT_SCAFFOLD_RETIRE_REASON),
            )
            self.assertTrue(rule_actions(planned)["antigravity"]["inherited_created_file"])
            result = apply_plan(root, planned, dry_run=False)
            self.assertNotIn("settings-file", self.artifact_types(root))
            self.assertIn("settings-list-merge", self.artifact_types(root))
            self.assertEqual(verify(root)["status"], "ok")

            # Rolling the run back brings the scaffold record and its file back.
            rollback(root, run_id=result["run_id"], dry_run=False)
            self.assertEqual(settings.read_text(encoding="utf-8"), "{}\n")
            self.assertIn("settings-file", self.artifact_types(root))
            self.assertNotIn("settings-list-merge", self.artifact_types(root))
            self.assertEqual(verify(root)["status"], "ok")

            apply_plan(root, plan(root, SKILLS, ("antigravity",)), dry_run=False)
            self.assertEqual(verify(root)["status"], "ok")
            uninstall(root, dry_run=False)
            self.assertFalse(settings.exists())
            self.assertEqual(without_state(root), baseline)
            self.assertEqual(verify(root)["status"], "no-managed-artifacts")

    def test_a_scaffold_over_the_users_own_settings_is_retired_and_the_file_kept(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_homes(root, ("antigravity",))
            settings = settings_path(root, "antigravity")
            write_json(settings, ANTIGRAVITY_USER_SETTINGS)

            install(root, ["zotero"], ("antigravity",))
            self.assertIn("settings-file", self.artifact_types(root))
            install(root, SKILLS, ("antigravity",))
            self.assertNotIn("settings-file", self.artifact_types(root))
            self.assertEqual(verify(root)["status"], "ok")
            self.assertNotIn("inherited_created_file", rule_actions(plan(root, SKILLS, ("antigravity",)))["antigravity"])

            uninstall(root, dry_run=False)
            self.assertEqual(read_json(settings), ANTIGRAVITY_USER_SETTINGS)


@NATIVE_WINDOWS_MUTATION_SKIP
class CodexRulesFileTests(unittest.TestCase):
    def test_the_rules_file_is_created_replaced_and_removed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_homes(root, ("codex",))
            rules = target_for(root, "codex").home / "rules" / RUNTIME.CODEX_RULES_FILE_NAME
            baseline = without_state(root)

            install(root, SKILLS, ("codex",))
            self.assertEqual(rules.read_text(encoding="utf-8"), RUNTIME.rules_for("codex", root))
            self.assertTrue(all(
                line.startswith(("#", "prefix_rule(")) for line in rules.read_text(encoding="utf-8").splitlines()
            ))
            self.assertEqual(verify(root)["status"], "ok")
            self.assertEqual(rule_actions(plan(root, SKILLS, ("codex",)))["codex"]["operation"], "noop")
            uninstall(root, dry_run=False)
            self.assertFalse(rules.exists())
            self.assertFalse(rules.parent.exists())
            self.assertEqual(without_state(root), baseline)

            # A new rule set replaces the file this installer wrote.
            install(root, SKILLS, ("codex",))
            local = write_local_list(root, {"disabled_groups": ["git-history"]})
            changed = plan(root, SKILLS, ("codex",))
            self.assertEqual(rule_actions(changed)["codex"]["operation"], "update")
            apply_plan(root, changed, dry_run=False)
            text = rules.read_text(encoding="utf-8")
            self.assertEqual(text, RUNTIME.rules_for("codex", root, RUNTIME.load_local_config(local)))
            self.assertNotIn('"git"', text)
            self.assertEqual(verify(root)["status"], "ok")
            uninstall(root, dry_run=False)
            self.assertFalse(rules.exists())
            self.assertEqual(set(without_state(root)) - set(baseline), {local.relative_to(root).as_posix()})

    def test_a_rules_file_the_user_wrote_is_left_alone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_homes(root, ("codex",))
            rules = target_for(root, "codex").home / "rules" / RUNTIME.CODEX_RULES_FILE_NAME
            rules.parent.mkdir()
            rules.write_text('prefix_rule(pattern = ["ls"], decision = "allow")\n', encoding="utf-8")
            before = rules.read_bytes()

            planned = plan(root, SKILLS, ("codex",))
            action = rule_actions(planned)["codex"]
            self.assertEqual((action["operation"], action["classification"]), ("skip", "unmanaged"))
            apply_plan(root, planned, dry_run=False)
            self.assertEqual(rules.read_bytes(), before)


@NATIVE_WINDOWS_MUTATION_SKIP
class TomlBlockTests(unittest.TestCase):
    def test_grok_block_beside_the_compat_block(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_homes(root, ("grok",))
            config = target_for(root, "grok").home / "config.toml"
            baseline = without_state(root)

            install(root, SKILLS, ("grok",))
            text = config.read_text(encoding="utf-8")
            self.assertEqual(RUNTIME.managed_block_body(text), ("ok", RUNTIME.rules_for("grok", root).strip("\n")))
            self.assertIn("# ai-agents-skills:compat-claude:start", text)
            if tomllib is not None:
                parsed = tomllib.loads(text)
                self.assertEqual(parsed["permission"]["ask"], RUNTIME.render_host_rules("grok", root)["rules"])
                self.assertIs(parsed["compat"]["claude"]["skills"], False)
            self.assertEqual(verify(root)["status"], "ok")
            self.assertEqual(rule_actions(plan(root, SKILLS, ("grok",)))["grok"]["operation"], "noop")

            # Both blocks share the file the first one created; neither is left.
            uninstall(root, dry_run=False)
            self.assertFalse(config.exists())
            self.assertEqual(without_state(root), baseline)

            config.write_text('model = "grok-build"\n\n[ui]\ntheme = "dark"\n', encoding="utf-8")
            original = config.read_text(encoding="utf-8")
            result = install(root, SKILLS, ("grok",))
            self.assertTrue(config.read_text(encoding="utf-8").startswith(original))
            rollback(root, run_id=result["run_id"], dry_run=False)
            self.assertEqual(config.read_text(encoding="utf-8"), original)
            install(root, SKILLS, ("grok",))
            uninstall(root, dry_run=False)
            self.assertEqual(config.read_text(encoding="utf-8"), original)

    def test_grok_leaves_a_users_permission_table_alone(self) -> None:
        for user_text in (
            '[permission]\nask = ["Bash(rm *)"]\n',
            '[[permission.rules]]\naction = "ask"\ntool = "bash"\npattern = "rm *"\n',
            'permission.ask = ["Bash(rm *)"]\n',
        ):
            with self.subTest(user_text=user_text), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                make_homes(root, ("grok",))
                config = target_for(root, "grok").home / "config.toml"
                config.write_text(user_text, encoding="utf-8")

                planned = plan(root, SKILLS, ("grok",))
                action = rule_actions(planned)["grok"]
                self.assertEqual(
                    (action["operation"], action["classification"], action["exclusion_code"]),
                    ("skip", "blocked", SCOPE_CONSENT_RULES_USER_TABLE_EXCLUSION),
                )
                self.assertEqual(action["reason"], RUNTIME.block_conflict_reason("grok", user_text))
                # An expected skip: the complete-install check accepts it.
                require_complete_install_plan(planned, load_manifests(), platform="linux")
                apply_plan(root, planned, dry_run=False)
                text = config.read_text(encoding="utf-8")
                self.assertTrue(text.startswith(user_text))
                self.assertEqual(RUNTIME.managed_block_body(text), ("missing", None))

    def test_codewhale_block_extends_the_users_rules(self) -> None:
        user_text = '[[rules]]\ntool = "exec_shell"\ncommand = "rm"\naction = "deny"\n'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_homes(root, ("codewhale",))
            permissions = target_for(root, "codewhale").home / "permissions.toml"
            permissions.write_text(user_text, encoding="utf-8")

            install(root, SKILLS, ("codewhale",))
            text = permissions.read_text(encoding="utf-8")
            self.assertTrue(text.startswith(user_text))
            self.assertEqual(
                RUNTIME.managed_block_body(text), ("ok", RUNTIME.rules_for("codewhale", root).strip("\n"))
            )
            if tomllib is not None:
                rules = tomllib.loads(text)["rules"]
                self.assertEqual(rules[0], {"tool": "exec_shell", "command": "rm", "action": "deny"})
                self.assertEqual(rules[1:], RUNTIME.render_host_rules("codewhale", root)["rules"])
            self.assertEqual(verify(root)["status"], "ok")
            uninstall(root, dry_run=False)
            self.assertEqual(permissions.read_text(encoding="utf-8"), user_text)

            permissions.unlink()
            install(root, SKILLS, ("codewhale",))
            self.assertTrue(permissions.exists())
            uninstall(root, dry_run=False)
            self.assertFalse(permissions.exists())

    def test_codewhale_leaves_a_rules_value_it_cannot_extend_alone(self) -> None:
        for user_text in ("rules = []\n", '[rules]\ntool = "exec_shell"\n'):
            with self.subTest(user_text=user_text), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                make_homes(root, ("codewhale",))
                permissions = target_for(root, "codewhale").home / "permissions.toml"
                permissions.write_text(user_text, encoding="utf-8")

                planned = plan(root, SKILLS, ("codewhale",))
                action = rule_actions(planned)["codewhale"]
                self.assertEqual(
                    (action["operation"], action["classification"], action["exclusion_code"]),
                    ("skip", "blocked", SCOPE_CONSENT_RULES_USER_TABLE_EXCLUSION),
                )
                self.assertEqual(action["reason"], RUNTIME.block_conflict_reason("codewhale", user_text))
                require_complete_install_plan(planned, load_manifests(), platform="linux")
                apply_plan(root, planned, dry_run=False)
                self.assertEqual(permissions.read_text(encoding="utf-8"), user_text)

    def test_a_block_edited_since_install_is_left_alone(self) -> None:
        for agent, name in (("grok", "config.toml"), ("codewhale", "permissions.toml")):
            with self.subTest(agent=agent), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                make_homes(root, (agent,))
                config = target_for(root, agent).home / name
                install(root, SKILLS, (agent,))
                installed = config.read_text(encoding="utf-8")
                _start, end = RUNTIME.block_markers()
                own_line = 'allow = ["Bash(ls *)"]\n' if agent == "grok" else "# my own note\n"
                edited = installed.replace(end, own_line + end)
                config.write_text(edited, encoding="utf-8")

                planned = plan(root, SKILLS, (agent,))
                action = rule_actions(planned)[agent]
                self.assertEqual(
                    (action["operation"], action["classification"], action["reason"]),
                    ("skip", "conflict", SCOPE_CONSENT_BLOCK_EDITED_REASON),
                )
                apply_plan(root, planned, dry_run=False)
                self.assertEqual(config.read_text(encoding="utf-8"), edited)

                # A block nobody edited still follows a new rule set.
                config.write_text(installed, encoding="utf-8")
                write_local_list(root, {"disabled_groups": ["git-history"]})
                changed = plan(root, SKILLS, (agent,))
                self.assertEqual(rule_actions(changed)[agent]["operation"], "merge")
                apply_plan(root, changed, dry_run=False)
                self.assertNotIn("git rebase", config.read_text(encoding="utf-8"))
                self.assertEqual(rule_actions(plan(root, SKILLS, (agent,)))[agent]["operation"], "noop")


class RuleExclusionTests(unittest.TestCase):
    """Rule files the user keeps their own way are declared exclusions, checked structurally."""

    @unittest.skipIf(os.name == "nt", "symlink creation is privileged on Windows")
    def test_a_symlinked_rule_file_is_a_declared_exclusion(self) -> None:
        manifests = load_manifests()
        for agent, relative, content in (
            ("claude", (".claude", "settings.json"), "{}\n"),
            ("antigravity", (".gemini", "antigravity-cli", "settings.json"), "{}\n"),
            ("codewhale", (".codewhale", "permissions.toml"), ""),
            ("grok", (".grok", "config.toml"), ""),
        ):
            with self.subTest(agent=agent), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                make_homes(root, (agent,))
                real = root / "dotfiles" / relative[-1]
                real.parent.mkdir()
                real.write_text(content, encoding="utf-8")
                link = root.joinpath(*relative)
                link.symlink_to(real)

                planned = plan(root, SKILLS, (agent,))
                action = rule_actions(planned)[agent]
                self.assertEqual(
                    (action["operation"], action["classification"], action["declared_exclusion"], action["exclusion_code"]),
                    ("skip", "blocked", True, SCOPE_CONSENT_RULES_SYMLINK_EXCLUSION),
                )
                self.assertTrue(declared_install_exclusion(action, manifests, platform="linux", root=root))
                self.assertEqual(incomplete_install_actions([action], manifests, platform="linux", root=root), [])
                if agent == "grok":
                    # Grok's [compat.claude] block, planned for the same file,
                    # still refuses a symlink, as it did before these rules.
                    with self.assertRaisesRegex(ValueError, "symlinked config file"):
                        apply_plan(root, planned, dry_run=True)
                    continue
                require_complete_install_plan(planned, manifests, platform="linux")
                result = apply_plan(root, planned, dry_run=False)
                self.assertEqual(rule_actions(result)[agent]["operation"], "skip")
                self.assertEqual(link.readlink(), real)
                self.assertEqual(real.read_text(encoding="utf-8"), content)

    def test_a_wrong_action_with_a_rule_exclusion_code_is_not_accepted(self) -> None:
        manifests = load_manifests()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_homes(root, ("grok", "codewhale"))
            config = target_for(root, "grok").home / "config.toml"
            config.write_text('[permission]\nask = ["Bash(rm *)"]\n', encoding="utf-8")
            exclusion = rule_actions(plan(root, SKILLS, ("grok",)))["grok"]
            self.assertTrue(declared_install_exclusion(exclusion, manifests, platform="linux", root=root))
            forgeries = {
                "agent": {"agent": "codewhale"},
                "skill": {"skill": "zotero"},
                "artifact_type": {"artifact_type": "settings-list-merge"},
                "artifact_id": {"artifact_id": "settings-compat:compat-claude"},
                "reason": {"reason": RUNTIME.CODEWHALE_RULES_ARRAY_REASON},
                "path": {"path": str(target_for(root, "codewhale").home / "permissions.toml")},
                "exclusion_code": {"exclusion_code": SCOPE_CONSENT_RULES_SYMLINK_EXCLUSION},
            }
            for field, change in forgeries.items():
                with self.subTest(field=field):
                    forged = {**exclusion, **change}
                    self.assertFalse(declared_install_exclusion(forged, manifests, platform="linux", root=root))
                    self.assertEqual(len(incomplete_install_actions([forged], manifests, platform="linux", root=root)), 1)
            self.assertFalse(declared_install_exclusion(exclusion, manifests, platform="linux", root=None))
            # An invalid local list is the user's to fix: never declared.
            write_local_list(root, {"private_folders": ["relative"]})
            invalid = rule_actions(plan(root, SKILLS, ("grok",)))["grok"]
            self.assertNotIn("declared_exclusion", invalid)
            self.assertFalse(declared_install_exclusion(invalid, manifests, platform="linux", root=root))


@NATIVE_WINDOWS_MUTATION_SKIP
class SnippetHostTests(unittest.TestCase):
    def test_kimi_and_opencode_configs_are_never_written(self) -> None:
        agents = ("kimi", "opencode", "copilot")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_homes(root, agents)
            kimi_config = target_for(root, "kimi").home / "config.toml"
            kimi_config.write_text('default_model = "kimi"\n', encoding="utf-8")
            opencode_config = target_for(root, "opencode").home / "opencode.json"
            opencode_config.write_text('{"model": "local"}\n', encoding="utf-8")
            before = {path: path.read_bytes() for path in (kimi_config, opencode_config)}

            planned = plan(root, SKILLS, agents)
            self.assertEqual(rule_actions(planned), {})
            apply_plan(root, planned, dry_run=False)
            self.assertEqual({path: path.read_bytes() for path in before}, before)


@NATIVE_WINDOWS_MUTATION_SKIP
class DoctorAfterInstallTests(unittest.TestCase):
    def test_doctor_reports_the_rules_the_installer_wrote(self) -> None:
        agents = (*RUNTIME.RULE_AGENTS, *RUNTIME.SNIPPET_AGENTS)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_homes(root, agents)
            install(root, SKILLS, agents)

            report = RUNTIME.doctor(root)
            statuses = {agent: report["targets"][agent]["rules"]["status"] for agent in agents}
            self.assertEqual(
                statuses,
                {
                    "claude": "complete",
                    "antigravity": "complete",
                    "codex": "current",
                    "grok": "current",
                    "codewhale": "current",
                    "kimi": "not checked",
                    "opencode": "not checked",
                },
            )
            self.assertEqual(report["targets"]["claude"]["rules"]["owned_removed"], [])

            settings = settings_path(root, "claude")
            data = read_json(settings)
            removed = data["permissions"]["ask"].pop(0)
            write_json(settings, data)
            report = RUNTIME.doctor(root)
            self.assertEqual(report["targets"]["claude"]["rules"]["owned_removed"], [removed])
            self.assertEqual(report["targets"]["claude"]["rules"]["status"], "partial")


if __name__ == "__main__":
    unittest.main()
