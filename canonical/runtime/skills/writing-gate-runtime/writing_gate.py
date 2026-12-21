#!/usr/bin/env python3
"""Writing gate for agent hooks.

Before an agent writes a scientific text file, the agent must have read the
writing policy in full in the same session. The host calls ``hook claude`` for
these Claude Code events:

- PostToolUse on Read records which policy documents this agent read in full;
- PreToolUse on Write, Edit and MultiEdit denies a write to a file in scope
  until the required documents were read, and names them;
- PostToolUse on Write, Edit and MultiEdit runs mechanical checks on the text
  just written and returns the findings to the agent as feedback;
- SessionStart with source ``compact`` forgets what the session had read,
  because the compacted context may no longer hold it.

A main agent and each subagent are tracked separately. Errors never block a
write: the gate is a barrier against forgetting the rules, not a lock. Set
``AAS_WRITING_GATE=off`` in the environment that starts the agent to disable it.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

SCHEMA = "writing-gate.v1"
GATE_ENV = "AAS_WRITING_GATE"
OFF_VALUES = frozenset({"off", "0", "false", "no"})
POLICY_DOCS: dict[str, str] = {
    "writing-style-settings": "writing-style-settings.md",
    "math-manuscript-style": "math-manuscript-style.md",
}
WRITE_TOOLS = frozenset({"Write", "Edit", "MultiEdit"})
DEFAULT_CONFIG: dict[str, list[str]] = {
    "always_extensions": [".tex"],
    "dir_extensions": [".md", ".txt"],
    "dir_words": [
        "paper",
        "papers",
        "manuscript",
        "manuscripts",
        "draft",
        "drafts",
        "report",
        "reports",
        "research_notes",
        "thesis",
    ],
}
MAX_FINDINGS = 15
SAFE_ID = re.compile(r"[^A-Za-z0-9_-]")


def normalize_folder_name(name: str) -> str:
    """Lower-case a folder name and spell its separators as underscores."""
    return re.sub(r"[-. ]+", "_", name.lower())


@dataclass(frozen=True)
class Scope:
    """Which files the gate covers, from the optional local configuration."""

    always_extensions: frozenset[str]
    dir_extensions: frozenset[str]
    dir_words: frozenset[str]

    def required_docs(self, path: Path) -> tuple[str, ...]:
        """Policy documents an agent must read before writing ``path``; empty when out of scope."""
        suffix = path.suffix.lower()
        if suffix not in self.always_extensions and not (
            suffix in self.dir_extensions and self._in_writing_dir(path)
        ):
            return ()
        if suffix == ".tex":
            return ("writing-style-settings", "math-manuscript-style")
        return ("writing-style-settings",)

    def _in_writing_dir(self, path: Path) -> bool:
        return any(normalize_folder_name(part) in self.dir_words for part in path.parent.parts)


@dataclass
class Finding:
    """One mechanical finding in a written text."""

    line: int
    rule: str
    excerpt: str


@dataclass
class Rule:
    """One mechanical check: a pattern and the file types it applies to."""

    name: str
    message: str
    pattern: re.Pattern[str]
    applies: Callable[[str], bool] = field(default=lambda suffix: True)


def tex_only(suffix: str) -> bool:
    return suffix == ".tex"


CONNECTIVES = (
    "Therefore|However|Thus|Hence|Moreover|Nevertheless|Consequently|Furthermore|Finally"
    "|In particular|For example|On the other hand|In addition|As a result"
)
RULES: tuple[Rule, ...] = (
    Rule(
        "chat-formatting",
        "chat formatting in a .tex source",
        re.compile(r"\*\*[^*\n${}]+\*\*|^\s{0,3}#{1,6}\s"),
        tex_only,
    ),
    Rule(
        "empty-opener",
        "an opener that only announces importance",
        re.compile(r"\b(?:it is (?:important|worth) (?:to note|noting) that|it should be noted that)\b", re.IGNORECASE),
    ),
    Rule(
        "trailing-comment",
        "a trailing participial comment",
        re.compile(r",\s+(?:highlighting|underscoring|showcasing|emphasi[sz]ing)\b", re.IGNORECASE),
    ),
    Rule(
        "chat-leftover",
        "leftover chat text",
        re.compile(
            r"\b(?:here is the revised|here's the revised|as an ai (?:language )?model|i hope this helps"
            r"|let me know if you)",
            re.IGNORECASE,
        ),
    ),
    Rule(
        "bare-ref",
        "a bare \\ref; refer with \\cref",
        re.compile(r"(?<![A-Za-z@])\\ref\{(?!#)"),
        tex_only,
    ),
    Rule(
        "connective-comma",
        "no comma after an introductory connective",
        re.compile(
            rf"(?:^\s*(?:\\item(?:\[[^\]]*\])?\s+)?|[.!?]\s+)(?:{CONNECTIVES})"
            r"(?=\s+(?!(?:to|of|far)\b)[A-Za-z$\\(])"
        ),
        tex_only,
    ),
    Rule(
        "stacked-hedge",
        "stacked hedges",
        re.compile(r"\b(?:may|might|could) (?:possibly|potentially|perhaps)\b", re.IGNORECASE),
    ),
)
VERBATIM_NAMES = r"(?:verbatim|Verbatim|BVerbatim|LVerbatim|lstlisting|minted|comment)\*?"
VERBATIM_BEGIN = re.compile(rf"\\begin\{{{VERBATIM_NAMES}\}}")
VERBATIM_END = re.compile(rf"\\end\{{{VERBATIM_NAMES}\}}")
TEX_COMMENT = re.compile(r"(?<!\\)%.*$")


def data_root() -> Path:
    """Folder for the gate's configuration and per-session records."""
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "ai-agents-skills" / "writing-gate"


