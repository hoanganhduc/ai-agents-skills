#!/usr/bin/env python3
"""Host ask rules for the seven scope-consent action groups.

One source of truth: the group list lives in ``action_groups.json`` beside this
file, and the per-host renderers live in this module.  The installer imports the
module by path and calls the pure functions below; the runtime launcher runs it
as a command:

    rules <agent>          print the exact rules the installer writes for <agent>
    snippet <agent>        print the paste-in snippet for opencode or kimi
    doctor [--root ROOT]   report, without writing anything, what each target has

The rule strings are chosen by ai-agents-skills within the seven groups the user
approved; no host ships them.  A host matches a command as it is written, so a
rule asks for the usual spellings of an action and is not a security boundary.

Standard library only; runs on Python 3.10 and later.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Callable, Iterable, Mapping

DATA_FILE = Path(__file__).with_name("action_groups.json")
SCHEMA_VERSION = 1

# Agents the installer writes rules for, and agents that get a paste-in snippet.
RULE_AGENTS = ("claude", "antigravity", "codex", "grok", "codewhale")
SNIPPET_AGENTS = ("opencode", "kimi")
# Every target that can carry the scope-consent instruction block.  OpenClaw is
# left out: the installer writes no instruction block there.
DOCTOR_AGENTS = (
    "claude",
    "codex",
    "deepseek",
    "codewhale",
    "copilot",
    "opencode",
    "antigravity",
    "grok",
    "kimi",
    "chatgpt-local-coder",
)

SKILL = "scope-consent"
PRIVATE_GROUP_ID = "private-folders"
# Managed-block id for the TOML blocks in Grok's config.toml and CodeWhale's
# permissions.toml.  The markers match installer/ai_agents_skills/toml_merge.py.
MANAGED_ID = "scope-consent-rules"
MANAGED_BY = "ai-agents-skills"
CODEX_RULES_FILE_NAME = "ai-agents-skills.rules"
RUNNER_NAME = "run_skill.sh"
ASK_JSON_PATH = ("permissions", "ask")
LOCAL_CONFIG_NAME = "local.json"
LOCAL_CONFIG_KEYS = frozenset({"private_folders", "disabled_groups"})
INSTALLER_STATE = (".ai-agents-skills", "state.json")

# The kinds of group items, in the order rules are emitted.  A script option is
# an option word that may stand anywhere after the script name, such as the
# ``--send`` of ``run_zot.sh get ... --send telegram <chat>``.
ITEM_KINDS = (
    "commands",
    "scripts",
    "script_options",
    "claude_tools",
    "home_files",
    "home_folders",
    "project_files",
    "project_folders",
    "file_names",
    "folder_names",
)
GROUP_KEYS = frozenset({"number", "id", "title", *ITEM_KINDS})
SCRIPT_KEYS = frozenset({"script", "args", "runner_command", "relative_paths"})
SCRIPT_OPTION_KEYS = frozenset({"script", "option"})
# Item kinds whose Antigravity, Grok and CodeWhale rules hold an absolute path
# under the home folder.  For a Windows target those paths are not written: how
# each host spells and compares a Windows path in a rule is unverified.
ABSOLUTE_PATH_KINDS = {
    "antigravity": frozenset({"home_files", "home_folders", "private_folders"}),
    "grok": frozenset({"home_files", "home_folders", "private_folders"}),
    "codewhale": frozenset({"home_files"}),
}
WINDOWS_PATH_REASON = (
    "absolute paths are not written for a Windows target in this version, because how this host "
    "matches a Windows path in a rule is unverified"
)
# Why a TOML block is left out of a file the user already set up.  The
# installer's complete-install check accepts these skips as declared exclusions.
GROK_PERMISSION_TABLE_REASON = (
    "the file already has a user [permission] table; add the scope-consent rules to it by hand"
)
GROK_PERMISSION_KEYS_REASON = "the file already sets permission keys; add the scope-consent rules to them by hand"
CODEWHALE_RULES_TABLE_REASON = "the file declares [rules] as a table; [[rules]] entries cannot be added to it"
CODEWHALE_RULES_ARRAY_REASON = "the file sets rules as an inline array; [[rules]] entries cannot be added to it"
USER_TABLE_REASONS = {
    "grok": frozenset({GROK_PERMISSION_TABLE_REASON, GROK_PERMISSION_KEYS_REASON}),
    "codewhale": frozenset({CODEWHALE_RULES_TABLE_REASON, CODEWHALE_RULES_ARRAY_REASON}),
}

_TOKEN_RE = re.compile(r"[^\s\"'\\(){}\[\]*?,#$`]+")
_OPTION_RE = re.compile(r"--[a-z0-9][a-z0-9-]*")
_NAME_RE = re.compile(r"[A-Za-z0-9_.-]+")
_TOOL_RE = re.compile(r"[A-Za-z0-9_-]+")
_GROUP_ID_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
# Characters that are special in at least one host's rule syntax.
_FOLDER_SPECIAL = frozenset("*?[]{}()!#$\"\\`")
_MANAGED_START_RE = re.compile(r"<!-- ai-agents-skills:\S+:start -->")
_INSTRUCTION_START = f"<!-- {MANAGED_BY}:{SKILL}:start -->"
_INSTRUCTION_END = f"<!-- {MANAGED_BY}:{SKILL}:end -->"


class ScopeConsentError(ValueError):
    """Invalid group data, an invalid local list, or an agent without rules."""


# ---------------------------------------------------------------------------
# Group data
# ---------------------------------------------------------------------------


def load_action_groups(path: Path | None = None) -> list[dict[str, Any]]:
    """Read and check the group list; ``path`` defaults to the packaged file."""

    source = DATA_FILE if path is None else Path(path)
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ScopeConsentError(f"cannot read the action group list {source}: {exc}") from exc
    return validate_action_groups(data)


def validate_action_groups(data: Any) -> list[dict[str, Any]]:
    """Return the groups of a parsed group list, or raise ScopeConsentError."""

    if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION:
        raise ScopeConsentError(f"the action group list must be an object with schema_version {SCHEMA_VERSION}")
    groups = data.get("groups")
    if not isinstance(groups, list) or not groups:
        raise ScopeConsentError("the action group list must hold a non-empty groups list")
    numbers: set[int] = set()
    ids: set[str] = set()
    for index, group in enumerate(groups):
        where = f"group {index + 1}"
        if not isinstance(group, dict):
            raise ScopeConsentError(f"{where} must be an object")
        unknown = sorted(set(group) - GROUP_KEYS)
        if unknown:
            raise ScopeConsentError(f"{where} has unknown keys: {', '.join(unknown)}")
        number = group.get("number")
        if type(number) is not int or number < 1 or number in numbers:
            raise ScopeConsentError(f"{where} needs a unique positive integer number")
        group_id = group.get("id")
        if not isinstance(group_id, str) or not _GROUP_ID_RE.fullmatch(group_id) or group_id in ids:
            raise ScopeConsentError(f"{where} needs a unique kebab-case id")
        title = group.get("title")
        if not isinstance(title, str) or not title.strip() or "\n" in title:
            raise ScopeConsentError(f"{where} needs a one-line title")
        numbers.add(number)
        ids.add(group_id)
        for kind in ITEM_KINDS:
            items = group.get(kind, [])
            if not isinstance(items, list):
                raise ScopeConsentError(f"{where} {kind} must be a list")
            for item in items:
                _check_item(kind, item, f"{where} {kind}")
    if PRIVATE_GROUP_ID not in ids:
        raise ScopeConsentError(f"the action group list has no {PRIVATE_GROUP_ID} group")
    return groups


def _check_item(kind: str, item: Any, where: str) -> None:
    if kind == "commands":
        _check_tokens(item, where)
    elif kind == "scripts":
        if not isinstance(item, dict) or set(item) - SCRIPT_KEYS:
            raise ScopeConsentError(f"{where}: a script needs script, args and optional runner_command or relative_paths")
        script = item.get("script")
        if not isinstance(script, str) or not _NAME_RE.fullmatch(script) or script in {".", ".."}:
            raise ScopeConsentError(f"{where}: script must be a file name")
        _check_tokens(item.get("args"), where)
        runner_command = item.get("runner_command")
        if runner_command is not None:
            _check_relative(runner_command, where)
            if runner_command.rsplit("/", 1)[-1] != script:
                raise ScopeConsentError(f"{where}: runner_command must end in {script}")
        relative_paths = item.get("relative_paths", [])
        if not isinstance(relative_paths, list):
            raise ScopeConsentError(f"{where}: relative_paths must be a list")
        for relative in relative_paths:
            _check_relative(relative, where, dot_prefix=True)
            if relative.rsplit("/", 1)[-1] != script:
                raise ScopeConsentError(f"{where}: relative path {relative!r} must end in {script}")
    elif kind == "script_options":
        if not isinstance(item, dict) or set(item) != SCRIPT_OPTION_KEYS:
            raise ScopeConsentError(f"{where}: a script option needs exactly script and option")
        script = item.get("script")
        if not isinstance(script, str) or not _NAME_RE.fullmatch(script) or script in {".", ".."}:
            raise ScopeConsentError(f"{where}: script must be a file name")
        option = item.get("option")
        if not isinstance(option, str) or not _OPTION_RE.fullmatch(option):
            raise ScopeConsentError(f"{where}: option must be one long option word such as --send")
    elif kind == "claude_tools":
        if not isinstance(item, str) or not _TOOL_RE.fullmatch(item):
            raise ScopeConsentError(f"{where}: a tool name may hold only letters, digits, '_' and '-'")
    elif kind in {"home_files", "home_folders", "project_files", "project_folders"}:
        _check_relative(item, where)
    else:
        if not isinstance(item, str) or not _NAME_RE.fullmatch(item) or item in {".", ".."}:
            raise ScopeConsentError(f"{where}: {item!r} must be a single file or folder name")


def _check_tokens(tokens: Any, where: str) -> None:
    if not isinstance(tokens, list) or not tokens:
        raise ScopeConsentError(f"{where}: a command must be a non-empty list of words")
    for token in tokens:
        if not isinstance(token, str) or not _TOKEN_RE.fullmatch(token):
            raise ScopeConsentError(f"{where}: {token!r} is not a plain command word")


def _check_relative(value: Any, where: str, *, dot_prefix: bool = False) -> None:
    if not isinstance(value, str):
        raise ScopeConsentError(f"{where}: a path must be a string")
    body = value[2:] if dot_prefix and value.startswith("./") else value
    parts = body.split("/")
    if not body or any(part in {"", ".", ".."} or not _NAME_RE.fullmatch(part) for part in parts):
        raise ScopeConsentError(f"{where}: {value!r} is not a plain relative path")


def _group_list(groups: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    return load_action_groups() if groups is None else validate_action_groups(
        {"schema_version": SCHEMA_VERSION, "groups": groups}
    )


# ---------------------------------------------------------------------------
# The user's local list
# ---------------------------------------------------------------------------


def _is_windows(platform: str | None) -> bool:
    return os.name == "nt" if platform is None else platform == "windows"


def _resolved_within(path: Path, base: Path) -> bool:
    # The installer's rule for a relocated folder: inside ``base`` once links
    # are resolved.
    candidate = os.path.normcase(str(Path(path).resolve(strict=False)))
    root = os.path.normcase(str(Path(base).resolve(strict=False)))
    try:
        return os.path.commonpath([candidate, root]) == root
    except ValueError:
        return False


def state_dir(home: Path, environ: Mapping[str, str] | None = None, platform: str | None = None) -> Path:
    """Folder that holds the user's local list.

    POSIX: ``$XDG_DATA_HOME/ai-agents-skills/scope-consent`` when ``environ`` sets
    XDG_DATA_HOME to an absolute folder inside ``home``, else
    ``<home>/.local/share/ai-agents-skills/scope-consent``.  Windows: the same
    under ``%LOCALAPPDATA%``, else ``<home>/AppData/Local``.  A folder outside
    ``home`` is ignored, as the installer ignores it when it plans, so the
    ``rules`` command and the installer read the same list.  ``environ``
    defaults to no variables at all, so a caller decides whether the process
    environment applies (the CLI passes ``os.environ`` unless --root is given).
    """

    env: Mapping[str, str] = {} if environ is None else environ
    home = Path(home)
    if _is_windows(platform):
        name, default, target_path = "LOCALAPPDATA", home / "AppData" / "Local", PureWindowsPath
    else:
        name, default, target_path = "XDG_DATA_HOME", home / ".local" / "share", PurePosixPath
    base = env.get(name) or ""
    usable = (
        bool(base)
        and target_path(base).is_absolute()
        and Path(base).is_absolute()
        and _resolved_within(Path(base), home)
    )
    return (Path(base) if usable else default) / MANAGED_BY / SKILL


def local_config_path(home: Path, environ: Mapping[str, str] | None = None, platform: str | None = None) -> Path:
    """Path of the user's local list, ``<state_dir>/local.json``."""

    return state_dir(home, environ, platform) / LOCAL_CONFIG_NAME


