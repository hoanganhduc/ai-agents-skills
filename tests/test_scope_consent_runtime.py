"""The scope-consent runtime: host renderers, snippets, the local list, doctor and smoke.

``canonical/runtime/skills/scope-consent-runtime/scope_consent_runtime.py``, the
runtime of the scope-consent-runtime skill, is the one place the
seven action groups turn into host rules.  The installer imports it by path and
writes what it renders, so the exact strings are pinned here against a fixed
example set with one item of every kind in every group; the packaged group list
is checked separately for the rules each host must carry.  The doctor is
read-only and must never open Kimi's config.toml or OpenCode's opencode.json,
which can hold secrets; an audit hook records every file the process opens
while it runs.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from installer.ai_agents_skills.agents import target_for
from installer.ai_agents_skills.manifest import REPO_ROOT, load_manifests
from installer.ai_agents_skills.runtime import (
    RUNTIME_SOURCE_ROOT,
    runtime_inventory,
    runtime_source_block_reason,
)
from installer.ai_agents_skills.runtime_smoke import (
    judge_expect,
    run_runtime_smoke,
    runtime_command_target,
    selected_runtime_skills,
)
from installer.ai_agents_skills.sanitize import has_sensitive_material
from installer.ai_agents_skills.toml_merge import block_markers as installer_block_markers
from installer.ai_agents_skills.toml_merge import merge_managed_block

try:
    import tomllib
except ImportError:  # Python 3.10
    tomllib = None  # type: ignore[assignment]

RUNTIME_DIR = REPO_ROOT / "canonical" / "runtime" / "skills" / "scope-consent-runtime"
SCRIPT = RUNTIME_DIR / "scope_consent_runtime.py"
LAUNCHER = RUNTIME_DIR / "run_scope_consent.sh"


def load_scope_consent() -> Any:
    """Import the runtime by path, as the installer does, without writing bytecode."""

    spec = importlib.util.spec_from_file_location("scope_consent_runtime_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


SC = load_scope_consent()

# A fixed home for the renderers; nothing is read from or written to it.
HOME = Path("/srv/aas-home")

# One example of every item kind, spread over the seven groups.
EXAMPLE_GROUPS: list[dict[str, Any]] = [
    {"number": 1, "id": "git-history", "title": "git history", "commands": [["git", "push"]]},
    {
        "number": 2,
        "id": "sending-publishing",
        "title": "sending and publishing",
        "commands": [["scp"]],
        "scripts": [
            {"script": "run_send_email.sh", "runner_command": "skills/send-email/run_send_email.sh", "args": ["send"]}
        ],
        "script_options": [{"script": "run_zot.sh", "option": "--send"}],
        "claude_tools": ["mcp__claude-artifacts__publish_version"],
    },
    {"number": 3, "id": "software-install", "title": "installing or removing software", "commands": [["pip", "install"]]},
    {"number": 4, "id": "background-schedules", "title": "background processes and schedules", "commands": [["nohup"]]},
    {
        "number": 5,
        "id": "agent-configuration",
        "title": "agent configuration",
        "commands": [["make", "install"]],
        "scripts": [{"script": "bootstrap.sh", "relative_paths": ["./installer/bootstrap.sh"], "args": ["install"]}],
        "home_files": [".claude/settings.json"],
        "home_folders": [".claude/hooks"],
        "project_files": [".grok/config.toml"],
        "project_folders": [".codex"],
    },
    {"number": 6, "id": "task-plan-files", "title": "task and plan files", "file_names": ["TASKS.md"], "folder_names": ["tasks"]},
    {"number": 7, "id": "private-folders", "title": "private folders"},
]
EXAMPLE_CONFIG = {"private_folders": ["~/Private", "/srv/vault"], "disabled_groups": []}

EXPECTED_CLAUDE = [
    "Bash(git push *)",
    "Bash(scp *)",
    "Bash(*run_send_email.sh send)",
    "Bash(*run_send_email.sh send *)",
    "Bash(*run_zot.sh * --send*)",
    "mcp__claude-artifacts__publish_version",
    "Bash(pip install *)",
    "Bash(nohup *)",
    "Bash(make install *)",
    "Bash(*bootstrap.sh install)",
    "Bash(*bootstrap.sh install *)",
    "Edit(~/.claude/settings.json)",
    "Edit(~/.claude/hooks/**)",
    "Edit(**/.grok/config.toml)",
    "Edit(**/.codex/**)",
    "Edit(TASKS.md)",
    "Edit(tasks/**)",
    "Read(~/Private/**)",
    "Edit(~/Private/**)",
    "Read(//srv/vault/**)",
    "Edit(//srv/vault/**)",
]
EXPECTED_ANTIGRAVITY = [
    "command(git push)",
    "command(scp)",
    "command(pip install)",
    "command(nohup)",
    "command(make install)",
    "command(./installer/bootstrap.sh install)",
    "write_file(/srv/aas-home/.claude/settings.json)",
    "write_file(/srv/aas-home/.claude/hooks)",
    "write_file(.grok/config.toml)",
    "write_file(.codex)",
    "write_file(TASKS.md)",
    "write_file(tasks)",
    "read_file(/srv/aas-home/Private)",
    "write_file(/srv/aas-home/Private)",
    "read_file(/srv/vault)",
    "write_file(/srv/vault)",
]
EXPECTED_CODEX_TEXT = """\
# ai-agents-skills scope-consent rules: Codex asks before each matching command.
# The rules are chosen by ai-agents-skills within the seven scope-consent groups.
# The installer owns this file and removes it on uninstall; restart Codex after a change.
prefix_rule(pattern = ["git", "push"], decision = "prompt", justification = "scope-consent group 1: git history")
prefix_rule(pattern = ["scp"], decision = "prompt", justification = "scope-consent group 2: sending and publishing")
prefix_rule(pattern = ["run_send_email.sh", "send"], decision = "prompt", justification = "scope-consent group 2: sending and publishing")
prefix_rule(pattern = ["run_skill.sh", "skills/send-email/run_send_email.sh", "send"], decision = "prompt", justification = "scope-consent group 2: sending and publishing")
prefix_rule(pattern = ["pip", "install"], decision = "prompt", justification = "scope-consent group 3: installing or removing software")
prefix_rule(pattern = ["nohup"], decision = "prompt", justification = "scope-consent group 4: background processes and schedules")
prefix_rule(pattern = ["make", "install"], decision = "prompt", justification = "scope-consent group 5: agent configuration")
prefix_rule(pattern = ["bootstrap.sh", "install"], decision = "prompt", justification = "scope-consent group 5: agent configuration")
prefix_rule(pattern = ["./installer/bootstrap.sh", "install"], decision = "prompt", justification = "scope-consent group 5: agent configuration")
"""
EXPECTED_GROK_TEXT = """\
# ai-agents-skills scope-consent rules: Grok asks before these actions.
# The installer owns this block and removes it on uninstall.
[permission]
ask = [
  "Bash(git push)",
  "Bash(git push *)",
  "Bash(scp *)",
  "Bash(*run_send_email.sh send)",
  "Bash(*run_send_email.sh send *)",
  "Bash(*run_zot.sh * --send*)",
  "Bash(pip install)",
  "Bash(pip install *)",
  "Bash(nohup *)",
  "Bash(make install)",
  "Bash(make install *)",
  "Bash(*bootstrap.sh install)",
  "Bash(*bootstrap.sh install *)",
  "Edit(/srv/aas-home/.claude/settings.json)",
  "Edit(/srv/aas-home/.claude/hooks/**)",
  "Edit(**/.grok/config.toml)",
  "Edit(**/.codex/**)",
  "Edit(**/TASKS.md)",
  "Edit(**/tasks/**)",
  "Read(/srv/aas-home/Private/**)",
  "Edit(/srv/aas-home/Private/**)",
  "Read(/srv/vault/**)",
  "Edit(/srv/vault/**)",
]
"""
EXPECTED_CODEWHALE = [
    {"tool": "exec_shell", "command": "git push", "action": "ask"},
    {"tool": "exec_shell", "command": "scp", "action": "ask"},
    {"tool": "exec_shell", "command": "pip install", "action": "ask"},
    {"tool": "exec_shell", "command": "nohup", "action": "ask"},
    {"tool": "exec_shell", "command": "make install", "action": "ask"},
    {"tool": "exec_shell", "command": "./installer/bootstrap.sh install", "action": "ask"},
    {"tool": "write_file", "path": "/srv/aas-home/.claude/settings.json", "action": "ask"},
    {"tool": "edit_file", "path": "/srv/aas-home/.claude/settings.json", "action": "ask"},
    {"tool": "write_file", "path": ".grok/config.toml", "action": "ask"},
    {"tool": "edit_file", "path": ".grok/config.toml", "action": "ask"},
    {"tool": "write_file", "path": "TASKS.md", "action": "ask"},
    {"tool": "edit_file", "path": "TASKS.md", "action": "ask"},
]
EXPECTED_OPENCODE_V2 = [
    {"action": "shell", "resource": "git push *", "effect": "ask"},
    {"action": "shell", "resource": "scp *", "effect": "ask"},
    {"action": "shell", "resource": "*run_send_email.sh send *", "effect": "ask"},
    {"action": "shell", "resource": "*run_zot.sh * --send*", "effect": "ask"},
    {"action": "shell", "resource": "pip install *", "effect": "ask"},
    {"action": "shell", "resource": "nohup *", "effect": "ask"},
    {"action": "shell", "resource": "make install *", "effect": "ask"},
    {"action": "shell", "resource": "*bootstrap.sh install *", "effect": "ask"},
    {"action": "edit", "resource": "~/.claude/settings.json", "effect": "ask"},
    {"action": "edit", "resource": "~/.claude/hooks/*", "effect": "ask"},
    {"action": "edit", "resource": ".grok/config.toml", "effect": "ask"},
    {"action": "edit", "resource": "*/.grok/config.toml", "effect": "ask"},
    {"action": "edit", "resource": ".codex/*", "effect": "ask"},
    {"action": "edit", "resource": "*/.codex/*", "effect": "ask"},
    {"action": "edit", "resource": "TASKS.md", "effect": "ask"},
    {"action": "edit", "resource": "*/TASKS.md", "effect": "ask"},
    {"action": "edit", "resource": "tasks/*", "effect": "ask"},
    {"action": "edit", "resource": "*/tasks/*", "effect": "ask"},
    {"action": "read", "resource": "~/Private/*", "effect": "ask"},
    {"action": "edit", "resource": "~/Private/*", "effect": "ask"},
    {"action": "read", "resource": "/srv/vault/*", "effect": "ask"},
    {"action": "edit", "resource": "/srv/vault/*", "effect": "ask"},
]
EXPECTED_OPENCODE_V1 = {
    "permission": {
        "bash": {
            "git push": "ask",
            "git push *": "ask",
            "scp": "ask",
            "scp *": "ask",
            "*run_send_email.sh send": "ask",
            "*run_send_email.sh send *": "ask",
            "*run_zot.sh * --send*": "ask",
            "pip install": "ask",
            "pip install *": "ask",
            "nohup": "ask",
            "nohup *": "ask",
            "make install": "ask",
            "make install *": "ask",
            "*bootstrap.sh install": "ask",
            "*bootstrap.sh install *": "ask",
        },
        "edit": {
            "~/.claude/settings.json": "ask",
            "~/.claude/hooks/*": "ask",
            ".grok/config.toml": "ask",
            "*/.grok/config.toml": "ask",
            ".codex/*": "ask",
            "*/.codex/*": "ask",
            "TASKS.md": "ask",
            "*/TASKS.md": "ask",
            "tasks/*": "ask",
            "*/tasks/*": "ask",
            "~/Private/*": "ask",
            "/srv/vault/*": "ask",
        },
        "read": {
            "~/Private/*": "ask",
            "/srv/vault/*": "ask",
        },
    }
}
EXPECTED_KIMI = [
    ("Bash(git push{, *{,/**}})", 1),
    ("Bash(scp{, *{,/**}})", 2),
    ("Bash({,**/}*run_send_email.sh send{, *{,/**}})", 2),
    ("Bash({,**/}*run_zot.sh *{,/**} --send*{,/**})", 2),
    ("Bash(pip install{, *{,/**}})", 3),
    ("Bash(nohup{, *{,/**}})", 4),
    ("Bash(make install{, *{,/**}})", 5),
    ("Bash({,**/}*bootstrap.sh install{, *{,/**}})", 5),
    ("Edit(~/.claude/settings.json)", 5),
    ("Write(~/.claude/settings.json)", 5),
    ("Edit(~/.claude/hooks/**)", 5),
    ("Write(~/.claude/hooks/**)", 5),
    ("Edit(**/.grok/config.toml)", 5),
    ("Write(**/.grok/config.toml)", 5),
    ("Edit(**/.codex/**)", 5),
    ("Write(**/.codex/**)", 5),
    ("Edit(**/TASKS.md)", 6),
    ("Write(**/TASKS.md)", 6),
    ("Edit(**/tasks/**)", 6),
    ("Write(**/tasks/**)", 6),
    ("Read(~/Private/**)", 7),
    ("Write(~/Private/**)", 7),
    ("Edit(~/Private/**)", 7),
    ("Read(/srv/vault/**)", 7),
    ("Write(/srv/vault/**)", 7),
    ("Edit(/srv/vault/**)", 7),
]
TITLES = {group["number"]: group["title"] for group in EXAMPLE_GROUPS}


def not_covered(agent: str, platform: str = "linux") -> set[tuple[int, str]]:
    rendered = SC.render_host_rules(agent, HOME, EXAMPLE_CONFIG, EXAMPLE_GROUPS, platform)
    return {(item["group"], item["kind"]) for item in rendered["not_covered"]}


def snippet_json_sections(text: str) -> tuple[Any, Any]:
    """The two JSON documents of the OpenCode snippet, comment lines dropped."""

    index = text.index("\n# ---- OpenCode V1") + 1
    v2, v1 = text[:index], text[index:]
    def strip(section: str) -> str:
        return "\n".join(line for line in section.splitlines() if not line.startswith("#"))
    return json.loads(strip(v2)), json.loads(strip(v1))


class HostRendererTests(unittest.TestCase):
    """The exact rules each host gets for the fixed example set."""

    def test_claude_ask_strings(self) -> None:
        self.assertEqual(SC.rules_for("claude", HOME, EXAMPLE_CONFIG, EXAMPLE_GROUPS, "linux"), EXPECTED_CLAUDE)
        self.assertEqual(not_covered("claude"), set())

    def test_antigravity_ask_strings(self) -> None:
        self.assertEqual(
            SC.rules_for("antigravity", HOME, EXAMPLE_CONFIG, EXAMPLE_GROUPS, "linux"), EXPECTED_ANTIGRAVITY
        )
        self.assertEqual(not_covered("antigravity"), {(2, "scripts"), (2, "script_options"), (2, "claude_tools")})
        schema = re.compile(r"^(command|read_file|write_file|read_url|execute_url|mcp|unsandboxed)\(.*\)$")
        for rule in EXPECTED_ANTIGRAVITY:
            self.assertRegex(rule, schema)

    def test_codex_rules_file(self) -> None:
        self.assertEqual(SC.rules_for("codex", HOME, EXAMPLE_CONFIG, EXAMPLE_GROUPS, "linux"), EXPECTED_CODEX_TEXT)
        self.assertEqual(
            not_covered("codex"),
            {
                (2, "script_options"),
                (2, "claude_tools"),
                (5, "home_files"),
                (5, "home_folders"),
                (5, "project_files"),
                (5, "project_folders"),
                (6, "file_names"),
                (6, "folder_names"),
                (7, "private_folders"),
            },
        )

    def test_grok_block(self) -> None:
        self.assertEqual(SC.rules_for("grok", HOME, EXAMPLE_CONFIG, EXAMPLE_GROUPS, "linux"), EXPECTED_GROK_TEXT)
        self.assertEqual(not_covered("grok"), {(2, "claude_tools")})

    def test_grok_gets_the_plain_prefix_only_for_commands_of_several_words(self) -> None:
        # A plain prefix also matches the bare command; for one word it would
        # also match longer program names ("at" would match "atop").
        rules = SC.render_host_rules("grok", HOME, platform="linux")["rules"]
        for expected in ("Bash(git rebase)", "Bash(git rebase *)", "Bash(gh pr merge)", "Bash(at *)", "Bash(crontab *)"):
            self.assertIn(expected, rules)
        for absent in ("Bash(at)", "Bash(systemctl)", "Bash(disown)", "Bash(crontab)"):
            self.assertNotIn(absent, rules)

    def test_codewhale_block(self) -> None:
        rendered = SC.render_host_rules("codewhale", HOME, EXAMPLE_CONFIG, EXAMPLE_GROUPS, "linux")
        self.assertEqual(rendered["rules"], EXPECTED_CODEWHALE)
        self.assertEqual(
            not_covered("codewhale"),
            {
                (2, "scripts"),
                (2, "script_options"),
                (2, "claude_tools"),
                (5, "home_folders"),
                (5, "project_folders"),
                (6, "folder_names"),
                (7, "private_folders"),
            },
        )
        text = rendered["text"]
        self.assertTrue(text.startswith("# ai-agents-skills scope-consent rules: CodeWhale asks before these actions.\n"))
        self.assertIn('\n# scope-consent group 1: git history\n[[rules]]\ntool = "exec_shell"\ncommand = "git push"\naction = "ask"\n', text)
        # CodeWhale refuses unknown keys, so only tool, command, path and action appear.
        keys = {line.split(" = ", 1)[0] for line in text.splitlines() if " = " in line and not line.startswith("#")}
        self.assertEqual(keys, {"tool", "command", "path", "action"})
        if tomllib is not None:
            self.assertEqual(tomllib.loads(text), {"rules": EXPECTED_CODEWHALE})

    def test_rule_targets(self) -> None:
        self.assertEqual(
            SC.rule_target("claude", HOME),
            {"agent": "claude", "kind": "json-ask", "path": HOME / ".claude" / "settings.json",
             "json_path": ["permissions", "ask"]},
        )
        self.assertEqual(
            SC.rule_target("antigravity", HOME)["path"], HOME / ".gemini" / "antigravity-cli" / "settings.json"
        )
        self.assertEqual(
            SC.rule_target("codex", HOME),
            {"agent": "codex", "kind": "rules-file", "path": HOME / ".codex" / "rules" / "ai-agents-skills.rules"},
        )
        self.assertEqual(
            SC.rule_target("grok", HOME),
            {"agent": "grok", "kind": "toml-block", "path": HOME / ".grok" / "config.toml",
             "managed_id": "scope-consent-rules"},
        )
        self.assertEqual(SC.rule_target("codewhale", HOME)["path"], HOME / ".codewhale" / "permissions.toml")
        for agent in ("kimi", "opencode", "copilot", "deepseek", "chatgpt-local-coder", "openclaw"):
            with self.subTest(agent=agent), self.assertRaises(SC.ScopeConsentError):
                SC.rule_target(agent, HOME)

    def test_a_windows_target_gets_no_absolute_home_path(self) -> None:
        # How Antigravity, Grok and CodeWhale match a Windows path in a rule is
        # unverified, so those rules are reported as not covered, with the reason.
        for home in (HOME, Path("/mnt/c") / "Users" / "agent"):
            for agent, kinds in (
                ("antigravity", {"home_files", "home_folders", "private_folders"}),
                ("grok", {"home_files", "home_folders", "private_folders"}),
                ("codewhale", {"home_files"}),
            ):
                with self.subTest(home=home, agent=agent):
                    rendered = SC.render_host_rules(agent, home, EXAMPLE_CONFIG, EXAMPLE_GROUPS, "windows")
                    blob = json.dumps(rendered["rules"]) + rendered.get("text", "")
                    self.assertNotIn(home.as_posix(), blob)
                    skipped = [item for item in rendered["not_covered"] if item.get("reason")]
                    self.assertEqual({item["kind"] for item in skipped}, kinds)
                    self.assertEqual({item["reason"] for item in skipped}, {SC.WINDOWS_PATH_REASON})
                    linux = SC.render_host_rules(agent, home, EXAMPLE_CONFIG, EXAMPLE_GROUPS, "linux")
                    self.assertTrue(set(map(json.dumps, rendered["rules"])) < set(map(json.dumps, linux["rules"])))
        for agent in ("claude", "codex"):
            with self.subTest(agent=agent):
                self.assertEqual(
                    SC.render_host_rules(agent, HOME, EXAMPLE_CONFIG, EXAMPLE_GROUPS, "windows"),
                    SC.render_host_rules(agent, HOME, EXAMPLE_CONFIG, EXAMPLE_GROUPS, "linux"),
                )

    def test_toml_outputs_parse_and_merge_like_the_installer(self) -> None:
        self.assertEqual(SC.block_markers(), installer_block_markers("scope-consent-rules"))
        if tomllib is None:
            self.skipTest("tomllib needs Python 3.11")
        grok = SC.rules_for("grok", HOME, EXAMPLE_CONFIG, EXAMPLE_GROUPS, "linux")
        listed = [line.strip().rstrip(",").strip('"') for line in EXPECTED_GROK_TEXT.splitlines() if line.startswith('  "')]
        self.assertEqual(tomllib.loads(grok), {"permission": {"ask": listed}})
        user = 'model = "grok-x"\n\n[ui]\ntheme = "dark"\n'
        merged, changed = merge_managed_block(user, SC.MANAGED_ID, grok)
        self.assertTrue(changed)
        parsed = tomllib.loads(merged)
        self.assertEqual(parsed["ui"], {"theme": "dark"})
        self.assertEqual(parsed["permission"]["ask"], listed)
        status, body = SC.managed_block_body(merged)
        self.assertEqual((status, body), ("ok", grok.strip("\n")))

    def test_codex_lines_are_plain_prefix_rules(self) -> None:
        line = re.compile(
            r'^prefix_rule\(pattern = \[(?:"[^"\\]+", )*"[^"\\]+"\], decision = "prompt", '
            r'justification = "scope-consent group [1-7]: [a-z ]+"\)$'
        )
        text = SC.rules_for("codex", HOME)
        for entry in text.splitlines():
            if not entry.startswith("#"):
                self.assertRegex(entry, line)
        self.assertNotIn("match =", text)
        self.assertNotIn("not_match", text)

    def test_renderers_are_deterministic_and_duplicate_free(self) -> None:
        for agent in SC.RULE_AGENTS:
            with self.subTest(agent=agent):
                first = SC.render_host_rules(agent, HOME, EXAMPLE_CONFIG, platform="linux")
                second = SC.render_host_rules(agent, HOME, EXAMPLE_CONFIG, platform="linux")
                self.assertEqual(first, second)
                keys = [json.dumps(rule, sort_keys=True) for rule in first["rules"]]
                self.assertEqual(len(keys), len(set(keys)))


class PackagedGroupTests(unittest.TestCase):
    """The packaged group list and the rules every host must carry from it."""

    def setUp(self) -> None:
        self.groups = SC.load_action_groups()

    def test_seven_groups_in_order(self) -> None:
        self.assertEqual(
            [(group["number"], group["id"]) for group in self.groups],
            [
                (1, "git-history"),
                (2, "sending-publishing"),
                (3, "software-install"),
                (4, "background-schedules"),
                (5, "agent-configuration"),
                (6, "task-plan-files"),
                (7, "private-folders"),
            ],
        )

    def test_claude_script_rules_also_match_the_bare_command(self) -> None:
        # Claude lets a trailing " *" match the bare command only when it is
        # the rule's only wildcard; script rules also start with "*", so a
        # script run with nothing after its arguments needs a rule of its own.
        rules = SC.rules_for("claude", HOME)
        scripts = [item for group in self.groups for item in group.get("scripts", [])]
        self.assertTrue(scripts)
        for item in scripts:
            command = f"*{item['script']} {' '.join(item['args'])}"
            self.assertIn(f"Bash({command})", rules)
            self.assertIn(f"Bash({command} *)", rules)

    def test_grok_script_rules_also_match_the_bare_command(self) -> None:
        # In Grok a pattern with "*" matches the whole command as a glob, so
        # "<script> <args> *" needs a space and more text after the arguments;
        # a script run with nothing after its arguments needs a rule of its own.
        rules = SC.render_host_rules("grok", HOME, platform="linux")["rules"]
        scripts = [item for group in self.groups for item in group.get("scripts", [])]
        self.assertTrue(scripts)
        for item in scripts:
            command = f"*{item['script']} {' '.join(item['args'])}"
            self.assertIn(f"Bash({command})", rules)
            self.assertIn(f"Bash({command} *)", rules)

    def test_each_group_reaches_claude(self) -> None:
        rules = SC.rules_for("claude", HOME)
        for expected in (
            "Bash(git rebase *)",
            "Bash(git reset --hard *)",
            "Bash(gh pr merge *)",
            "Bash(*run_send_email.sh send *)",
            "Bash(*run_zot.sh add *)",
            "Bash(*run_zot.sh add-file *)",
            "Bash(*run_zot.sh add-pdf *)",
            "Bash(*run_zot.sh --json add *)",
            "Bash(*run_zot.sh --json update *)",
            "Bash(*run_zot.sh * --send*)",
            "Bash(*run_cal.sh update *)",
            "Bash(*run_cal.sh * --send*)",
            "Bash(twine upload *)",
            "Bash(npm publish *)",
            "Artifact",
            "mcp__claude-artifacts__publish_version",
            "mcp__claude-artifacts__publish_files",
            "mcp__claude-artifacts__edit_version",
            "Bash(pip install *)",
            "Bash(sudo pip install *)",
            "Bash(sudo pip3 uninstall *)",
            "Bash(npm install -g *)",
            "Bash(sudo npm install -g *)",
            "Bash(sudo apt-get install *)",
            "Bash(cargo uninstall *)",
            "Bash(systemctl start *)",
            "Bash(systemctl --user stop *)",
            "Bash(crontab *)",
            "Bash(at *)",
            "Edit(~/.claude/settings.json)",
            "Edit(~/.claude/hooks/**)",
            "Edit(~/.claude/rules/**)",
            "Edit(~/.codex/config.toml)",
            "Edit(~/.codex/hooks.json)",
            "Edit(~/.copilot/settings.json)",
            "Edit(~/.copilot/hooks/**)",
            "Edit(~/.gemini/config/hooks.json)",
            "Edit(~/.gemini/antigravity-cli/plugins/**)",
            "Edit(~/.gemini/config/plugins/**)",
            "Edit(~/.grok/rules/**)",
            "Edit(**/.claude/settings.local.json)",
            "Edit(**/.github/copilot/settings.json)",
            "Edit(**/.kimi-code/local.toml)",
            "Edit(**/.codex/**)",
            "Bash(make install *)",
            "Bash(make provision-external *)",
            "Bash(make provision-skill-python *)",
            "Bash(make openclaw-apply-manifest *)",
            "Bash(python3 -m installer.ai_agents_skills *)",
            "Bash(python -m installer.ai_agents_skills *)",
            "Bash(*bootstrap.sh install *)",
            "Bash(*bootstrap.sh antigravity-fixup *)",
            "Bash(*bootstrap.sh provision-external *)",
            "Bash(*bootstrap.sh openclaw-runtime-apply-manifest *)",
            "Edit(TASKS.md)",
            "Edit(TODO.md)",
            "Edit(todo.md)",
            "Edit(PLAN.md)",
            "Edit(tasks/**)",
        ):
            self.assertIn(expected, rules)

    def test_excluded_paths_are_not_gated(self) -> None:
        # The user kept agent memory, plans and learnings outside the groups, so no
        # rule may cover the whole agent home, and the ":*" form (a plain prefix
        # in Grok, which imports Claude's rules) is never used.
        for agent in ("claude", "grok", "antigravity"):
            rules = SC.rules_for(agent, HOME)
            with self.subTest(agent=agent):
                for rule in rules:
                    self.assertNotIn(":*", rule)
                    self.assertNotRegex(rule, r"\.claude/(?:\*\*|projects|plans|learnings)")
                    self.assertNotRegex(rule, r"\.claude\)$")
                    self.assertNotIn(".learnings", rule)
        self.assertNotIn("Edit(~/.claude/**)", SC.rules_for("claude", HOME))
        self.assertNotIn("Edit(plans/**)", SC.rules_for("claude", HOME))

    def test_the_remote_bridge_send_command_is_not_gated(self) -> None:
        # The same command sends the agent-group-discuss notifications, which
        # the user keeps ungated, so no host and no snippet may match it.
        for agent in SC.RULE_AGENTS:
            rendered = SC.render_host_rules(agent, HOME)
            with self.subTest(agent=agent):
                self.assertNotIn("run_remote_bridge", json.dumps(rendered["rules"]) + rendered.get("text", ""))
        for agent in SC.SNIPPET_AGENTS:
            with self.subTest(agent=agent):
                self.assertNotIn("run_remote_bridge", SC.snippet_for(agent, HOME))

    def test_no_default_private_folder_ships(self) -> None:
        self.assertFalse((RUNTIME_DIR / "local.json").exists())
        claude = SC.rules_for("claude", HOME)
        self.assertFalse([rule for rule in claude if rule.startswith("Read(")])

    def test_invalid_group_lists_are_refused(self) -> None:
        def with_change(change: dict[str, Any]) -> list[dict[str, Any]]:
            groups = json.loads(json.dumps(EXAMPLE_GROUPS))
            groups[0].update(change)
            return groups

        for groups in (
            with_change({"unknown": []}),
            with_change({"id": "background-schedules"}),
            with_change({"number": 4}),
            with_change({"commands": [["git push"]]}),
            with_change({"commands": [["git", "push*"]]}),
            with_change({"home_files": ["../x"]}),
            with_change({"file_names": ["a/b"]}),
            with_change({"scripts": [{"script": "a.sh", "runner_command": "skills/x/b.sh", "args": ["go"]}]}),
            with_change({"script_options": [{"script": "a.sh"}]}),
            with_change({"script_options": [{"script": "a.sh", "option": "send"}]}),
            with_change({"script_options": [{"script": "a.sh", "option": "--send *"}]}),
            with_change({"script_options": [{"script": "x/a.sh", "option": "--send"}]}),
            with_change({"script_options": [{"script": "a.sh", "option": "--send", "args": ["get"]}]}),
            with_change({"claude_tools": ["mcp__x(y)"]}),
            [group for group in EXAMPLE_GROUPS if group["id"] != "private-folders"],
        ):
            with self.subTest(groups=groups[0]), self.assertRaises(SC.ScopeConsentError):
                SC.rules_for("claude", HOME, None, groups)


class LocalListTests(unittest.TestCase):
    """The user's private folders and switched-off groups."""

    def test_default_locations(self) -> None:
        home = Path("/srv/aas-home")
        tail = Path("ai-agents-skills") / "scope-consent" / "local.json"
        default = home / ".local" / "share" / tail
        self.assertEqual(SC.local_config_path(home, platform="linux"), default)
        if os.name != "nt":
            self.assertEqual(
                SC.local_config_path(home, {"XDG_DATA_HOME": "/srv/aas-home/data"}, platform="linux"),
                home / "data" / tail,
            )
        # As in the installer, a data folder outside the home folder, or not
        # absolute, is not this home's, so the default applies.
        for value in ("/srv/data", "relative", "/srv/aas-home/../data"):
            with self.subTest(value=value):
                self.assertEqual(SC.local_config_path(home, {"XDG_DATA_HOME": value}, platform="linux"), default)
        self.assertEqual(SC.local_config_path(home, platform="windows"), home / "AppData" / "Local" / tail)
        self.assertEqual(
            SC.local_config_path(home, {"LOCALAPPDATA": r"C:\Data"}, platform="windows"),
            home / "AppData" / "Local" / tail,
        )

    def test_missing_file_is_an_empty_list(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(
                SC.load_local_config(Path(tmp) / "local.json"), {"private_folders": [], "disabled_groups": []}
            )

    def test_valid_file_is_normalized(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "local.json"
            path.write_text(
                json.dumps({
                    "private_folders": ["~/Private/", "/srv//vault/.", "~/Private", "~/Tài liệu riêng"],
                    "disabled_groups": ["task-plan-files", "task-plan-files"],
                }),
                encoding="utf-8",
            )
            self.assertEqual(
                SC.load_local_config(path),
                {"private_folders": ["~/Private", "/srv/vault", "~/Tài liệu riêng"], "disabled_groups": ["task-plan-files"]},
            )

    def test_invalid_entries_are_refused(self) -> None:
        for data in (
            [],
            {"private_folder": ["~/x"]},
            {"private_folders": "~/x"},
            {"private_folders": ["Private"]},
            {"private_folders": ["~"]},
            {"private_folders": ["/"]},
            {"private_folders": ["~/a/../b"]},
            {"private_folders": ["~user/x"]},
            {"private_folders": [r"D:\Data\x"]},
            {"private_folders": ["C:/x"]},
            {"private_folders": ["~/a*b"]},
            {"private_folders": ["~/a (old)"]},
            {"private_folders": [" ~/x"]},
            {"private_folders": ["~/a\nb"]},
            {"private_folders": [7]},
            {"disabled_groups": ["no-such-group"]},
            {"disabled_groups": "task-plan-files"},
        ):
            with self.subTest(data=data), self.assertRaises(SC.ScopeConsentError):
                SC.validate_local_config(data)

    def test_unreadable_file_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "local.json"
            path.write_text("{not json", encoding="utf-8")
            with self.assertRaisesRegex(SC.ScopeConsentError, "local.json"):
                SC.load_local_config(path)

    def test_disabled_group_leaves_every_host(self) -> None:
        config = {"private_folders": ["~/Private"], "disabled_groups": ["task-plan-files", "private-folders"]}
        for agent in SC.RULE_AGENTS:
            with self.subTest(agent=agent):
                rendered = SC.render_host_rules(agent, HOME, config, EXAMPLE_GROUPS)
                blob = json.dumps(rendered["rules"]) + rendered.get("text", "")
                self.assertNotIn("TASKS.md", blob)
                self.assertNotIn("Private", blob)
                self.assertIn("git", blob)
        self.assertNotIn("TASKS.md", SC.snippet_for("kimi", HOME, config, EXAMPLE_GROUPS))
        self.assertNotIn("Private", SC.snippet_for("opencode", HOME, config, EXAMPLE_GROUPS))


class SnippetTests(unittest.TestCase):
    def test_opencode_snippet_holds_both_forms(self) -> None:
        text = SC.snippet_for("opencode", HOME, EXAMPLE_CONFIG, EXAMPLE_GROUPS)
        self.assertIn('# ---- OpenCode V2 (2.x): top-level "permissions" array ----', text)
        self.assertIn('# ---- OpenCode V1 (1.x): top-level "permission" object ----', text)
        self.assertIn("opencode.json may\n# hold keys", text)
        v2, v1 = snippet_json_sections(text)
        self.assertEqual(v2, {"permissions": EXPECTED_OPENCODE_V2})
        self.assertEqual(v1, EXPECTED_OPENCODE_V1)

    def test_kimi_snippet(self) -> None:
        text = SC.snippet_for("kimi", HOME, EXAMPLE_CONFIG, EXAMPLE_GROUPS)
        self.assertIn("They need Kimi Code 2.6.0 or later", text)
        self.assertIn("one malformed entry makes Kimi ignore the\n# whole [permission] section", text)
        tables = re.findall(
            r'\[\[permission\.rules\]\]\ndecision = "ask"\npattern = "([^"\n]+)"\nreason = "scope-consent group (\d): ([a-z ]+)"\n',
            text,
        )
        self.assertEqual([(pattern, int(number)) for pattern, number, _title in tables], EXPECTED_KIMI)
        for _pattern, number, title in tables:
            self.assertEqual(title, TITLES[int(number)])
        if tomllib is not None:
            parsed = tomllib.loads(text)["permission"]["rules"]
            self.assertEqual([rule["pattern"] for rule in parsed], [pattern for pattern, _number in EXPECTED_KIMI])
            self.assertEqual({rule["decision"] for rule in parsed}, {"ask"})

    def test_snippets_are_only_for_snippet_hosts(self) -> None:
        for agent in ("claude", "codex", "grok", "copilot"):
            with self.subTest(agent=agent), self.assertRaises(SC.ScopeConsentError):
                SC.snippet_for(agent, HOME)


class TomlConflictTests(unittest.TestCase):
    def test_grok_user_permission_table(self) -> None:
        for text in (
            '[permission]\nallow = ["Bash(ls *)"]\n',
            '[ permission ]\n',
            '[[permission.rules]]\naction = "ask"\ntool = "bash"\n',
            '[permission.extra]\nx = 1\n',
            'permission.ask = ["Bash(x *)"]\n[ui]\n',
            'permission = { ask = [] }\n',
        ):
            with self.subTest(text=text):
                self.assertIsNotNone(SC.block_conflict_reason("grok", text))
        for text in (
            "",
            '[ui]\npermission = "x"\n',
            '# [permission]\nmodel = "x"\n',
            "\n".join([SC.block_markers()[0], "[permission]", 'ask = ["Bash(x *)"]', SC.block_markers()[1], ""]),
        ):
            with self.subTest(text=text):
                self.assertIsNone(SC.block_conflict_reason("grok", text))

    def test_codewhale_rules_array(self) -> None:
        self.assertIsNotNone(SC.block_conflict_reason("codewhale", 'rules = [{ tool = "bash", action = "ask" }]\n'))
        self.assertIsNotNone(SC.block_conflict_reason("codewhale", '[rules]\ntool = "bash"\n'))
        self.assertIsNone(SC.block_conflict_reason("codewhale", '[[rules]]\ntool = "bash"\naction = "deny"\n'))
        self.assertIsNone(SC.block_conflict_reason("codewhale", ""))


class InstructionBlockTests(unittest.TestCase):
    START = "<!-- ai-agents-skills:scope-consent:start -->"
    END = "<!-- ai-agents-skills:scope-consent:end -->"
    OTHER = "<!-- ai-agents-skills:zotero:start -->\nz\n<!-- ai-agents-skills:zotero:end -->\n"

    def test_statuses(self) -> None:
        block = f"{self.START}\nx\n{self.END}\n"
        self.assertEqual(SC.instruction_block_status("user text\n" + block + self.OTHER), "first")
        self.assertEqual(SC.instruction_block_status(self.OTHER + block), "not-first")
        self.assertEqual(SC.instruction_block_status(self.OTHER), "missing")
        self.assertEqual(SC.instruction_block_status(block + block), "malformed")
        self.assertEqual(SC.instruction_block_status(f"{self.END}\n{self.START}\n"), "malformed")

    def test_doctor_paths_match_the_installer_targets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, clear=False) as env:
            env.pop("XDG_CONFIG_HOME", None)
            env.pop("KIMI_CODE_HOME", None)
            root = Path(tmp)
            for agent, paths in SC.target_paths(root).items():
                with self.subTest(agent=agent):
                    target = target_for(root, agent)
                    self.assertEqual(paths["instructions"], target.instructions_file)
                    self.assertEqual(paths["home"], target.home)


class _OpenRecorder:
    """Record every path the process opens while active (audit hooks cannot be removed)."""

    installed = False
    paths: list[str] | None = None

    @classmethod
    def hook(cls, event: str, args: tuple[Any, ...]) -> None:
        if cls.paths is not None and event == "open" and args and isinstance(args[0], (str, bytes, os.PathLike)):
            cls.paths.append(os.path.abspath(os.fsdecode(args[0])))

    @classmethod
    def start(cls) -> None:
        if not cls.installed:
            sys.addaudithook(cls.hook)
            cls.installed = True
        cls.paths = []

    @classmethod
    def stop(cls) -> list[str]:
        paths, cls.paths = cls.paths or [], None
        return paths


def snapshot(root: Path) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for path in sorted(root.rglob("*")):
        info = path.lstat()
        result[path.relative_to(root).as_posix()] = (
            info.st_mode,
            info.st_mtime_ns,
            path.read_bytes() if path.is_file() and not path.is_symlink() else None,
        )
    return result


class DoctorTests(unittest.TestCase):
    """The read-only report on a fake root."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.claude_rules = SC.rules_for("claude", self.root)

    def write(self, relative: str, text: str) -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def block(self, body: str) -> str:
        start, end = SC.block_markers()
        return f"{start}\n{body.strip()}\n{end}\n"

    def build_fake_root(self) -> None:
        user = {
            "permissions": {
                "allow": ["Bash(ls *)"],
                "ask": ["Bash(git rebase *)", *self.claude_rules[:5]],
                "deny": ["Read(./.env)"],
            },
            "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo done"}]}]},
        }
        settings = self.write(".claude/settings.json", json.dumps(user))
        self.write(
            ".claude/CLAUDE.md",
            "<!-- ai-agents-skills:scope-consent:start -->\nx\n<!-- ai-agents-skills:scope-consent:end -->\n",
        )
        self.write(
            ".codex/AGENTS.md",
            "<!-- ai-agents-skills:zotero:start -->\nz\n<!-- ai-agents-skills:zotero:end -->\n"
            "<!-- ai-agents-skills:scope-consent:start -->\nx\n<!-- ai-agents-skills:scope-consent:end -->\n",
        )
        self.write(".codex/rules/ai-agents-skills.rules", SC.rules_for("codex", self.root))
        self.write(".grok/config.toml", '[permission]\nallow = ["Bash(ls *)"]\n')
        self.write(".codewhale/permissions.toml", self.block(SC.rules_for("codewhale", self.root)))
        self.write(".kimi-code/config.toml", 'api_key = "KIMI-DOCTOR-CANARY"\n')
        self.write(".kimi-code/AGENTS.md", "user notes\n")
        self.write(".config/opencode/opencode.json", '{"provider": {"key": "OPENCODE-DOCTOR-CANARY"}}\n')
        owned = [
            {"file": str(settings), "json_path": ["permissions", "ask"], "value": value,
             "existed_before": value == "Bash(git rebase *)", "user_removed": False}
            for value in self.claude_rules[:8]
        ]
        state = {
            "schema_version": 1,
            "artifacts": [
                {"agent": "claude", "skill": "scope-consent", "artifact": str(self.root / ".claude" / "CLAUDE.md")},
                {"agent": "claude", "skill": "scope-consent", "artifact": str(settings),
                 "artifact_type": "settings-list-merge", "setting_path": ["permissions", "ask"],
                 "owned_strings": owned},
                {"agent": "grok", "skill": "zotero", "artifact": str(self.root / ".grok" / "skills" / "zotero" / "SKILL.md")},
            ],
            "runs": [],
            "uninstall_records": [],
        }
        self.write(".ai-agents-skills/state.json", json.dumps(state))

    def run_doctor(self) -> tuple[dict[str, Any], list[str]]:
        _OpenRecorder.start()
        try:
            report = SC.doctor(self.root)
        finally:
            opened = _OpenRecorder.stop()
        return report, opened

    def test_report_on_a_fake_root(self) -> None:
        self.build_fake_root()
        report, _opened = self.run_doctor()
        self.assertEqual(report["status"], "ok")
        self.assertTrue(report["read_only"])
        self.assertEqual(report["installer_state"]["status"], "present")
        self.assertEqual(report["local_config"]["status"], "absent")
        targets = report["targets"]
        self.assertEqual(list(targets), list(SC.DOCTOR_AGENTS))

        claude = targets["claude"]
        self.assertEqual(claude["scope_consent_block"]["status"], "first")
        self.assertTrue(claude["scope_consent_skill"])
        rules = claude["rules"]
        self.assertEqual(rules["status"], "partial")
        self.assertEqual(rules["present"], 5)
        self.assertEqual(rules["expected"], len(self.claude_rules))
        self.assertEqual(rules["missing"], self.claude_rules[5:])
        # The user's own "Bash(git rebase *)" was there first, so it is never listed.
        self.assertEqual(rules["owned_removed"], self.claude_rules[5:8])
        self.assertEqual(rules["ownership_record"], "present")

        self.assertEqual(targets["codex"]["scope_consent_block"]["status"], "not-first")
        self.assertEqual(targets["codex"]["rules"]["status"], "current")
        self.assertEqual(targets["codex"]["rules"]["present"], targets["codex"]["rules"]["expected"])

        grok = targets["grok"]
        self.assertTrue(grok["installed"])
        self.assertFalse(grok["scope_consent_skill"])
        self.assertEqual(grok["scope_consent_block"]["status"], "no-file")
        self.assertEqual(grok["rules"]["status"], "missing")
        self.assertIn("[permission]", grok["rules"]["user_table_conflict"])

        codewhale = targets["codewhale"]
        self.assertEqual(codewhale["scope_consent_block"]["status"], "not-loaded")
        self.assertEqual(codewhale["rules"]["status"], "current")
        self.assertIsNone(codewhale["rules"]["user_table_conflict"])

        for agent in ("kimi", "opencode"):
            with self.subTest(agent=agent):
                self.assertEqual(targets[agent]["rules"]["status"], "not checked")
        self.assertEqual(targets["kimi"]["scope_consent_block"]["status"], "missing")
        self.assertEqual(targets["deepseek"], {
            "home": str(self.root / ".deepseek"), "home_present": False, "installed": False,
        })

        warnings = "\n".join(report["warnings"])
        self.assertIn("grok: installed without the scope-consent block", warnings)
        self.assertIn("codex: the scope-consent block is not the first managed block", warnings)
        self.assertIn("claude: 3 owned rule(s) were removed by hand", warnings)
        self.assertNotIn("KIMI-DOCTOR-CANARY", json.dumps(report))
        self.assertNotIn("OPENCODE-DOCTOR-CANARY", json.dumps(report))

    def test_doctor_never_opens_secret_bearing_configs_and_writes_nothing(self) -> None:
        self.build_fake_root()
        self.write(".config/opencode/opencode.jsonc", "{}\n")
        before = snapshot(self.root)
        report, opened = self.run_doctor()
        self.assertEqual(snapshot(self.root), before)
        self.assertIn(str(self.root / ".claude" / "settings.json"), opened)
        for forbidden in (
            self.root / ".kimi-code" / "config.toml",
            self.root / ".config" / "opencode" / "opencode.json",
            self.root / ".config" / "opencode" / "opencode.jsonc",
        ):
            self.assertNotIn(str(forbidden), opened)
        self.assertEqual(report["targets"]["kimi"]["rules"]["status"], "not checked")

    def test_doctor_reads_the_local_list_and_flags_an_invalid_one(self) -> None:
        self.build_fake_root()
        local = SC.local_config_path(self.root)
        local.parent.mkdir(parents=True)
        local.write_text(json.dumps({"private_folders": ["~/Private"]}), encoding="utf-8")
        report, _ = self.run_doctor()
        self.assertEqual(report["local_config"]["status"], "valid")
        self.assertEqual(report["local_config"]["private_folders"], 1)
        self.assertEqual(report["targets"]["claude"]["rules"]["expected"], len(self.claude_rules) + 2)
        local.write_text('{"private_folder": []}', encoding="utf-8")
        report, _ = self.run_doctor()
        self.assertEqual(report["local_config"]["status"], "invalid")
        self.assertTrue(any(item.startswith("local list:") for item in report["warnings"]))

    def test_doctor_without_state_or_homes(self) -> None:
        report, _ = self.run_doctor()
        self.assertEqual(report["installer_state"]["status"], "absent")
        self.assertEqual(report["warnings"], [])
        for agent, item in report["targets"].items():
            with self.subTest(agent=agent):
                self.assertFalse(item["home_present"])
                self.assertNotIn("rules", item)

    def test_symlinked_and_differing_files(self) -> None:
        self.write(".codex/rules/ai-agents-skills.rules", "# edited by hand\n")
        self.write(".grok/config.toml", self.block("[permission]\nask = []"))
        report, _ = self.run_doctor()
        self.assertEqual(report["targets"]["codex"]["rules"]["status"], "differs")
        self.assertEqual(report["targets"]["grok"]["rules"]["status"], "differs")
        if os.name == "nt":
            return
        real = self.write("elsewhere.json", "{}")
        (self.root / ".claude").mkdir()
        (self.root / ".claude" / "settings.json").symlink_to(real)
        report, _ = self.run_doctor()
        self.assertEqual(report["targets"]["claude"]["rules"]["status"], "symlink")


def cli_env(home: Path) -> dict[str, str]:
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1"}
    if os.name == "nt":
        env.update({"USERPROFILE": str(home), "SYSTEMROOT": os.environ.get("SYSTEMROOT", "")})
    return env


def run_cli(home: Path, *args: str, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", str(SCRIPT), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={**cli_env(home), **(extra_env or {})},
        check=False,
    )


class CommandLineTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()

    def test_rules_prints_what_the_installer_writes(self) -> None:
        for agent in SC.RULE_AGENTS:
            with self.subTest(agent=agent):
                completed = run_cli(self.home, "rules", agent)
                self.assertEqual(completed.returncode, 0, completed.stderr)
                payload = json.loads(completed.stdout)
                rendered = SC.render_host_rules(agent, self.home)
                self.assertEqual(payload["rules"], rendered["rules"])
                self.assertEqual(payload.get("text"), rendered.get("text"))
                self.assertEqual(payload["path"], str(rendered["path"]))
                self.assertEqual(payload["count"], len(rendered["rules"]))
                self.assertFalse(payload["local_config"]["present"])

    def test_rules_and_snippet_use_the_local_list(self) -> None:
        local = SC.local_config_path(self.home)
        local.parent.mkdir(parents=True)
        local.write_text(json.dumps({"private_folders": ["~/Private"]}), encoding="utf-8")
        payload = json.loads(run_cli(self.home, "rules", "claude").stdout)
        self.assertTrue(payload["local_config"]["present"])
        self.assertIn("Read(~/Private/**)", payload["rules"])
        self.assertIn("Read(~/Private/**)", run_cli(self.home, "snippet", "kimi").stdout)
        local.write_text('{"private_folders": ["Private"]}', encoding="utf-8")
        completed = run_cli(self.home, "rules", "claude")
        self.assertEqual(completed.returncode, 1)
        self.assertIn("must start with ~/ or /", completed.stderr)
        self.assertEqual(completed.stdout, "")

    @unittest.skipIf(os.name == "nt", "XDG_DATA_HOME is the POSIX data folder")
    def test_rules_read_a_data_folder_only_inside_the_home_folder(self) -> None:
        # The installer ignores a data folder outside the home it installs to,
        # so the rules command must too, or it would print rules never written.
        with tempfile.TemporaryDirectory() as elsewhere:
            outside = Path(elsewhere).resolve()
            inside = self.home / "data"
            for base, folder in ((outside, "~/Outside"), (inside, "~/Inside")):
                local = base / "ai-agents-skills" / "scope-consent" / "local.json"
                local.parent.mkdir(parents=True)
                local.write_text(json.dumps({"private_folders": [folder]}), encoding="utf-8")

            ignored = json.loads(run_cli(self.home, "rules", "claude", extra_env={"XDG_DATA_HOME": str(outside)}).stdout)
            self.assertNotIn("Read(~/Outside/**)", ignored["rules"])
            self.assertFalse(ignored["local_config"]["present"])
            self.assertEqual(ignored["local_config"]["path"], str(SC.local_config_path(self.home, platform="linux")))

            used = json.loads(run_cli(self.home, "rules", "claude", extra_env={"XDG_DATA_HOME": str(inside)}).stdout)
            self.assertIn("Read(~/Inside/**)", used["rules"])
            self.assertTrue(used["local_config"]["present"])

    def test_wrong_agents_are_usage_errors(self) -> None:
        for args, message in (
            (("rules", "kimi"), "run 'snippet kimi'"),
            (("rules", "opencode"), "run 'snippet opencode'"),
            (("rules", "copilot"), "no rules for 'copilot' in this version"),
            (("snippet", "claude"), "run 'rules claude'"),
            (("snippet", "deepseek"), "no snippet for 'deepseek'"),
        ):
            with self.subTest(args=args):
                completed = run_cli(self.home, *args)
                self.assertEqual(completed.returncode, 2)
                self.assertIn(message, completed.stderr)

    def test_snippets_print_text(self) -> None:
        opencode = run_cli(self.home, "snippet", "opencode")
        self.assertEqual(opencode.returncode, 0, opencode.stderr)
        v2, v1 = snippet_json_sections(opencode.stdout)
        self.assertIn({"action": "shell", "resource": "git rebase *", "effect": "ask"}, v2["permissions"])
        self.assertEqual(v1["permission"]["bash"]["git rebase"], "ask")
        kimi = run_cli(self.home, "snippet", "kimi")
        self.assertEqual(kimi.returncode, 0, kimi.stderr)
        self.assertIn('pattern = "Bash(git rebase{, *{,/**}})"', kimi.stdout)

    def test_doctor_with_root(self) -> None:
        (self.home / ".claude").mkdir()
        completed = run_cli(self.home, "doctor", "--root", str(self.home))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["targets"]["claude"]["rules"]["status"], "no-file")
        missing = run_cli(self.home, "doctor", "--root", str(self.home / "absent"))
        self.assertEqual(missing.returncode, 2)


class RuntimeInstallGateTests(unittest.TestCase):
    """The shipped files pass the installer's runtime gate."""

    def setUp(self) -> None:
        self.manifests = load_manifests()
        self.spec = self.manifests["runtime"]["skills"]["scope-consent-runtime"]

    def test_every_file_is_declared_and_passes_the_gate(self) -> None:
        declared = {entry["source"] for entry in self.spec["files"]}
        shipped = {path.relative_to(RUNTIME_SOURCE_ROOT).as_posix() for path in RUNTIME_DIR.iterdir()}
        self.assertEqual(declared, shipped)
        for entry in self.spec["files"]:
            source = RUNTIME_SOURCE_ROOT / entry["source"]
            with self.subTest(source=entry["source"]):
                self.assertIsNone(runtime_source_block_reason(source, entry))
                self.assertFalse(has_sensitive_material(source.read_text(encoding="utf-8")))
        inventory = runtime_inventory(RUNTIME_SOURCE_ROOT)
        rows = [row for row in inventory["entries"] if row["path"].startswith("skills/scope-consent-runtime/")]
        self.assertEqual(len(rows), 4)
        self.assertEqual({row["classification"] for row in rows}, {"candidate"})

    def test_rendered_outputs_hold_no_persistence_marker(self) -> None:
        # The renderers live in runtime text, so their fixed strings are gated too. The one exception is the ask
        # rules of the "background processes and schedules" group, which guard against these very commands: a marker
        # may appear only in a line that one of those rules renders to.
        markers = ("crontab -", " crontab ", "systemctl enable", "launchctl load")
        groups = SC.load_action_groups()
        self.assertEqual(sum(group["id"] == "background-schedules" for group in groups), 1)
        # The same groups, with the background group reduced to one command that renders no marker.
        reduced = [dict(group, commands=[["disown"]]) if group["id"] == "background-schedules" else group
                   for group in groups]

        def lines(value: object) -> list[str]:
            if isinstance(value, dict):
                return [line for item in value.values() for line in lines(item)]
            if isinstance(value, (list, tuple)):
                return [line for item in value for line in lines(item)]
            return str(value).splitlines()

        for agent in SC.RULE_AGENTS:
            without = set(lines(SC.render_host_rules(agent, HOME, groups=reduced)))
            guards = {line for line in lines(SC.render_host_rules(agent, HOME, groups=groups))
                      if line not in without and any(marker in line.lower() for marker in markers)}
            with self.subTest(agent=agent):
                for line in lines(SC.render_host_rules(agent, HOME)):
                    if line not in guards:
                        for marker in markers:
                            self.assertNotIn(marker, line.lower())

    def test_systemctl_asks_only_for_state_changing_subcommands(self) -> None:
        # Read-only calls (list-units, status, show, is-active) do not ask; changes to units or the system do.
        rules = SC.render_host_rules("claude", HOME, platform="linux")["rules"]
        for expected in ("Bash(systemctl start *)", "Bash(systemctl enable *)", "Bash(systemctl daemon-reload *)",
                         "Bash(systemctl --user stop *)", "Bash(systemctl --user mask *)"):
            self.assertIn(expected, rules)
        for absent in ("Bash(systemctl *)", "Bash(systemctl list-units *)", "Bash(systemctl status *)",
                       "Bash(systemctl --user show *)", "Bash(systemctl is-active *)"):
            self.assertNotIn(absent, rules)
        self.assertEqual(sum(rule.startswith("Bash(systemctl ") for rule in rules), 82)

    def test_manifests_declare_a_runtime_backed_skill(self) -> None:
        skills = self.manifests["skills"]["skills"]
        skill = skills["scope-consent-runtime"]
        self.assertIn("python-runtime", skill["required_dependencies"])
        self.assertIn("offline-smoke", skill["verification"])
        # The runtime is a skill of its own, in the profiles of scope-consent,
        # which keeps no runtime, so OpenClaw still receives its SKILL.md.
        self.assertEqual(skill["profiles"], skills["scope-consent"]["profiles"])
        self.assertNotIn("scope-consent", self.manifests["runtime"]["skills"])
        self.assertNotIn("python-runtime", skills["scope-consent"]["required_dependencies"])
        self.assertIn("scope-consent-runtime", self.manifests["runtime"]["runtime_profiles"]["full"]["skills"])
        self.assertEqual(
            selected_runtime_skills(self.manifests, {"scope-consent-runtime"}), ["scope-consent-runtime"]
        )
        self.assertEqual(
            runtime_command_target(self.manifests, "scope-consent-runtime", "linux"),
            "skills/scope-consent-runtime/run_scope_consent.sh",
        )
        self.assertEqual(
            runtime_command_target(self.manifests, "scope-consent-runtime", "windows", "run_skill.ps1"),
            "skills/scope-consent-runtime/run_scope_consent.ps1",
        )
        smoke = self.spec["smoke"]
        self.assertEqual(smoke["args"], ["rules", "claude"])
        # On Windows the home folder and the local list come from these, not
        # HOME, so the smoke points both into its own home.
        self.assertEqual(smoke["env"], {"LOCALAPPDATA": "{home}/AppData/Local", "USERPROFILE": "{home}"})
        self.assertEqual(smoke["writes"], [])
        self.assertEqual(set(smoke["safety"].values()), {"forbidden"})
        self.assertEqual(smoke["safety"]["config_write"], "forbidden")
        self.assertEqual(smoke["safety"]["network"], "forbidden")


@unittest.skipIf(os.name == "nt", "the POSIX launcher and the temporary smoke install are not native Windows targets")
class OfflineSmokeTests(unittest.TestCase):
    def test_launcher_meets_the_smoke_contract(self) -> None:
        if shutil.which("bash") is None:
            self.skipTest("bash is not available")
        smoke = load_manifests()["runtime"]["skills"]["scope-consent-runtime"]["smoke"]
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            env = cli_env(home)
            env["AAS_RUNTIME_PYTHON"] = sys.executable
            env.update(smoke["env_canaries"])
            completed = subprocess.run(
                ["bash", str(LAUNCHER), *smoke["args"]],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                check=False,
                timeout=smoke["timeout_seconds"],
            )
            self.assertEqual(judge_expect(smoke["expect"], completed, home), [], completed.stderr)
            for value in smoke["env_canaries"].values():
                self.assertNotIn(value, completed.stdout + completed.stderr)
            self.assertEqual(sorted(path.name for path in home.iterdir()), [])

    def test_temporary_install_runs_the_smoke(self) -> None:
        result = run_runtime_smoke(load_manifests(), skills={"scope-consent-runtime"})
        self.assertEqual(result["status"], "ok", result["results"])
        self.assertEqual(result["checked"], 1)


if __name__ == "__main__":
    unittest.main()