def load_scope(root: Path) -> Scope:
    """Read the optional local configuration; fall back to the defaults on any problem."""
    config = dict(DEFAULT_CONFIG)
    try:
        raw = json.loads((root / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    if isinstance(raw, dict):
        for key in DEFAULT_CONFIG:
            value = raw.get(key)
            if isinstance(value, list) and all(isinstance(item, str) for item in value):
                config[key] = value
    return Scope(
        always_extensions=frozenset(item.lower() for item in config["always_extensions"]),
        dir_extensions=frozenset(item.lower() for item in config["dir_extensions"]),
        dir_words=frozenset(normalize_folder_name(item) for item in config["dir_words"]),
    )


def safe_id(value: Any, fallback: str) -> str:
    text = SAFE_ID.sub("", str(value or ""))[:128]
    return text or fallback


class ReadStore:
    """Per-session, per-agent record of the policy documents read in full.

    Each document has its own record file, so hooks that record two reads at
    the same time never overwrite each other.
    """

    def __init__(self, root: Path, host: str) -> None:
        self.base = root
        self.root = root / host

    def _agent_dir(self, session: str, agent: str) -> Path:
        return self.root / session / agent

    def _ensure(self, folder: Path) -> None:
        for level in (self.base, self.root):
            level.mkdir(mode=0o700, parents=True, exist_ok=True)
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)

    def read_docs(self, session: str, agent: str) -> set[str]:
        folder = self._agent_dir(session, agent)
        return {name for name in POLICY_DOCS if (folder / f"{name}.json").is_file()}

    def can_record(self, session: str, agent: str) -> bool:
        """Whether a read could be recorded now; the gate denies a write only if so."""
        folder = self._agent_dir(session, agent)
        try:
            self._ensure(folder)
            fd, probe = tempfile.mkstemp(dir=folder, prefix=".probe-")
            os.close(fd)
            Path(probe).unlink()
        except OSError:
            return False
        return True

    def record(self, session: str, agent: str, doc: str) -> None:
        folder = self._agent_dir(session, agent)
        self._ensure(folder)
        payload = {"schema": SCHEMA, "doc": doc, "read_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        fd, tmp = tempfile.mkstemp(dir=folder, prefix=".tmp-", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, sort_keys=True)
            os.chmod(tmp, 0o600)
            os.replace(tmp, folder / f"{doc}.json")
        finally:
            Path(tmp).unlink(missing_ok=True)

    def forget_session(self, session: str) -> None:
        shutil.rmtree(self.root / session, ignore_errors=True)


class MemoryStore(ReadStore):
    """In-memory store for the self-test."""

    def __init__(self) -> None:
        self.data: dict[tuple[str, str], set[str]] = {}

    def read_docs(self, session: str, agent: str) -> set[str]:
        return set(self.data.get((session, agent), set()))

    def can_record(self, session: str, agent: str) -> bool:
        return bool(session and agent)

    def record(self, session: str, agent: str, doc: str) -> None:
        self.data.setdefault((session, agent), set()).add(doc)

    def forget_session(self, session: str) -> None:
        for key in [key for key in self.data if key[0] == session]:
            del self.data[key]


def same_folder(left: Path, right: Path) -> bool:
    return os.path.normcase(os.path.realpath(left)) == os.path.normcase(os.path.realpath(right))


def policy_doc_for(path: Path, instructions_dir: Path) -> str | None:
    """The policy document ``path`` is, when it is one of the installed rule files."""
    for name, filename in POLICY_DOCS.items():
        if path.name == filename and same_folder(path.parent, instructions_dir):
            return name
    return None


def read_was_whole(tool_input: dict[str, Any], path: Path) -> bool:
    """Whether a Read call covered the whole file: no offset past the start, no limit short of the end."""
    offset = tool_input.get("offset")
    limit = tool_input.get("limit")
    if isinstance(offset, int) and offset > 1:
        return False
    if limit is None:
        return True
    if not isinstance(limit, int):
        return False
    try:
        lines = len(path.read_text(encoding="utf-8", errors="replace").splitlines())
    except OSError:
        return False
    return limit >= lines


def written_fragments(tool: str, tool_input: dict[str, Any]) -> list[tuple[str, str]]:
    """The (new text, replaced text) pairs of a write; the replaced text is empty for Write."""
    if tool == "Write":
        return [(str(tool_input.get("content") or ""), "")]
    if tool == "Edit":
        return [(str(tool_input.get("new_string") or ""), str(tool_input.get("old_string") or ""))]
    if tool == "MultiEdit":
        edits = tool_input.get("edits")
        if isinstance(edits, list):
            return [
                (str(edit.get("new_string") or ""), str(edit.get("old_string") or ""))
                for edit in edits
                if isinstance(edit, dict)
            ]
    return []


def verbatim_state(text: str) -> bool:
    """Whether ``text`` ends inside a verbatim-like environment."""
    inside = False
    for line in text.splitlines():
        if inside:
            if VERBATIM_END.search(line):
                inside = False
        elif VERBATIM_BEGIN.search(line):
            inside = not VERBATIM_END.search(line)
    return inside


def check_text(
    text: str,
    suffix: str,
    first_line: int = 1,
    unchanged: frozenset[str] = frozenset(),
    in_verbatim: bool = False,
) -> list[Finding]:
    """Run the mechanical rules over ``text``; line numbers start at ``first_line``.

    Lines whose stripped text is in ``unchanged`` were only carried over from the
    replaced text, so they are skipped.
    """
    findings: list[Finding] = []
    for offset, raw_line in enumerate(text.splitlines()):
        line = raw_line
        if suffix == ".tex":
            if in_verbatim:
                if VERBATIM_END.search(line):
                    in_verbatim = False
                continue
            if VERBATIM_BEGIN.search(line):
                in_verbatim = not VERBATIM_END.search(line)
                continue
            line = TEX_COMMENT.sub("", line)
        if raw_line.strip() in unchanged:
            continue
        for rule in RULES:
            if rule.applies(suffix) and rule.pattern.search(line):
                findings.append(Finding(first_line + offset, rule.message, raw_line.strip()[:80]))
    return findings


def check_written(path: Path, tool: str, tool_input: dict[str, Any]) -> list[Finding]:
    """Check only the text this tool call wrote, numbered by its position in the file."""
    suffix = path.suffix.lower()
    try:
        whole = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        whole = ""
    findings: list[Finding] = []
    for fragment, replaced in written_fragments(tool, tool_input):
        if not fragment.strip():
            continue
        index = whole.find(fragment)
        first_line = whole.count("\n", 0, index) + 1 if index >= 0 else 1
        state = verbatim_state(whole[:index]) if index > 0 and suffix == ".tex" else False
        unchanged = frozenset(line.strip() for line in replaced.splitlines() if line.strip())
        findings.extend(check_text(fragment, suffix, first_line, unchanged, state))
    return findings


def format_findings(path: Path, findings: list[Finding]) -> str:
    shown = findings[:MAX_FINDINGS]
    lines = [f"Writing-gate checks on {path}:"]
    lines.extend(f"- line {item.line}: {item.rule}: {item.excerpt}" for item in shown)
    if len(findings) > len(shown):
        lines.append(f"- and {len(findings) - len(shown)} more")
    lines.append(
        "Fix the ones in text you were asked to change; list the others for the author instead of "
        "editing them. These checks cover only the mechanical rules."
    )
    return "\n".join(lines)


def resolve_path(raw_path: str, cwd: Any) -> Path:
    path = Path(raw_path).expanduser()
    if not path.is_absolute() and isinstance(cwd, str) and cwd:
        path = Path(cwd) / path
    return path


def handle_claude(
    payload: dict[str, Any],
    store: ReadStore,
    scope: Scope,
    instructions_dir: Path,
    doc_exists: Callable[[Path], bool] = Path.is_file,
) -> dict[str, Any] | None:
    """Decide one Claude Code hook event; return the hook's JSON output, or None for no output."""
    event = payload.get("hook_event_name")
    session = safe_id(payload.get("session_id"), "")
    if not session:
        return None
    agent = safe_id(payload.get("agent_id"), "main")
    if event == "SessionStart":
        if payload.get("source") == "compact":
            store.forget_session(session)
        return None
    tool = payload.get("tool_name")
    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    raw_path = tool_input.get("file_path")
    if not isinstance(raw_path, str) or not raw_path:
        return None
    path = resolve_path(raw_path, payload.get("cwd"))
    if event == "PostToolUse" and tool == "Read":
        doc = policy_doc_for(path, instructions_dir)
        if doc and read_was_whole(tool_input, path):
            store.record(session, agent, doc)
        return None
    if tool not in WRITE_TOOLS:
        return None
    required = scope.required_docs(path)
    if not required:
        return None
    if event == "PreToolUse":
        # In dontAsk mode a Read outside the working folders may be refused
        # without asking, so the agent might never be able to meet the gate.
        if payload.get("permission_mode") == "dontAsk":
            return None
        missing = [doc for doc in required if doc not in store.read_docs(session, agent)]
        targets = [instructions_dir / POLICY_DOCS[doc] for doc in missing]
        targets = [target for target in targets if doc_exists(target)]
        if not targets or not store.can_record(session, agent):
            return None
        listing = ", ".join(str(target) for target in targets)
        reason = (
            f"Writing gate: before writing {path}, read these writing rules in full with the Read tool "
            f"(no offset or limit): {listing}. Then retry the write, and follow those rules in the text."
        )
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        }
    if event == "PostToolUse":
        findings = check_written(path, str(tool), tool_input)
        if not findings:
            return None
        return {
            "hookSpecificOutput": {
                "hookEventName": "PostToolUse",
                "additionalContext": format_findings(path, findings),
            }
        }
    return None


def gate_is_off() -> bool:
    return os.environ.get(GATE_ENV, "").strip().lower() in OFF_VALUES


def cmd_hook(args: argparse.Namespace) -> int:
    if gate_is_off():
        return 0
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        if not isinstance(payload, dict):
            return 0
        root = data_root()
        instructions_dir = Path(args.instructions_dir).expanduser()
        output = handle_claude(payload, ReadStore(root, "claude"), load_scope(root), instructions_dir)
    except Exception as exc:  # fail open: never block a write because the gate broke
        print(f"writing gate error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 0
    if output is not None:
        print(json.dumps(output))
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    path = Path(args.file)
    text = path.read_text(encoding="utf-8", errors="replace")
    findings = check_text(text, path.suffix.lower())
    report = {"schema": SCHEMA, "file": str(path), "findings": [vars(item) for item in findings]}
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    root = data_root()
    scope = load_scope(root)
    instructions_dir = Path(args.instructions_dir).expanduser()
    store_root = root / "claude"
    sessions = sorted(item.name for item in store_root.iterdir() if item.is_dir()) if store_root.is_dir() else []
    report = {
        "schema": SCHEMA,
        "gate": "off" if gate_is_off() else "on",
        "data_root": str(root),
        "config_file": str(root / "config.json"),
        "config_present": (root / "config.json").is_file(),
        "scope": {
            "always_extensions": sorted(scope.always_extensions),
            "dir_extensions": sorted(scope.dir_extensions),
            "dir_words": sorted(scope.dir_words),
        },
        "instructions_dir": str(instructions_dir),
        "policy_docs": {name: (instructions_dir / filename).is_file() for name, filename in POLICY_DOCS.items()},
        "recorded_sessions": len(sessions),
    }
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


def self_test_cases() -> Iterable[tuple[str, bool]]:
    """Exercise the decision logic in memory; no file is read or written."""
    store = MemoryStore()
    scope = load_scope(Path("/nonexistent-writing-gate-config"))
    docs = Path("/nonexistent-writing-gate-instructions")
    exists: Callable[[Path], bool] = lambda path: True
    tex = "/work/paper/main.tex"
    deny = handle_claude(
        {"hook_event_name": "PreToolUse", "session_id": "s1", "tool_name": "Write", "tool_input": {"file_path": tex, "content": "x"}},
        store, scope, docs, exists,
    )
    yield "deny-before-read", bool(deny) and deny["hookSpecificOutput"]["permissionDecision"] == "deny"
    for name in POLICY_DOCS:
        store.record("s1", "main", name)
    allow = handle_claude(
        {"hook_event_name": "PreToolUse", "session_id": "s1", "tool_name": "Write", "tool_input": {"file_path": tex, "content": "x"}},
        store, scope, docs, exists,
    )
    yield "allow-after-read", allow is None
    sub = handle_claude(
        {"hook_event_name": "PreToolUse", "session_id": "s1", "agent_id": "a1", "tool_name": "Edit", "tool_input": {"file_path": tex}},
        store, scope, docs, exists,
    )
    yield "subagent-tracked-separately", bool(sub)
    out_of_scope = handle_claude(
        {"hook_event_name": "PreToolUse", "session_id": "s2", "tool_name": "Write", "tool_input": {"file_path": "/repo/README.md"}},
        store, scope, docs, exists,
    )
    yield "code-docs-not-gated", out_of_scope is None
    handle_claude({"hook_event_name": "SessionStart", "session_id": "s1", "source": "compact"}, store, scope, docs, exists)
    again = handle_claude(
        {"hook_event_name": "PreToolUse", "session_id": "s1", "tool_name": "Write", "tool_input": {"file_path": tex}},
        store, scope, docs, exists,
    )
    yield "compact-forgets", bool(again)
    findings = check_text("**Bold** text.\nHence the claim holds, highlighting its role.\n", ".tex")
    yield "mechanical-checks", {item.rule for item in findings} >= {
        "chat formatting in a .tex source",
        "no comma after an introductory connective",
        "a trailing participial comment",
    }


def cmd_self_test(_args: argparse.Namespace) -> int:
    results = dict(self_test_cases())
    ok = all(results.values())
    print(json.dumps({"schema": SCHEMA, "status": "ok" if ok else "failed", "checks": results}, sort_keys=True))
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Writing gate for agent hooks.")
    sub = parser.add_subparsers(dest="command", required=True)
    default_dir = str(Path.home() / ".claude" / "instructions")
    hook = sub.add_parser("hook", help="handle one hook event read from stdin")
    hook.add_argument("host", choices=["claude"])
    hook.add_argument("--instructions-dir", default=default_dir)
    hook.set_defaults(func=cmd_hook)
    check = sub.add_parser("check", help="run the mechanical checks on a file")
    check.add_argument("file")
    check.set_defaults(func=cmd_check)
    doctor = sub.add_parser("doctor", help="report the gate's configuration, read-only")
    doctor.add_argument("--instructions-dir", default=default_dir)
    doctor.set_defaults(func=cmd_doctor)
    self_test = sub.add_parser("self-test", help="exercise the decision logic in memory")
    self_test.set_defaults(func=cmd_self_test)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