def empty_local_config() -> dict[str, list[str]]:
    """The local list that applies when the user has written none."""

    return {"private_folders": [], "disabled_groups": []}


def load_local_config(path: Path, groups: list[dict[str, Any]] | None = None) -> dict[str, list[str]]:
    """Read the user's local list; a missing file is an empty list.

    Raises ScopeConsentError when the file cannot be read, is not JSON, or does
    not follow the format described in ``validate_local_config``.
    """

    path = Path(path)
    if not path.exists():
        return empty_local_config()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ScopeConsentError(f"cannot read the local list {path}: {exc}") from exc
    try:
        return validate_local_config(data, groups)
    except ScopeConsentError as exc:
        raise ScopeConsentError(f"{path}: {exc}") from exc


def validate_local_config(data: Any, groups: list[dict[str, Any]] | None = None) -> dict[str, list[str]]:
    """Check and normalize a local list.

    The list is a JSON object with two optional keys: ``private_folders``, a list
    of folders written as ``~/<path>`` or as an absolute POSIX path, and
    ``disabled_groups``, a list of group ids the user switches off.  Nothing
    else is accepted, so a misspelled key cannot leave a folder ungated without
    notice.
    """

    if not isinstance(data, Mapping):
        raise ScopeConsentError("the local list must be a JSON object")
    unknown = sorted(str(key) for key in data if key not in LOCAL_CONFIG_KEYS)
    if unknown:
        raise ScopeConsentError(
            f"unknown keys {', '.join(unknown)}; the local list accepts only private_folders and disabled_groups"
        )
    raw_folders = data.get("private_folders", [])
    if not isinstance(raw_folders, list):
        raise ScopeConsentError("private_folders must be a list")
    folders: list[str] = []
    for raw in raw_folders:
        folder = normalize_private_folder(raw)
        if folder not in folders:
            folders.append(folder)
    raw_disabled = data.get("disabled_groups", [])
    if not isinstance(raw_disabled, list):
        raise ScopeConsentError("disabled_groups must be a list")
    known = [group["id"] for group in _group_list(groups)]
    disabled: list[str] = []
    for group_id in raw_disabled:
        if not isinstance(group_id, str) or group_id not in known:
            raise ScopeConsentError(f"unknown group id {group_id!r}; known ids: {', '.join(known)}")
        if group_id not in disabled:
            disabled.append(group_id)
    return {"private_folders": folders, "disabled_groups": disabled}


