"""Tests for the writing gate runtime and its Claude hook entries."""
from __future__ import annotations

import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest import mock

from installer.ai_agents_skills.agents import detect_agents, target_for
from installer.ai_agents_skills.apply import apply_plan
from installer.ai_agents_skills.discovery import current_platform
from installer.ai_agents_skills.lifecycle import (
    apply_uninstall_action,
    plan_uninstall_action,
    rollback,
    uninstall,
)
from installer.ai_agents_skills.manifest import load_manifests
from installer.ai_agents_skills.planner import WRITING_GATE_HOOKS, build_plan, writing_gate_hook_actions
from installer.ai_agents_skills.state import load_state
from installer.ai_agents_skills.verify import verify

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "canonical" / "runtime" / "skills" / "writing-gate-runtime" / "writing_gate.py"
GATE = "writing-gate-runtime"
POSIX_ONLY = unittest.skipUnless(os.name == "posix", "POSIX file modes and shells")
NATIVE_WINDOWS_MUTATION_SKIP = unittest.skipIf(
    os.name == "nt",
    "native Windows apply/uninstall/rollback are dry-run-only until handle-bound mutation lands",
)


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("writing_gate_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # dataclasses resolve string annotations through sys.modules; and no
    # bytecode may land in the canonical runtime tree.
    sys.modules[spec.name] = module
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


wg = _load()


def read_response(path: Path) -> dict[str, Any]:
    content = path.read_text(encoding="utf-8")
    count = len(content.splitlines())
    return {
        "type": "text",
        "file": {"filePath": str(path), "content": content, "startLine": 1,
                 "numLines": count, "totalLines": count},
    }


class Gate:
    """A gate over temporary folders: rule files, a data root and a store."""

    def __init__(self, tmp: Path) -> None:
        self.docs = tmp / "instructions"
        self.docs.mkdir()
        for filename in wg.POLICY_DOCS.values():
            (self.docs / filename).write_text("rule one\nrule two\nrule three\n", encoding="utf-8")
        self.data = tmp / "data"
        self.store = wg.ReadStore(self.data, "claude")
        self.scope = wg.load_scope(self.data)

    def event(self, **payload: Any) -> dict[str, Any] | None:
        payload.setdefault("session_id", "s1")
        return wg.handle_claude(payload, self.store, self.scope, self.docs)

    def write(self, path: str, tool: str = "Write", **extra: Any) -> dict[str, Any] | None:
        tool_input = {"file_path": path, "content": "x"}
        tool_input.update(extra.pop("tool_input", {}))
        return self.event(hook_event_name="PreToolUse", tool_name=tool, tool_input=tool_input, **extra)

    def read(self, filename: str, folder: Path | None = None, **extra: Any) -> None:
        tool_input = {"file_path": str((folder or self.docs) / filename)}
        tool_input.update(extra.pop("tool_input", {}))
        extra.setdefault("tool_response", read_response(Path(tool_input["file_path"])))
        self.event(hook_event_name="PostToolUse", tool_name="Read", tool_input=tool_input, **extra)


class ScopeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.scope = wg.load_scope(Path("/nonexistent-writing-gate"))

    def test_tex_needs_both_rule_files_anywhere(self) -> None:
        self.assertEqual(
            self.scope.required_docs(Path("/any/where/main.tex")),
            ("writing-style-settings", "math-manuscript-style"),
        )
        self.assertEqual(
            self.scope.required_docs(Path("/w/MAIN.TEX")),
            ("writing-style-settings", "math-manuscript-style"),
        )

    def test_markdown_is_gated_only_in_folders_with_those_names(self) -> None:
        gated = ("/w/reports/summary.md", "/w/research_notes/topic/notes.md", "/w/research-notes/a.md",
                 "/w/Research Notes/a.txt", "/w/Drafts/intro.txt")
        for path in gated:
            self.assertEqual(self.scope.required_docs(Path(path)), ("writing-style-settings",), path)
        free = ("/repo/README.md", "/repo/skills/paper-review/SKILL.md", "/w/paper-drafts/intro.txt",
                "/repo/tasks/lax-paper-workflow/PLAN.md", "/w/reports/table.csv")
        for path in free:
            self.assertEqual(self.scope.required_docs(Path(path)), (), path)

    def test_local_configuration_replaces_the_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            (data / "config.json").write_text(
                json.dumps({"always_extensions": [".tex", ".md"], "dir_words": ["my notes"]}), encoding="utf-8"
            )
            scope = wg.load_scope(data)
            self.assertEqual(scope.required_docs(Path("/repo/README.md")), ("writing-style-settings",))
            self.assertEqual(scope.required_docs(Path("/w/my-notes/a.txt")), ("writing-style-settings",))
            self.assertEqual(scope.required_docs(Path("/w/reports/a.txt")), ())

    def test_broken_configuration_falls_back_to_the_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            (data / "config.json").write_text("{not json", encoding="utf-8")
            self.assertEqual(wg.load_scope(data).required_docs(Path("/w/reports/a.md")), ("writing-style-settings",))


class HookDecisionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.gate = Gate(self.tmp)

    def tearDown(self) -> None:
        for folder in self.tmp.rglob("*"):
            if folder.is_dir():
                folder.chmod(0o700)
        self._tmp.cleanup()

    def test_tex_write_is_denied_until_both_files_were_read(self) -> None:
        denied = self.gate.write("/w/paper/main.tex")
        assert denied is not None
        output = denied["hookSpecificOutput"]
        self.assertEqual(output["hookEventName"], "PreToolUse")
        self.assertEqual(output["permissionDecision"], "deny")
        self.assertIn("writing-style-settings.md", output["permissionDecisionReason"])
        self.assertIn("math-manuscript-style.md", output["permissionDecisionReason"])
        self.gate.read("writing-style-settings.md")
        still = self.gate.write("/w/paper/main.tex")
        assert still is not None
        reason = still["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertNotIn("writing-style-settings.md", reason)
        self.assertIn("math-manuscript-style.md", reason)
        self.gate.read("math-manuscript-style.md")
        self.assertIsNone(self.gate.write("/w/paper/main.tex"))
        self.assertIsNone(self.gate.write("/w/paper/main.tex", tool="Edit"))
        self.assertIsNone(self.gate.write("/w/paper/main.tex", tool="MultiEdit"))

    def test_only_a_whole_read_of_the_installed_file_counts(self) -> None:
        self.gate.read("writing-style-settings.md", tool_input={"limit": 1})
        self.gate.read("writing-style-settings.md", tool_input={"offset": 2})
        other = self.tmp / "other"
        other.mkdir()
        (other / "writing-style-settings.md").write_text("stale copy\n", encoding="utf-8")
        self.gate.read("writing-style-settings.md", folder=other)
        self.assertIsNotNone(self.gate.write("/w/reports/r.md"))
        self.gate.read("writing-style-settings.md", tool_input={"offset": 1, "limit": 3})
        self.assertIsNone(self.gate.write("/w/reports/r.md"))

    def test_read_requires_a_complete_response_matching_the_installed_file(self) -> None:
        name = "writing-style-settings.md"
        path = self.gate.docs / name
        response = read_response(path)
        for override in (
            {"content": "rule one", "numLines": 1}, {"numLines": 1}, {"startLine": 2},
            {"totalLines": 4}, {"truncatedByTokenCap": True}, {"notText": "nul"},
            {"content": "rule one\nrule two\noutdated\n"}, {"filePath": str(self.tmp / name)},
            {"content": ""}, {"numLines": "3"},
        ):
            with self.subTest(override=override):
                self.gate.read(name, tool_response={"type": "text", "file": {**response["file"], **override}})
                self.assertIsNotNone(self.gate.write("/w/reports/r.md"))
        for bad in (None, {}, {"type": "text", "file": []}, {"type": "image", "file": response["file"]}):
            self.gate.read(name, tool_response=bad)
            self.assertIsNotNone(self.gate.write("/w/reports/r.md"))
        response["file"]["content"] = response["file"]["content"].removesuffix("\n")
        self.gate.read(name, tool_response=response)
        self.assertIsNone(self.gate.write("/w/reports/r.md"))

    def test_only_the_changed_policy_needs_a_fresh_read(self) -> None:
        for filename in wg.POLICY_DOCS.values():
            self.gate.read(filename)
        self.assertIsNone(self.gate.write("/w/paper.tex"))
        policy = self.gate.docs / "writing-style-settings.md"
        previous = read_response(policy)
        policy.write_text("rule new\nrule two\nrule three\n", encoding="utf-8")
        self.gate.read(policy.name, tool_response=previous)
        denied = self.gate.write("/w/paper.tex")["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn(policy.name, denied)
        self.assertNotIn("math-manuscript-style.md", denied)
        self.gate.read(policy.name)
        self.assertIsNone(self.gate.write("/w/paper.tex"))

    def test_legacy_and_broken_records_require_a_new_read(self) -> None:
        self.gate.read("writing-style-settings.md")
        record = self.gate.data / "claude/s1/main/writing-style-settings.json"
        for text in ('{"schema": "writing-gate.v1", "doc": "writing-style-settings"}', "[]", "{"):
            record.write_text(text, encoding="utf-8")
            self.assertIsNotNone(self.gate.write("/w/reports/r.md"))

    def test_each_subagent_reads_for_itself(self) -> None:
        self.gate.read("writing-style-settings.md")
        self.assertIsNone(self.gate.write("/w/reports/r.md"))
        self.assertIsNotNone(self.gate.write("/w/reports/r.md", agent_id="a1"))
        self.gate.read("writing-style-settings.md", agent_id="a1")
        self.assertIsNone(self.gate.write("/w/reports/r.md", agent_id="a1"))

    def test_compaction_forgets_the_session_and_other_starts_do_not(self) -> None:
        self.gate.read("writing-style-settings.md")
        self.gate.event(hook_event_name="SessionStart", source="resume")
        self.assertIsNone(self.gate.write("/w/reports/r.md"))
        self.gate.event(hook_event_name="SessionStart", source="compact")
        self.assertIsNotNone(self.gate.write("/w/reports/r.md"))

    def test_sessions_are_separate(self) -> None:
        self.gate.read("writing-style-settings.md")
        self.assertIsNotNone(self.gate.write("/w/reports/r.md", session_id="s2"))

    def test_a_relative_path_resolves_against_the_working_folder(self) -> None:
        self.assertIsNotNone(self.gate.write("notes.md", cwd="/w/drafts"))
        self.assertIsNone(self.gate.write("notes.md", cwd="/w/src"))

    def test_out_of_scope_and_unknown_payloads_pass(self) -> None:
        self.assertIsNone(self.gate.write("/repo/README.md"))
        self.assertIsNone(self.gate.write("/w/paper/main.tex", session_id=""))
        self.assertIsNone(self.gate.event(hook_event_name="PreToolUse", tool_name="Bash", tool_input={"command": "ls"}))
        self.assertIsNone(self.gate.event(hook_event_name="PreToolUse", tool_name="Write", tool_input={}))

    def test_dont_ask_mode_does_not_block(self) -> None:
        self.assertIsNone(self.gate.write("/w/paper/main.tex", permission_mode="dontAsk"))
        self.assertIsNotNone(self.gate.write("/w/paper/main.tex", permission_mode="bypassPermissions"))

    def test_missing_rule_files_do_not_block(self) -> None:
        (self.gate.docs / "math-manuscript-style.md").unlink()
        self.gate.read("writing-style-settings.md")
        self.assertIsNone(self.gate.write("/w/paper/main.tex"))
        (self.gate.docs / "writing-style-settings.md").unlink()
        self.assertIsNone(self.gate.write("/w/paper/main.tex", session_id="s2"))

    @POSIX_ONLY
    def test_a_store_that_cannot_record_does_not_block(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("root ignores folder modes")
        self.gate.data.mkdir()
        self.gate.data.chmod(0o500)
        self.assertIsNone(self.gate.write("/w/paper/main.tex"))

    def test_two_reads_recorded_together_both_count(self) -> None:
        # Each rule file has its own record, so two hooks that record at the same
        # moment cannot overwrite each other.
        for trial in range(20):
            session = f"s{trial}"
            barrier = threading.Barrier(len(wg.POLICY_DOCS))

            def record(doc: str, session: str = session, barrier: threading.Barrier = barrier) -> None:
                barrier.wait()
                self.gate.read(wg.POLICY_DOCS[doc], session_id=session)

            threads = [threading.Thread(target=record, args=(doc,)) for doc in wg.POLICY_DOCS]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(self.gate.store.read_docs(session, "main", self.gate.docs), set(wg.POLICY_DOCS), trial)
            records = {path.stem for path in (self.gate.data / "claude" / session / "main").glob("*.json")}
            self.assertEqual(records, set(wg.POLICY_DOCS), trial)

    def test_written_text_gets_mechanical_feedback(self) -> None:
        target = self.tmp / "paper" / "main.tex"
        target.parent.mkdir()
        text = "Line one.\nHence the bound holds, highlighting its role.\n"
        target.write_text(text, encoding="utf-8")
        feedback = self.gate.event(
            hook_event_name="PostToolUse", tool_name="Write", tool_input={"file_path": str(target), "content": text}
        )
        assert feedback is not None
        context = feedback["hookSpecificOutput"]["additionalContext"]
        self.assertEqual(feedback["hookSpecificOutput"]["hookEventName"], "PostToolUse")
        self.assertIn("line 2", context)
        self.assertIn("trailing participial comment", context)
        self.assertIn("introductory connective", context)
        self.assertIn("list the others for the author", context)
        clean = "The bound holds.\n"
        target.write_text(clean, encoding="utf-8")
        self.assertIsNone(
            self.gate.event(
                hook_event_name="PostToolUse", tool_name="Write", tool_input={"file_path": str(target), "content": clean}
            )
        )

    def test_an_edit_is_judged_only_on_the_lines_it_changed(self) -> None:
        target = self.tmp / "paper" / "main.tex"
        target.parent.mkdir()
        target.write_text("Thus $G$ is planar.\nThe proof is short.\n", encoding="utf-8")
        edit = {
            "file_path": str(target),
            "old_string": "Thus $G$ is planar.\nThe proof is long.",
            "new_string": "Thus $G$ is planar.\nThe proof is short.",
        }
        self.assertIsNone(self.gate.event(hook_event_name="PostToolUse", tool_name="Edit", tool_input=edit))
        multi = {"file_path": str(target), "edits": [{"old_string": "long", "new_string": "Thus $G$ is planar."}]}
        self.assertIsNotNone(self.gate.event(hook_event_name="PostToolUse", tool_name="MultiEdit", tool_input=multi))

    def test_edits_preserve_significant_spaces_and_duplicate_lines(self) -> None:
        target = self.tmp / "main.tex"
        for old, new, lines in (
            ("    ## Results", "## Results", [1]),
            ("**Bold**", "**Bold**\n**Bold**", [2]),
        ):
            target.write_text(new + "\n", encoding="utf-8")
            findings = wg.check_written(target, "Edit", {"old_string": old, "new_string": new})
            self.assertEqual([finding.line for finding in findings], lines)

    def test_hook_does_not_quote_surrounding_source_or_comments(self) -> None:
        target = self.tmp / "main.tex"
        target.write_text("**Bold** statement. % private note\n", encoding="utf-8")
        edit = {"file_path": str(target), "old_string": "regular", "new_string": "Bold"}
        result = self.gate.event(hook_event_name="PostToolUse", tool_name="Edit", tool_input=edit)
        message = result["hookSpecificOutput"]["additionalContext"]
        self.assertIn("line 1", message)
        self.assertIn("chat formatting", message)
        self.assertNotIn("private note", message)
        self.assertNotIn("statement", message)

    def test_fallback_checks_an_indentation_fragment(self) -> None:
        target = self.tmp / "main.tex"
        target.write_text("  ## Results\n", encoding="utf-8")
        edit = {"old_string": "    ", "new_string": "  "}
        self.assertEqual([f.line for f in wg.check_written(target, "Edit", edit)], [1])

    def test_original_file_with_many_repeated_lines_only_flags_changed_lines(self) -> None:
        target = self.tmp / "main.tex"
        before = "**Bold**\n" * 200
        after = "**Bold**\n" * 100 + "clean\n" + "**Bold**\n" * 99
        target.write_text(after, encoding="utf-8")
        edit = {"old_string": "**Bold**", "new_string": "clean"}
        self.assertEqual(wg.check_written(target, "Edit", edit, {"originalFile": before}), [])

    def test_edit_of_repeated_text_respects_the_actual_verbatim_context(self) -> None:
        target = self.tmp / "main.tex"
        text = "\\begin{verbatim}\n**Bold**\n\\end{verbatim}\n**Bold**\n"
        target.write_text(text, encoding="utf-8")
        edit = {"file_path": str(target), "old_string": "old", "new_string": "**Bold**"}
        findings = wg.check_written(target, "Edit", edit)
        self.assertEqual([finding.line for finding in findings], [4])
        for before, warn in ((text.replace("**Bold**", "old", 1), False),
                             (text.removesuffix("**Bold**\n") + "old\n", True)):
            output = self.gate.event(hook_event_name="PostToolUse", tool_name="Edit", tool_input=edit,
                                     tool_response={"originalFile": before})
            self.assertEqual(bool(output), warn)
        for line, warn in ((2, False), (4, True)):
            patch = {"newStart": line, "newLines": 1, "lines": ["-old", "+**Bold**"]}
            output = self.gate.event(hook_event_name="PostToolUse", tool_name="Edit", tool_input=edit,
                                     tool_response={"originalFile": None, "structuredPatch": [patch]})
            self.assertEqual(bool(output), warn)

    def test_an_edit_inside_a_listing_is_skipped(self) -> None:
        target = self.tmp / "paper" / "main.tex"
        target.parent.mkdir()
        target.write_text("\\begin{lstlisting}\nx = a**2 + b**2\n\\end{lstlisting}\n", encoding="utf-8")
        edit = {"file_path": str(target), "old_string": "x = 1", "new_string": "x = a**2 + b**2"}
        self.assertIsNone(self.gate.event(hook_event_name="PostToolUse", tool_name="Edit", tool_input=edit))


class MechanicalCheckTests(unittest.TestCase):
    def rules(self, text: str, suffix: str = ".tex") -> set[str]:
        return {finding.rule for finding in wg.check_text(text, suffix)}

    def test_each_rule_fires(self) -> None:
        self.assertIn("chat formatting in a .tex source", self.rules("**Bold** text.\n"))
        self.assertIn("chat formatting in a .tex source", self.rules("## Results\n"))
        self.assertIn("an opener that only announces importance", self.rules("It is important to note that $G$ is planar.\n"))
        self.assertIn("leftover chat text", self.rules("Here is the revised proof.\n"))
        self.assertIn("a bare \\ref; refer with \\cref", self.rules("See \\ref{fig:a}.\n"))
        self.assertIn("no comma after an introductory connective", self.rules("Thus $G$ is planar.\n"))
        self.assertIn("no comma after an introductory connective", self.rules("  \\item Finally we show it.\n"))
        self.assertIn("stacked hedges", self.rules("This may possibly hold.\n"))

    def test_correct_text_is_clean(self) -> None:
        clean = (
            "Therefore, $G$ is planar. See \\cref{fig:a} and \\eqref{eq:1}.\n",
            "In addition to the bound above, we show more. As a result of \\cref{thm:main}, it holds.\n",
            "Thus far we have $X^{**}$ and $Y^{**}$.\n",
            "\\newcommand{\\figref}[1]{Figure~\\ref{#1}}\n",
            "The agent was deployed as an AI agent.\n",
        )
        for text in clean:
            self.assertEqual(self.rules(text), set(), text)

    def test_comments_and_verbatim_are_skipped(self) -> None:
        # Both comments would fire a rule if they were not stripped.
        self.assertEqual(self.rules("Text. % Here is the revised proof\n"), set())
        self.assertEqual(self.rules("x % **bold**\n"), set())
        self.assertEqual(self.rules("\\begin{verbatim}\n**x**\n\\end{verbatim}\n"), set())
        self.assertEqual(self.rules("\\begin{Verbatim}\n# comment\n\\end{Verbatim}\n"), set())
        self.assertIn("leftover chat text", self.rules("50\\% done. Here is the revised version.\n"))

    def test_markdown_keeps_its_own_conventions(self) -> None:
        self.assertEqual(self.rules("## Results\n**Bold** words.\nThus the bound holds.\n", ".md"), set())
        self.assertIn("stacked hedges", self.rules("It could possibly hold.\n", ".md"))


class CommandTests(unittest.TestCase):
    def run_hook(self, payload: Any, env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        env = {key: value for key, value in os.environ.items() if key != "AAS_WRITING_GATE"}
        env.update(env_extra or {})
        data = payload if isinstance(payload, str) else json.dumps(payload)
        return subprocess.run(
            [sys.executable, "-I", "-B", str(SCRIPT), "hook", "claude", "--instructions-dir", self.docs],
            input=data, capture_output=True, text=True, encoding="utf-8", env=env, timeout=60, check=False,
        )

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self.docs = str(tmp / "instructions")
        Path(self.docs).mkdir()
        for filename in wg.POLICY_DOCS.values():
            (Path(self.docs) / filename).write_text("rule\n", encoding="utf-8")
        self.env = {"XDG_DATA_HOME": str(tmp / "data")}
        self.deny_payload = {
            "hook_event_name": "PreToolUse", "session_id": "s1", "tool_name": "Write",
            "tool_input": {"file_path": "/w/paper/Định lý.tex", "content": "Đồ thị phẳng."},
        }

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_hook_prints_a_denial(self) -> None:
        result = self.run_hook(self.deny_payload, self.env)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_hook_reads_utf8_whatever_the_console_code_page(self) -> None:
        # A Windows console decodes stdin with its code page. The UTF-8 bytes of
        # "Ł" (C5 81) are not valid cp1252, so a text read of stdin would fail open.
        payload = dict(self.deny_payload, tool_input={"file_path": "/w/paper/Łódź.tex", "content": "Łódź"})
        stdin = io.TextIOWrapper(io.BytesIO(json.dumps(payload, ensure_ascii=False).encode("utf-8")), encoding="cp1252")
        stdout = io.StringIO()
        env = {key: value for key, value in os.environ.items() if key != "AAS_WRITING_GATE"}
        env.update(self.env)
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(sys, "stdin", stdin), \
                mock.patch.object(sys, "stdout", stdout):
            self.assertEqual(wg.cmd_hook(SimpleNamespace(instructions_dir=self.docs)), 0)
        self.assertEqual(json.loads(stdout.getvalue())["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_switch_turns_the_gate_off(self) -> None:
        for value in ("off", "0", "false", "no", "OFF"):
            result = self.run_hook(self.deny_payload, {**self.env, "AAS_WRITING_GATE": value})
            self.assertEqual((result.returncode, result.stdout), (0, ""), value)

    def test_bad_input_fails_open(self) -> None:
        result = self.run_hook("{not json", self.env)
        self.assertEqual((result.returncode, result.stdout), (0, ""))
        self.assertIn("writing gate error", result.stderr)

    def test_read_record_is_private(self) -> None:
        read = {
            "hook_event_name": "PostToolUse", "session_id": "s1", "tool_name": "Read",
            "tool_input": {"file_path": str(Path(self.docs) / "writing-style-settings.md")},
            "tool_response": read_response(Path(self.docs) / "writing-style-settings.md"),
        }
        self.assertEqual(self.run_hook(read, self.env).returncode, 0)
        base = Path(self.env["XDG_DATA_HOME"]) / "ai-agents-skills" / "writing-gate"
        record = base / "claude" / "s1" / "main" / "writing-style-settings.json"
        self.assertTrue(record.is_file())
        if os.name == "posix":
            self.assertEqual(record.stat().st_mode & 0o777, 0o600)
            for folder in (base, base / "claude", record.parent):
                self.assertEqual(folder.stat().st_mode & 0o777, 0o700, folder)

    def test_check_and_doctor_and_self_test(self) -> None:
        sample = Path(self.docs).parent / "sample.tex"
        sample.write_text("Thus it holds.\n", encoding="utf-8")
        check = subprocess.run(
            [sys.executable, "-I", "-B", str(SCRIPT), "check", str(sample)],
            capture_output=True, text=True, encoding="utf-8", timeout=60, check=False,
        )
        self.assertEqual(check.returncode, 0)
        self.assertEqual(len(json.loads(check.stdout)["findings"]), 1)
        doctor = subprocess.run(
            [sys.executable, "-I", "-B", str(SCRIPT), "doctor", "--instructions-dir", self.docs],
            capture_output=True, text=True, encoding="utf-8", env={**os.environ, **self.env}, timeout=60, check=False,
        )
        self.assertEqual(doctor.returncode, 0)
        self.assertEqual(json.loads(doctor.stdout)["policy_docs"], {name: True for name in wg.POLICY_DOCS})
        self_test = subprocess.run(
            [sys.executable, "-I", "-B", str(SCRIPT), "self-test"],
            capture_output=True, text=True, encoding="utf-8", timeout=60, check=False,
        )
        self.assertEqual(self_test.returncode, 0, self_test.stdout + self_test.stderr)
        self.assertEqual(json.loads(self_test.stdout)["status"], "ok")


class HookPlannerTests(unittest.TestCase):
    def actions(self, root: Path, skills: list[str], profile: str = "auto", platform: str = "linux") -> list[dict]:
        # Test a hook-capable target even when the suite runs on Windows.
        return writing_gate_hook_actions(
            root, load_manifests(), skills, [target_for(root, "claude"), target_for(root, "codex")], profile, None,
            platform,
        )

    def test_three_hooks_for_claude_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            actions = self.actions(root, [GATE])
            self.assertEqual(
                [(a["event"], a["managed_id"], a["entry"]["matcher"]) for a in actions],
                [tuple(item) for item in WRITING_GATE_HOOKS],
            )
            for action in actions:
                self.assertEqual(action["agent"], "claude")
                self.assertEqual(action["artifact_type"], "settings-hook-merge")
                self.assertEqual(action["runtime_skill"], GATE)
                self.assertEqual(action["operation"], "merge")
                command = action["entry"]["hooks"][0]["command"]
                self.assertIn("writing_gate.py", command)
                self.assertIn("hook claude --instructions-dir", command)
                self.assertIn(str(target_for(root, "claude").target_dir_for("instruction-doc")), command)

    def test_mixed_targets_do_not_plan_hooks_for_a_skipped_claude_skill(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".claude").mkdir()
            (root / ".codex").mkdir()
            agents = detect_agents(root, ["codex", "claude"])
            manifests = load_manifests()

            def actions():
                plan = build_plan(root, manifests, [GATE], agents, runtime_profile="auto", platform="linux")
                return [action for action in plan["actions"] if action["skill"] == GATE]

            self.assertEqual(sum(a["artifact_type"] == "settings-hook-merge" for a in actions()), 3)
            local = root / ".claude" / "skills" / GATE / "SKILL.md"
            local.parent.mkdir(parents=True)
            local.write_text("Local skill\n", encoding="utf-8")
            blocked = actions()
            by_agent = {a["agent"]: a["operation"] for a in blocked if a["artifact_type"] == "skill-file"}
            self.assertEqual(by_agent, {"claude": "skip", "codex": "create"})
            self.assertFalse(any(a["artifact_type"] == "settings-hook-merge" for a in blocked))

    def test_nothing_unless_the_gate_is_selected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(self.actions(root, ["zotero"]), [])
            self.assertEqual(self.actions(root, ["autonomous-research-loop-runtime"], profile="full"), [])

    def test_invalid_settings_are_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = root / ".claude" / "settings.json"
            settings.parent.mkdir(parents=True)
            settings.write_text("{broken", encoding="utf-8")
            self.assertEqual({a["operation"] for a in self.actions(root, [GATE])}, {"skip"})

    def test_no_hooks_for_a_windows_target(self) -> None:
        # On Windows a hook script that cannot start blocks every write.
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self.actions(Path(tmp), [GATE], platform="windows"), [])

    @POSIX_ONLY
    def test_a_symlinked_settings_file_is_skipped_and_the_rest_applies(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real = root / "real-settings.json"
            real.write_text("{}\n", encoding="utf-8")
            settings = root / ".claude" / "settings.json"
            settings.parent.mkdir(parents=True)
            settings.symlink_to(real)
            actions = self.actions(root, [GATE])
            self.assertEqual({(a["operation"], a["reason"]) for a in actions}, {("skip", "settings file is a symlink")})
            apply_plan(root, {"actions": actions}, dry_run=False)
            self.assertEqual(real.read_text(encoding="utf-8"), "{}\n")

    @POSIX_ONLY
    def test_the_planned_command_survives_odd_paths_and_fails_open(self) -> None:
        if shutil.which("sh") is None:
            self.skipTest("no sh")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "home $HOME `x` [y]"
            root.mkdir()
            command = self.actions(root, [GATE], platform=current_platform())[0]["entry"]["hooks"][0]["command"]
            payload = json.dumps({"hook_event_name": "PreToolUse", "session_id": "s1", "tool_name": "Bash"})
            # The runtime is not installed under this root: the command must still exit 0.
            missing = subprocess.run(
                ["sh", "-c", command], input=payload, capture_output=True, text=True, encoding="utf-8",
                timeout=60, check=False,
            )
            self.assertEqual((missing.returncode, missing.stdout), (0, ""))
            runtime = root / ".local" / "share" / "ai-agents-skills" / "runtime" / "workspace" / "skills" / GATE
            runtime.mkdir(parents=True)
            shutil.copy2(SCRIPT, runtime / "writing_gate.py")
            docs = target_for(root, "claude").target_dir_for("instruction-doc")
            docs.mkdir(parents=True)
            (docs / "writing-style-settings.md").write_text("rule\n", encoding="utf-8")
            write = json.dumps({
                "hook_event_name": "PreToolUse", "session_id": "s1", "tool_name": "Write",
                "tool_input": {"file_path": "/w/reports/r.md", "content": "x"},
            })
            denied = subprocess.run(
                ["sh", "-c", command], input=write, capture_output=True, text=True, encoding="utf-8",
                env={**{key: value for key, value in os.environ.items() if key != "AAS_WRITING_GATE"},
                     "XDG_DATA_HOME": str(Path(tmp) / "data")},
                timeout=60, check=False,
            )
            self.assertEqual(denied.returncode, 0, denied.stderr)
            self.assertEqual(json.loads(denied.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")


def without_state(root: Path) -> dict[str, Any]:
    """Every file outside the installer state; settings.json as parsed JSON, since
    the installer rewrites it with sorted keys."""
    files: dict[str, Any] = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file() or ".ai-agents-skills" in path.relative_to(root).parts:
            continue
        key = path.relative_to(root).as_posix()
        files[key] = json.loads(path.read_text(encoding="utf-8")) if path.name == "settings.json" else path.read_bytes()
    return files


@NATIVE_WINDOWS_MUTATION_SKIP
class HookLifecycleTests(unittest.TestCase):
    def install(self, root: Path, skills: list[str]) -> dict:
        planned = build_plan(
            root, load_manifests(), skills, detect_agents(root, ["claude"]),
            requested_agents=["claude"], runtime_profile="auto",
        )
        return apply_plan(root, planned, dry_run=False)

    def round_trip(self, original: dict | None, skills: list[str]) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = root / ".claude" / "settings.json"
            settings.parent.mkdir(parents=True)
            if original is not None:
                settings.write_text(json.dumps(original, indent=2) + "\n", encoding="utf-8")
            baseline = without_state(root)
            result = self.install(root, skills)
            data = json.loads(settings.read_text(encoding="utf-8"))
            for event, managed_id, _matcher in WRITING_GATE_HOOKS:
                self.assertTrue(any(entry.get("_id") == managed_id for entry in data["hooks"][event]), event)
            self.assertEqual(verify(root)["status"], "ok")
            uninstall(root, dry_run=False)
            self.assertEqual(without_state(root), baseline)
            result = self.install(root, skills)
            rollback(root, run_id=result["run_id"], dry_run=False)
            self.assertEqual(without_state(root), baseline)

    def test_fresh_claude_home(self) -> None:
        self.round_trip(None, [GATE])

    def test_settings_without_hooks(self) -> None:
        self.round_trip({"model": "opus"}, [GATE])

    def test_settings_with_user_hooks(self) -> None:
        self.round_trip(
            {"model": "opus", "hooks": {"PreToolUse": [{"matcher": "Write", "hooks": [{"type": "command", "command": "fmt"}]}]}},
            [GATE],
        )

    def test_shared_with_the_autoloop_hook(self) -> None:
        self.round_trip(None, [GATE, "autonomous-research-loop-runtime"])

    def test_users_own_empty_settings_file(self) -> None:
        self.round_trip({}, [GATE])

    def test_users_empty_hooks_object_shared_with_the_autoloop_hook(self) -> None:
        self.round_trip({"hooks": {}}, [GATE, "autonomous-research-loop-runtime"])

    def test_users_empty_event_list(self) -> None:
        self.round_trip({"hooks": {"Stop": []}}, [GATE])

    def test_single_record_uninstall_keeps_the_users_settings(self) -> None:
        original = {
            "model": "opus",
            "hooks": {"PreToolUse": [{"matcher": "Write", "hooks": [{"type": "command", "command": "fmt"}]}]},
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = root / ".claude" / "settings.json"
            settings.parent.mkdir(parents=True)
            settings.write_text(json.dumps(original, indent=2) + "\n", encoding="utf-8")
            actions = writing_gate_hook_actions(
                root, load_manifests(), [GATE], [target_for(root, "claude")], "auto", None, current_platform(),
            )
            apply_plan(root, {"actions": actions}, dry_run=False)
            artifacts = [a for a in load_state(root)["artifacts"] if a.get("artifact_type") == "settings-hook-merge"]
            self.assertEqual(len(artifacts), 3)
            for artifact in artifacts:
                self.assertTrue(apply_uninstall_action(plan_uninstall_action(artifact, root), root)["completed"])
            self.assertEqual(json.loads(settings.read_text(encoding="utf-8")), original)


if __name__ == "__main__":
    unittest.main()