def normalize_private_folder(raw: Any) -> str:
    """Return a private folder as ``~/<path>`` or ``/<path>``, or raise ScopeConsentError.

    Windows drive paths, relative paths, ``..`` segments, the home folder itself,
    the filesystem root, and characters that are special in a host's rule syntax
    are refused.
    """

    if not isinstance(raw, str) or not raw:
        raise ScopeConsentError("a private folder must be a non-empty string")
    if raw != raw.strip() or any(ord(char) < 32 or ord(char) == 127 for char in raw):
        raise ScopeConsentError(f"private folder {raw!r} has surrounding spaces or control characters")
    special = sorted(set(raw) & _FOLDER_SPECIAL)
    if special:
        raise ScopeConsentError(f"private folder {raw!r} holds characters host rules treat as patterns: {''.join(special)}")
    if raw == "~" or raw.startswith("~/"):
        prefix, rest = "~/", raw[1:]
    elif raw.startswith("/"):
        prefix, rest = "/", raw
    else:
        raise ScopeConsentError(
            f"private folder {raw!r} must start with ~/ or /; Windows drive paths are not supported in this version"
        )
    parts = [part for part in rest.split("/") if part not in {"", "."}]
    if ".." in parts:
        raise ScopeConsentError(f"private folder {raw!r} must not contain '..'")
    if not parts:
        raise ScopeConsentError(f"private folder {raw!r} cannot be the home folder or the filesystem root")
    return prefix + "/".join(parts)


def _config(local_config: Mapping[str, Any] | None, groups: list[dict[str, Any]]) -> dict[str, list[str]]:
    if local_config is None:
        return empty_local_config()
    return validate_local_config(local_config, groups)


# ---------------------------------------------------------------------------
# Per-host renderers
# ---------------------------------------------------------------------------


def _words(tokens: Iterable[str]) -> str:
    return " ".join(tokens)


def _home_text(home: Path) -> str:
    return Path(home).as_posix().rstrip("/")


def _absolute_folder(folder: str, home: Path) -> str:
    return f"{_home_text(home)}/{folder[2:]}" if folder.startswith("~/") else folder


def _option_glob(item: Mapping[str, str]) -> str:
    # "*" crosses spaces and "/" on these hosts; no space after the option, so
    # "--send=telegram:1" matches as well as "--send telegram 1".
    return f"*{item['script']} * {item['option']}*"


def _claude(kind: str, item: Any, _home: Path) -> list[Any]:
    if kind == "commands":
        return [f"Bash({_words(item)} *)"]
    if kind == "scripts":
        # A trailing " *" matches the bare command only when it is the rule's
        # only wildcard, and this rule also starts with "*", so the script run
        # with nothing after its arguments needs a rule of its own.
        command = f"*{item['script']} {_words(item['args'])}"
        return [f"Bash({command})", f"Bash({command} *)"]
    if kind == "script_options":
        return [f"Bash({_option_glob(item)})"]
    if kind == "claude_tools":
        return [item]
    if kind == "home_files":
        return [f"Edit(~/{item})"]
    if kind == "home_folders":
        return [f"Edit(~/{item}/**)"]
    if kind == "project_files":
        return [f"Edit(**/{item})"]
    if kind == "project_folders":
        return [f"Edit(**/{item}/**)"]
    if kind == "file_names":
        return [f"Edit({item})"]
    if kind == "folder_names":
        return [f"Edit({item}/**)"]
    if kind == "private_folders":
        # "~/x" is home-relative; "//x" anchors at the filesystem root (a single
        # leading "/" would mean ~/.claude/x in the user settings file).
        anchor = item if item.startswith("~/") else f"/{item}"
        return [f"Read({anchor}/**)", f"Edit({anchor}/**)"]
    return []


def _antigravity(kind: str, item: Any, home: Path) -> list[Any]:
    if kind == "commands":
        return [f"command({_words(item)})"]
    if kind == "scripts":
        return [f"command({relative} {_words(item['args'])})" for relative in item.get("relative_paths", [])]
    if kind in {"home_files", "home_folders"}:
        return [f"write_file({_home_text(home)}/{item})"]
    if kind in {"project_files", "project_folders", "file_names", "folder_names"}:
        return [f"write_file({item})"]
    if kind == "private_folders":
        folder = _absolute_folder(item, home)
        return [f"read_file({folder})", f"write_file({folder})"]
    return []


def _codex(kind: str, item: Any, _home: Path) -> list[Any]:
    if kind == "commands":
        return [list(item)]
    if kind == "scripts":
        args = list(item["args"])
        patterns = [[item["script"], *args]]
        if item.get("runner_command"):
            patterns.append([RUNNER_NAME, item["runner_command"], *args])
        patterns.extend([relative, *args] for relative in item.get("relative_paths", []))
        return patterns
    return []


def _grok(kind: str, item: Any, home: Path) -> list[Any]:
    if kind == "commands":
        # A pattern without "*" is a plain prefix in Grok, so it also matches
        # the bare command, which "<command> *" may not.  One-word commands keep
        # only the "*" form: a plain "at" prefix would also match "atop".
        glob = f"Bash({_words(item)} *)"
        return [f"Bash({_words(item)})", glob] if len(item) > 1 else [glob]
    if kind == "scripts":
        # A pattern with "*" matches the whole command as a glob, so the " *"
        # form needs a space and more text after the arguments; the script run
        # with nothing after its arguments needs a rule of its own.
        command = f"*{item['script']} {_words(item['args'])}"
        return [f"Bash({command})", f"Bash({command} *)"]
    if kind == "script_options":
        return [f"Bash({_option_glob(item)})"]
    if kind == "home_files":
        return [f"Edit({_home_text(home)}/{item})"]
    if kind == "home_folders":
        return [f"Edit({_home_text(home)}/{item}/**)"]
    if kind in {"project_files", "file_names"}:
        return [f"Edit(**/{item})"]
    if kind in {"project_folders", "folder_names"}:
        return [f"Edit(**/{item}/**)"]
    if kind == "private_folders":
        folder = _absolute_folder(item, home)
        return [f"Read({folder}/**)", f"Edit({folder}/**)"]
    return []


def _codewhale(kind: str, item: Any, home: Path) -> list[Any]:
    if kind == "commands":
        return [{"tool": "exec_shell", "command": _words(item)}]
    if kind == "scripts":
        return [
            {"tool": "exec_shell", "command": f"{relative} {_words(item['args'])}"}
            for relative in item.get("relative_paths", [])
        ]
    if kind == "home_files":
        path = f"{_home_text(home)}/{item}"
        return [{"tool": tool, "path": path} for tool in ("write_file", "edit_file")]
    if kind in {"project_files", "file_names"}:
        return [{"tool": tool, "path": item} for tool in ("write_file", "edit_file")]
    return []


def _opencode_v2(kind: str, item: Any, _home: Path) -> list[Any]:
    def edit(resource: str) -> dict[str, str]:
        return {"action": "edit", "resource": resource, "effect": "ask"}

    if kind == "commands":
        return [{"action": "shell", "resource": f"{_words(item)} *", "effect": "ask"}]
    if kind == "scripts":
        return [{"action": "shell", "resource": f"*{item['script']} {_words(item['args'])} *", "effect": "ask"}]
    if kind == "script_options":
        return [{"action": "shell", "resource": _option_glob(item), "effect": "ask"}]
    if kind == "home_files":
        return [edit(f"~/{item}")]
    if kind == "home_folders":
        return [edit(f"~/{item}/*")]
    if kind in {"project_files", "file_names"}:
        return [edit(item), edit(f"*/{item}")]
    if kind in {"project_folders", "folder_names"}:
        return [edit(f"{item}/*"), edit(f"*/{item}/*")]
    if kind == "private_folders":
        return [{"action": "read", "resource": f"{item}/*", "effect": "ask"}, edit(f"{item}/*")]
    return []


def _opencode_v1(kind: str, item: Any, _home: Path) -> list[Any]:
    if kind == "commands":
        return [("bash", _words(item)), ("bash", f"{_words(item)} *")]
    if kind == "scripts":
        command = f"*{item['script']} {_words(item['args'])}"
        return [("bash", command), ("bash", f"{command} *")]
    if kind == "script_options":
        return [("bash", _option_glob(item))]
    if kind == "home_files":
        return [("edit", f"~/{item}")]
    if kind == "home_folders":
        return [("edit", f"~/{item}/*")]
    if kind in {"project_files", "file_names"}:
        return [("edit", item), ("edit", f"*/{item}")]
    if kind in {"project_folders", "folder_names"}:
        return [("edit", f"{item}/*"), ("edit", f"*/{item}/*")]
    if kind == "private_folders":
        return [("read", f"{item}/*"), ("edit", f"{item}/*")]
    return []


def _kimi(kind: str, item: Any, _home: Path) -> list[Any]:
    # Kimi matches Bash(...) as one picomatch glob over the whole command, where
    # "*" does not cross "/"; the braces match the bare command, its arguments,
    # and arguments that hold "/".
    tail = "{, *{,/**}}"
    if kind == "commands":
        return [f"Bash({_words(item)}{tail})"]
    if kind == "scripts":
        return [f"Bash({{,**/}}*{item['script']} {_words(item['args'])}{tail})"]
    if kind == "script_options":
        return [f"Bash({{,**/}}*{item['script']} *{{,/**}} {item['option']}*{{,/**}})"]
    if kind == "home_files":
        return [f"Edit(~/{item})", f"Write(~/{item})"]
    if kind == "home_folders":
        return [f"Edit(~/{item}/**)", f"Write(~/{item}/**)"]
    if kind in {"project_files", "file_names"}:
        return [f"Edit(**/{item})", f"Write(**/{item})"]
    if kind in {"project_folders", "folder_names"}:
        return [f"Edit(**/{item}/**)", f"Write(**/{item}/**)"]
    if kind == "private_folders":
        return [f"Read({item}/**)", f"Write({item}/**)", f"Edit({item}/**)"]
    return []


_RENDERERS: dict[str, Callable[[str, Any, Path], list[Any]]] = {
    "claude": _claude,
    "antigravity": _antigravity,
    "codex": _codex,
    "grok": _grok,
    "codewhale": _codewhale,
    "opencode-v2": _opencode_v2,
    "opencode-v1": _opencode_v1,
    "kimi": _kimi,
}


def _entry_key(entry: Any) -> Any:
    if isinstance(entry, dict):
        return tuple(sorted(entry.items()))
    if isinstance(entry, list):
        return tuple(entry)
    return entry


def _collect(
    renderer: str,
    home: Path,
    local_config: Mapping[str, Any] | None,
    groups: list[dict[str, Any]] | None,
    platform: str | None = None,
) -> tuple[list[tuple[dict[str, Any], Any]], list[dict[str, Any]]]:
    """Render every enabled group item for one host.

    Returns the rendered entries, each with its group, in group order without
    duplicates, and the items the host cannot express.  For a Windows target
    (``platform`` "windows", or None on native Windows) the items whose rule
    would hold an absolute home path are not rendered for the hosts in
    ``ABSOLUTE_PATH_KINDS``; their not-covered entry carries the reason.
    """

    group_list = _group_list(groups)
    config = _config(local_config, group_list)
    render = _RENDERERS[renderer]
    disabled = set(config["disabled_groups"])
    windows_skips = ABSOLUTE_PATH_KINDS.get(renderer, frozenset()) if _is_windows(platform) else frozenset()
    entries: list[tuple[dict[str, Any], Any]] = []
    seen: set[Any] = set()
    not_covered: list[dict[str, Any]] = []
    for group in group_list:
        if group["id"] in disabled:
            continue
        items = [(kind, item) for kind in ITEM_KINDS for item in group.get(kind, [])]
        if group["id"] == PRIVATE_GROUP_ID:
            items.extend(("private_folders", folder) for folder in config["private_folders"])
        for kind, item in items:
            if kind in windows_skips:
                not_covered.append({"group": group["number"], "kind": kind, "item": item, "reason": WINDOWS_PATH_REASON})
                continue
            produced = render(kind, item, Path(home))
            if not produced:
                not_covered.append({"group": group["number"], "kind": kind, "item": item})
            for entry in produced:
                key = _entry_key(entry)
                if key not in seen:
                    seen.add(key)
                    entries.append((group, entry))
    return entries, not_covered


def _reason(group: Mapping[str, Any]) -> str:
    return f"{SKILL} group {group['number']}: {group['title']}"


def _toml_string(value: str) -> str:
    # A JSON string without ASCII escaping is a valid TOML basic string.
    return json.dumps(value, ensure_ascii=False)


_CODEX_HEADER = (
    "# ai-agents-skills scope-consent rules: Codex asks before each matching command.",
    "# The rules are chosen by ai-agents-skills within the seven scope-consent groups.",
    "# The installer owns this file and removes it on uninstall; restart Codex after a change.",
)
_GROK_HEADER = (
    "# ai-agents-skills scope-consent rules: Grok asks before these actions.",
    "# The installer owns this block and removes it on uninstall.",
)
_CODEWHALE_HEADER = (
    "# ai-agents-skills scope-consent rules: CodeWhale asks before these actions.",
    "# The installer owns this block and removes it on uninstall.",
)


def _codex_text(entries: list[tuple[dict[str, Any], Any]]) -> tuple[list[str], str]:
    lines = []
    for group, tokens in entries:
        pattern = "[" + ", ".join(json.dumps(token) for token in tokens) + "]"
        lines.append(
            f'prefix_rule(pattern = {pattern}, decision = "prompt", justification = {json.dumps(_reason(group))})'
        )
    return lines, "\n".join([*_CODEX_HEADER, *lines]) + "\n"


def _grok_text(entries: list[tuple[dict[str, Any], Any]]) -> tuple[list[str], str]:
    rules = [entry for _group, entry in entries]
    body = [*_GROK_HEADER, "[permission]", "ask = ["]
    body.extend(f"  {_toml_string(rule)}," for rule in rules)
    body.append("]")
    return rules, "\n".join(body) + "\n"


def _codewhale_text(entries: list[tuple[dict[str, Any], Any]]) -> tuple[list[dict[str, str]], str]:
    rules: list[dict[str, str]] = []
    body = list(_CODEWHALE_HEADER)
    current = None
    for group, entry in entries:
        if group["number"] != current:
            current = group["number"]
            body.extend(["", f"# {_reason(group)}"])
        else:
            body.append("")
        rule = {**entry, "action": "ask"}
        rules.append(rule)
        body.append("[[rules]]")
        body.extend(f"{key} = {_toml_string(value)}" for key, value in rule.items())
    return rules, "\n".join(body) + "\n"


def rule_target(agent: str, home: Path) -> dict[str, Any]:
    """Where and how the installer writes ``agent``'s rules under ``home``.

    Returns ``{"agent", "kind", "path"}`` plus ``json_path`` for the JSON
    settings hosts (kind ``json-ask``) or ``managed_id`` for the TOML block
    hosts (kind ``toml-block``); Codex has kind ``rules-file``, a file the
    installer owns whole.  Raises ScopeConsentError for any other agent.
    """

    home = Path(home)
    if agent == "claude":
        return {"agent": agent, "kind": "json-ask", "path": home / ".claude" / "settings.json",
                "json_path": list(ASK_JSON_PATH)}
    if agent == "antigravity":
        return {"agent": agent, "kind": "json-ask",
                "path": home / ".gemini" / "antigravity-cli" / "settings.json", "json_path": list(ASK_JSON_PATH)}
    if agent == "codex":
        return {"agent": agent, "kind": "rules-file", "path": home / ".codex" / "rules" / CODEX_RULES_FILE_NAME}
    if agent == "grok":
        return {"agent": agent, "kind": "toml-block", "path": home / ".grok" / "config.toml", "managed_id": MANAGED_ID}
    if agent == "codewhale":
        return {"agent": agent, "kind": "toml-block", "path": home / ".codewhale" / "permissions.toml",
                "managed_id": MANAGED_ID}
    raise ScopeConsentError(_no_rules_message(agent))


def _no_rules_message(agent: str) -> str:
    if agent in SNIPPET_AGENTS:
        return f"the installer writes no rules for {agent}; run 'snippet {agent}' for a block to paste"
    return f"the installer writes no rules for {agent!r} in this version; rules go to {', '.join(RULE_AGENTS)}"


def _no_snippet_message(agent: str) -> str:
    if agent in RULE_AGENTS:
        return f"the installer writes {agent}'s rules itself; run 'rules {agent}' to see them"
    return f"no snippet for {agent!r}; snippets exist for {', '.join(SNIPPET_AGENTS)}"


def render_host_rules(
    agent: str,
    home: Path,
    local_config: Mapping[str, Any] | None = None,
    groups: list[dict[str, Any]] | None = None,
    platform: str | None = None,
) -> dict[str, Any]:
    """Everything the installer writes for ``agent``: the target and its content.

    Returns ``rule_target(agent, home)`` plus ``rules`` (the individual rules:
    strings for claude, antigravity and grok, ``prefix_rule(...)`` lines for
    codex, ``{"tool", "command" | "path", "action"}`` objects for codewhale),
    ``text`` (codex: the whole file; grok and codewhale: the block body that
    goes between the managed markers; absent for the JSON hosts) and
    ``not_covered`` (``{"group", "kind", "item"}`` for each group item the host
    cannot express, plus ``reason`` when the item is left out for a Windows
    target).  ``local_config`` is the result of ``load_local_config`` (None
    means no private folders and no disabled groups).  ``platform`` names the
    target platform ("linux", "macos", "wsl" or "windows"); None means the
    platform this runs on.  The function reads only the packaged group list
    when ``groups`` is None, and writes nothing.
    """

    result = rule_target(agent, home)
    entries, not_covered = _collect(agent, Path(home), local_config, groups, platform)
    if agent == "codex":
        result["rules"], result["text"] = _codex_text(entries)
    elif agent == "grok":
        result["rules"], result["text"] = _grok_text(entries)
    elif agent == "codewhale":
        result["rules"], result["text"] = _codewhale_text(entries)
    else:
        result["rules"] = [entry for _group, entry in entries]
    result["not_covered"] = not_covered
    return result


def rules_for(
    agent: str,
    home: Path,
    local_config: Mapping[str, Any] | None = None,
    groups: list[dict[str, Any]] | None = None,
    platform: str | None = None,
) -> list[str] | str:
    """The installer's content for ``agent``.

    claude and antigravity: the list of strings to own in ``permissions.ask``.
    codex: the whole text of ``~/.codex/rules/ai-agents-skills.rules``.
    grok and codewhale: the managed block body (without the marker lines).
    """

    rendered = render_host_rules(agent, home, local_config, groups, platform)
    return rendered["text"] if "text" in rendered else rendered["rules"]


_OPENCODE_HEADER = (
    "# ai-agents-skills scope-consent ask rules for OpenCode.",
    "#",
    "# The installer does not write OpenCode's config, because opencode.json may",
    "# hold keys. Paste the form that matches your OpenCode line into",
    "# ~/.config/opencode/opencode.json (or opencode.jsonc) and merge it with what",
    "# is already there. The last matching rule wins, so keep these entries after",
    "# your own rules: a later allow for the same command or path overrides them.",
)
_KIMI_HEADER = (
    "# ai-agents-skills scope-consent ask rules for Kimi Code.",
    "#",
    "# The installer does not write ~/.kimi-code/config.toml, because that file",
    "# holds secrets. Paste these tables at the end of it.",
    "# They need Kimi Code 2.6.0 or later; older versions do not apply them.",
    "# Check the file after pasting: one malformed entry makes Kimi ignore the",
    "# whole [permission] section, your own rules included.",
)


def _opencode_snippet(home: Path, local_config: Mapping[str, Any] | None, groups: list[dict[str, Any]] | None) -> str:
    v2_entries, _ = _collect("opencode-v2", home, local_config, groups)
    v1_entries, _ = _collect("opencode-v1", home, local_config, groups)
    lines = [*_OPENCODE_HEADER, "", "# ---- OpenCode V2 (2.x): top-level \"permissions\" array ----", "{", '  "permissions": [']
    rendered = [
        "    {" + ", ".join(f"{json.dumps(key)}: {json.dumps(value, ensure_ascii=False)}" for key, value in entry.items()) + "}"
        for _group, entry in v2_entries
    ]
    lines.append(",\n".join(rendered))
    lines.extend(["  ]", "}", ""])
    sections: dict[str, dict[str, str]] = {}
    for _group, (section, pattern) in v1_entries:
        sections.setdefault(section, {})[pattern] = "ask"
    lines.extend([
        "# ---- OpenCode V1 (1.x): top-level \"permission\" object ----",
        "# If your config sets \"bash\", \"edit\" or \"read\" to one string, turn it into",
        "# an object first and keep your value under \"*\".",
        json.dumps({"permission": sections}, indent=2, ensure_ascii=False),
    ])
    return "\n".join(lines) + "\n"


def _kimi_snippet(home: Path, local_config: Mapping[str, Any] | None, groups: list[dict[str, Any]] | None) -> str:
    entries, _ = _collect("kimi", home, local_config, groups)
    lines = list(_KIMI_HEADER)
    current = None
    for group, pattern in entries:
        if group["number"] != current:
            current = group["number"]
            lines.extend(["", f"# {_reason(group)}"])
        else:
            lines.append("")
        lines.extend([
            "[[permission.rules]]",
            'decision = "ask"',
            f"pattern = {_toml_string(pattern)}",
            f"reason = {_toml_string(_reason(group))}",
        ])
    return "\n".join(lines) + "\n"


def snippet_for(
    agent: str,
    home: Path,
    local_config: Mapping[str, Any] | None = None,
    groups: list[dict[str, Any]] | None = None,
) -> str:
    """The paste-in snippet for opencode (V2 and V1 forms) or kimi, as text."""

    if agent == "opencode":
        return _opencode_snippet(Path(home), local_config, groups)
    if agent == "kimi":
        return _kimi_snippet(Path(home), local_config, groups)
    raise ScopeConsentError(_no_snippet_message(agent))


# ---------------------------------------------------------------------------
# TOML helpers shared with the installer
# ---------------------------------------------------------------------------


def block_markers(managed_id: str = MANAGED_ID) -> tuple[str, str]:
    """The start and end comment lines of a managed TOML block."""

    return f"# {MANAGED_BY}:{managed_id}:start", f"# {MANAGED_BY}:{managed_id}:end"


def managed_block_body(text: str, managed_id: str = MANAGED_ID) -> tuple[str, str | None]:
    """Find a managed TOML block: ``("missing" | "malformed" | "ok", body or None)``."""

    start_marker, end_marker = block_markers(managed_id)
    starts, ends = text.count(start_marker), text.count(end_marker)
    if starts == 0 and ends == 0:
        return "missing", None
    start, end = text.find(start_marker), text.find(end_marker)
    if starts != 1 or ends != 1 or start > end:
        return "malformed", None
    return "ok", text[start + len(start_marker):end].strip("\n")


def _outside_block(text: str, managed_id: str) -> str:
    start_marker, end_marker = block_markers(managed_id)
    status, _body = managed_block_body(text, managed_id)
    if status != "ok":
        return text
    start = text.find(start_marker)
    end = text.find(end_marker) + len(end_marker)
    return text[:start] + text[end:]


def _toml_lines(text: str) -> Iterable[tuple[bool, str]]:
    """Yield ``(before_first_table, line)`` with comments and spaces removed."""

    top_level = True
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("["):
            top_level = False
        yield top_level, line


def _header_name(line: str) -> str | None:
    if not line.startswith("["):
        return None
    inner = line.strip("[]").replace(" ", "").replace('"', "").replace("'", "")
    return inner


def block_conflict_reason(agent: str, text: str, managed_id: str = MANAGED_ID) -> str | None:
    """Why the installer must not add its block to this TOML text, or None.

    Grok: the user already has a ``permission`` table (``[permission]``,
    ``[[permission.rules]]`` or ``permission.*`` keys).  A second table header is
    a TOML error, and Grok ignores ``[[permission.rules]]`` next to compact
    arrays.  CodeWhale: the user wrote ``rules`` as a plain table or an inline
    array, which more ``[[rules]]`` tables cannot extend.  Text inside the
    installer's own block is ignored.
    """

    region = _outside_block(text, managed_id)
    for top_level, line in _toml_lines(region):
        name = _header_name(line)
        key = line.split("=", 1)[0].strip().replace(" ", "").replace('"', "") if "=" in line else None
        if agent == "grok":
            if name is not None and (name == "permission" or name.startswith("permission.")):
                return GROK_PERMISSION_TABLE_REASON
            if top_level and key is not None and (key == "permission" or key.startswith("permission.")):
                return GROK_PERMISSION_KEYS_REASON
        elif agent == "codewhale":
            if name == "rules" and not line.startswith("[["):
                return CODEWHALE_RULES_TABLE_REASON
            if top_level and key == "rules":
                return CODEWHALE_RULES_ARRAY_REASON
    return None


# ---------------------------------------------------------------------------
# Doctor (read-only)
# ---------------------------------------------------------------------------


def _read_regular(path: Path) -> tuple[str, str | None]:
    if path.is_symlink():
        return "symlink", None
    if not path.exists():
        return "no-file", None
    if not path.is_file():
        return "not-a-file", None
    try:
        return "ok", path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return "unreadable", None


def _within(path: Path, home: Path) -> bool:
    candidate = os.path.normcase(os.path.normpath(os.path.abspath(path)))
    base = os.path.normcase(os.path.normpath(os.path.abspath(home)))
    try:
        return os.path.commonpath([candidate, base]) == base
    except ValueError:
        return False


def _contained(home: Path, environ: Mapping[str, str], name: str, default: Path) -> Path:
    # Same rule as the installer: a relocated home counts only inside the root.
    value = environ.get(name)
    if value:
        candidate = Path(value)
        if not candidate.is_absolute():
            candidate = home / candidate
        if _within(candidate, home):
            return candidate
    return default


def target_paths(home: Path, environ: Mapping[str, str] | None = None) -> dict[str, dict[str, Path]]:
    """Agent home and always-loaded instruction file per doctor target."""

    home = Path(home)
    env: Mapping[str, str] = {} if environ is None else environ
    opencode = _contained(home, env, "XDG_CONFIG_HOME", home / ".config") / "opencode"
    kimi = _contained(home, env, "KIMI_CODE_HOME", home / ".kimi-code")
    simple = {
        "claude": (".claude", "CLAUDE.md"),
        "codex": (".codex", "AGENTS.md"),
        "deepseek": (".deepseek", "AGENTS.md"),
        "codewhale": (".codewhale", "AGENTS.md"),
        "copilot": (".copilot", "copilot-instructions.md"),
        "grok": (".grok", "AGENTS.md"),
        "chatgpt-local-coder": (".chatgpt-local-coder", "AGENTS.md"),
    }
    paths = {agent: {"home": home / folder, "instructions": home / folder / name} for agent, (folder, name) in simple.items()}
    paths["opencode"] = {"home": opencode, "instructions": opencode / "AGENTS.md"}
    paths["antigravity"] = {"home": home / ".gemini" / "antigravity-cli", "instructions": home / ".gemini" / "GEMINI.md"}
    paths["kimi"] = {"home": kimi, "instructions": kimi / "AGENTS.md"}
    return {agent: paths[agent] for agent in DOCTOR_AGENTS}


def instruction_block_status(text: str) -> str:
    """``first``, ``not-first``, ``missing`` or ``malformed`` for the scope-consent block."""

    starts, ends = text.count(_INSTRUCTION_START), text.count(_INSTRUCTION_END)
    if starts == 0 and ends == 0:
        return "missing"
    if starts != 1 or ends != 1 or text.find(_INSTRUCTION_START) > text.find(_INSTRUCTION_END):
        return "malformed"
    first = _MANAGED_START_RE.search(text)
    return "first" if first is not None and first.group(0) == _INSTRUCTION_START else "not-first"


def owned_ask_strings(artifacts: Iterable[Any], path: Path) -> list[dict[str, Any]] | None:
    """Per-string ownership entries the installer state keeps for one settings file.

    Reads state artifacts whose ``artifact`` names ``path`` and that carry
    ``owned_strings``: a list of ``{"value": <exact string>, "existed_before":
    <bool>, "user_removed": <bool>, ...}``.  Returns None when the state holds
    no such record.
    """

    target = os.path.normcase(os.path.abspath(path))
    found: list[dict[str, Any]] | None = None
    for artifact in artifacts:
        if not isinstance(artifact, Mapping) or not isinstance(artifact.get("artifact"), str):
            continue
        if os.path.normcase(os.path.abspath(artifact["artifact"])) != target:
            continue
        records = artifact.get("owned_strings")
        if not isinstance(records, list):
            continue
        found = found or []
        for record in records:
            if isinstance(record, Mapping) and isinstance(record.get("value"), str):
                found.append({
                    "value": record["value"],
                    "existed_before": record.get("existed_before") is True,
                    "user_removed": record.get("user_removed") is True,
                })
    return found


def _ask_report(target: dict[str, Any], expected: list[str], artifacts: list[Any]) -> dict[str, Any]:
    path = target["path"]
    report: dict[str, Any] = {"kind": target["kind"], "file": str(path), "expected": len(expected)}
    status, text = _read_regular(path)
    if status != "ok" or text is None:
        report["status"] = status
        return report
    try:
        data = json.loads(text)
    except ValueError:
        report["status"] = "invalid-json"
        return report
    permissions = data.get("permissions", {}) if isinstance(data, dict) else None
    ask = permissions.get("ask", []) if isinstance(permissions, dict) else None
    if not isinstance(ask, list):
        report["status"] = "invalid-ask-list"
        return report
    present = set(item for item in ask if isinstance(item, str))
    found = [rule for rule in expected if rule in present]
    missing = [rule for rule in expected if rule not in present]
    report["present"] = len(found)
    report["missing"] = missing
    report["status"] = "complete" if not missing else ("none" if not found else "partial")
    records = owned_ask_strings(artifacts, path)
    if records is None:
        report["owned_removed"] = None
        report["ownership_record"] = "absent"
    else:
        # Owned means the installer added the string.  One the user removed and
        # then wrote back is in the file again, so it is not listed.
        report["owned_removed"] = [
            record["value"] for record in records if not record["existed_before"] and record["value"] not in present
        ]
        report["ownership_record"] = "present"
    return report


def _file_report(target: dict[str, Any], expected_text: str, rules: list[str]) -> dict[str, Any]:
    path = target["path"]
    report: dict[str, Any] = {"kind": target["kind"], "file": str(path), "expected": len(rules)}
    status, text = _read_regular(path)
    if status != "ok" or text is None:
        report["status"] = "missing" if status == "no-file" else status
        return report
    report["status"] = "current" if text == expected_text else "differs"
    report["present"] = sum(1 for line in text.splitlines() if line.startswith("prefix_rule("))
    return report


def _block_report(agent: str, target: dict[str, Any], expected_body: str, count: int) -> dict[str, Any]:
    path = target["path"]
    report: dict[str, Any] = {"kind": target["kind"], "file": str(path), "managed_id": MANAGED_ID, "expected": count}
    status, text = _read_regular(path)
    if status != "ok" or text is None:
        report["status"] = status
        return report
    block_status, body = managed_block_body(text)
    if block_status != "ok" or body is None:
        report["status"] = block_status
    else:
        report["status"] = "current" if body == expected_body.strip("\n") else "differs"
    conflict = block_conflict_reason(agent, text)
    report["user_table_conflict"] = conflict
    return report


def _read_state(home: Path) -> tuple[dict[str, Any], list[Any]]:
    path = home.joinpath(*INSTALLER_STATE)
    status, text = _read_regular(path)
    if status != "ok" or text is None:
        return {"path": str(path), "status": "absent" if status == "no-file" else status}, []
    try:
        data = json.loads(text)
    except ValueError:
        return {"path": str(path), "status": "invalid-json"}, []
    artifacts = data.get("artifacts") if isinstance(data, dict) else None
    if not isinstance(artifacts, list):
        return {"path": str(path), "status": "invalid"}, []
    return {"path": str(path), "status": "present"}, artifacts


def doctor(
    home: Path,
    environ: Mapping[str, str] | None = None,
    *,
    platform: str | None = None,
    groups: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Report, without writing anything, what each target has configured.

    Per target: whether its home exists, whether the installer state lists an
    install for it, the scope-consent instruction block (present and first),
    and its ask rules: the JSON ``permissions.ask`` strings (count present,
    expected strings missing, owned strings the user removed), the Codex rules
    file, or the Grok and CodeWhale managed blocks.  Kimi's config.toml and
    OpenCode's opencode.json are never opened: they can hold secrets, so their
    rules are reported as not checked.  ``environ`` defaults to no variables.
    """

    home = Path(home)
    env: Mapping[str, str] = {} if environ is None else environ
    group_list = _group_list(groups)
    warnings: list[str] = []

    config_path = local_config_path(home, env, platform)
    config_report: dict[str, Any] = {"path": str(config_path), "present": config_path.exists()}
    try:
        config = load_local_config(config_path, group_list)
        config_report["status"] = "valid" if config_report["present"] else "absent"
    except ScopeConsentError as exc:
        config = empty_local_config()
        config_report["status"] = "invalid"
        config_report["error"] = str(exc)
        warnings.append(f"local list: {exc}; rules were compared without it")
    config_report["private_folders"] = len(config["private_folders"])
    config_report["disabled_groups"] = list(config["disabled_groups"])

    state_report, artifacts = _read_state(home)
    targets: dict[str, Any] = {}
    for agent, paths in target_paths(home, env).items():
        installed = any(isinstance(item, Mapping) and item.get("agent") == agent for item in artifacts)
        report: dict[str, Any] = {"home": str(paths["home"]), "home_present": paths["home"].is_dir(), "installed": installed}
        if not report["home_present"] and not installed:
            targets[agent] = report
            continue
        report["scope_consent_skill"] = (
            any(isinstance(item, Mapping) and item.get("agent") == agent and item.get("skill") == SKILL for item in artifacts)
            if state_report["status"] == "present" else None
        )
        instructions = paths["instructions"]
        read_status, text = _read_regular(instructions)
        if agent == "codewhale" and (read_status in {"no-file", "symlink"} or (text is not None and not text.strip())):
            # CodeWhale skips such a file, so the installer writes no block into it.
            block = "not-loaded"
        elif read_status != "ok" or text is None:
            block = read_status
        else:
            block = instruction_block_status(text)
        report["scope_consent_block"] = {"file": str(instructions), "status": block}
        if installed and block in {"missing", "no-file"}:
            warnings.append(
                f"{agent}: installed without the scope-consent block (for example an install by --skills "
                "without a profile); install the scope-consent skill for this target"
            )
        elif block == "not-first":
            warnings.append(f"{agent}: the scope-consent block is not the first managed block in {instructions}")
        elif block == "malformed":
            warnings.append(f"{agent}: the scope-consent block markers in {instructions} are duplicated or out of order")
        report["rules"] = _rules_report(agent, home, config, group_list, artifacts, platform)
        removed = report["rules"].get("owned_removed")
        if removed:
            warnings.append(f"{agent}: {len(removed)} owned rule(s) were removed by hand; the installer will not add them back")
        conflict = report["rules"].get("user_table_conflict")
        if conflict:
            warnings.append(f"{agent}: {conflict}")
        targets[agent] = report
    return {
        "command": "doctor",
        "status": "ok",
        "read_only": True,
        "home": str(home),
        "local_config": config_report,
        "installer_state": state_report,
        "targets": targets,
        "warnings": warnings,
    }


def _rules_report(
    agent: str,
    home: Path,
    config: Mapping[str, Any],
    groups: list[dict[str, Any]],
    artifacts: list[Any],
    platform: str | None = None,
) -> dict[str, Any]:
    if agent == "kimi":
        return {"status": "not checked",
                "reason": "Kimi's config.toml holds secrets, so doctor never opens it; compare it with 'snippet kimi' by hand"}
    if agent == "opencode":
        return {"status": "not checked",
                "reason": "opencode.json may hold keys, so doctor never opens it; compare it with 'snippet opencode' by hand"}
    if agent not in RULE_AGENTS:
        return {"status": "none in this version"}
    rendered = render_host_rules(agent, home, config, groups, platform)
    if rendered["kind"] == "json-ask":
        return _ask_report(rendered, rendered["rules"], artifacts)
    if rendered["kind"] == "rules-file":
        return _file_report(rendered, rendered["text"], rendered["rules"])
    return _block_report(agent, rendered, rendered["text"], len(rendered["rules"]))


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def _jsonable(value: Any) -> Any:
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def _emit(payload: Mapping[str, Any]) -> None:
    print(json.dumps(_jsonable(dict(payload)), indent=2, sort_keys=True))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scope-consent",
        description="Ask rules for the seven scope-consent action groups.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    rules = sub.add_parser("rules", help="print the exact rules the installer writes for an agent")
    rules.add_argument("agent", help=f"one of: {', '.join(RULE_AGENTS)}")
    snippet = sub.add_parser("snippet", help="print the paste-in snippet for opencode or kimi")
    snippet.add_argument("agent", help=f"one of: {', '.join(SNIPPET_AGENTS)}")
    doctor_parser = sub.add_parser("doctor", help="report, read-only, what each target has configured")
    doctor_parser.add_argument(
        "--root",
        help="check this folder as the home folder; XDG and app-data variables are then ignored",
    )
    return parser


def _usage_error(message: str) -> int:
    print(f"scope-consent: {message}", file=sys.stderr)
    return 2


def _command_rules(agent: str) -> int:
    if agent not in RULE_AGENTS:
        return _usage_error(_no_rules_message(agent))
    home = Path.home()
    config_path = local_config_path(home, os.environ)
    config = load_local_config(config_path)
    payload = render_host_rules(agent, home, config)
    payload["command"] = "rules"
    payload["count"] = len(payload["rules"])
    payload["local_config"] = {"path": str(config_path), "present": config_path.exists()}
    _emit(payload)
    return 0


def _command_snippet(agent: str) -> int:
    if agent not in SNIPPET_AGENTS:
        return _usage_error(_no_snippet_message(agent))
    home = Path.home()
    config = load_local_config(local_config_path(home, os.environ))
    sys.stdout.write(snippet_for(agent, home, config))
    return 0


def _command_doctor(root: str | None) -> int:
    if root is None:
        _emit(doctor(Path.home(), os.environ))
        return 0
    home = Path(root)
    if not home.is_dir():
        return _usage_error(f"--root {root} is not a folder")
    _emit(doctor(home))
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError, OSError):
            pass
    args = build_parser().parse_args(argv)
    try:
        if args.command == "rules":
            return _command_rules(args.agent)
        if args.command == "snippet":
            return _command_snippet(args.agent)
        return _command_doctor(args.root)
    except ScopeConsentError as exc:
        # Reached only for an unreadable group list or local list.
        print(f"scope-consent: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
