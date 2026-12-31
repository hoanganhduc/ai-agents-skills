from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import json
import os
import tempfile
import unittest
from pathlib import Path, PurePosixPath

from installer.ai_agents_skills.apply import apply_plan, artifact_key
from installer.ai_agents_skills.json_merge import (
    json_array_at,
    load_json_object,
    merge_owned_strings,
    owned_string_entries,
    owned_strings_to_remove,
    remove_owned_strings,
    user_removed_strings,
)
from installer.ai_agents_skills.lifecycle import (
    json_list_rollback_issue,
    load_run_actions,
    mark_created_settings_file_groups,
    plan_uninstall_action,
    rollback,
    uninstall,
)
from installer.ai_agents_skills.state import artifact_signature, load_state, state_for_root
from installer.ai_agents_skills.target_surfaces import MECHANISMS
from installer.ai_agents_skills.verify import verify


NATIVE_WINDOWS_MUTATION_SKIP = unittest.skipIf(
    os.name == "nt",
    "native Windows apply/uninstall/rollback are dry-run-only until handle-bound mutation lands",
)

ASK = ["permissions", "ask"]
PUSH = "Bash(git push:*)"
COMMIT = "Bash(git commit:*)"
RESET = "Bash(git reset:*)"
OWNED = [PUSH, COMMIT]

USER_SETTINGS = {
    "model": "opus",
    "permissions": {
        "allow": ["Bash(git status)"],
        "ask": ["Bash(rm:*)"],
        "deny": ["WebFetch"],
    },
    "hooks": {
        "Stop": [{"hooks": [{"type": "command", "command": "user-stop"}]}],
        "PreToolUse": [{"matcher": "Write", "hooks": [{"type": "command", "command": "fmt"}]}],
    },
}


def with_ask(settings: dict, *strings: str) -> dict:
    """Return ``settings`` with ``strings`` appended to its ``permissions.ask``."""
    result = json.loads(json.dumps(settings))
    result.setdefault("permissions", {}).setdefault("ask", []).extend(strings)
    return result


def stable_bytes(data: dict) -> str:
    """The exact text the settings-hook merge writes for ``data``."""
    return json.dumps(data, indent=2, sort_keys=True) + "\n"


class OwnedStringsHelperTests(unittest.TestCase):
    """The pure JSON helpers: what is added, kept, reported and taken out."""

    def test_merge_into_empty_settings_creates_the_array_and_records_it(self) -> None:
        outcome = merge_owned_strings({}, ASK, OWNED)
        self.assertTrue(outcome.changed)
        self.assertEqual(outcome.settings, {"permissions": {"ask": OWNED}})
        self.assertEqual(outcome.created_containers, ["permissions", "permissions.ask"])
        self.assertEqual(outcome.added, OWNED)
        self.assertEqual(outcome.removed, [])
        self.assertEqual(outcome.user_removed, [])
        self.assertEqual(
            outcome.entries,
            [
                {"value": PUSH, "existed_before": False, "user_removed": False},
                {"value": COMMIT, "existed_before": False, "user_removed": False},
            ],
        )

    def test_merge_appends_after_user_strings_and_leaves_everything_else_alone(self) -> None:
        outcome = merge_owned_strings(USER_SETTINGS, ASK, OWNED)
        self.assertEqual(outcome.settings, with_ask(USER_SETTINGS, *OWNED))
        self.assertEqual(outcome.created_containers, [])
        # The input is never modified in place.
        self.assertEqual(USER_SETTINGS["permissions"]["ask"], ["Bash(rm:*)"])

    def test_a_string_already_present_is_the_users_and_is_never_added_twice(self) -> None:
        settings = with_ask(USER_SETTINGS, PUSH)
        outcome = merge_owned_strings(settings, ASK, OWNED)
        self.assertEqual(outcome.added, [COMMIT])
        self.assertEqual(outcome.settings["permissions"]["ask"], ["Bash(rm:*)", PUSH, COMMIT])
        self.assertTrue(outcome.entries[0]["existed_before"])
        self.assertFalse(outcome.entries[1]["existed_before"])
        self.assertEqual(owned_strings_to_remove(outcome.settings, ASK, outcome.entries), [COMMIT])

    def test_remerge_with_the_recorded_entries_changes_nothing(self) -> None:
        once = merge_owned_strings(USER_SETTINGS, ASK, OWNED)
        twice = merge_owned_strings(once.settings, ASK, OWNED, once.entries)
        self.assertFalse(twice.changed)
        self.assertEqual(twice.settings, once.settings)
        self.assertEqual(twice.entries, once.entries)
        self.assertEqual(twice.added, [])

    def test_an_owned_string_the_user_removed_stays_removed_and_is_reported(self) -> None:
        once = merge_owned_strings(USER_SETTINGS, ASK, OWNED)
        edited = json.loads(json.dumps(once.settings))
        edited["permissions"]["ask"].remove(PUSH)
        twice = merge_owned_strings(edited, ASK, OWNED, once.entries)
        self.assertFalse(twice.changed)
        self.assertNotIn(PUSH, twice.settings["permissions"]["ask"])
        self.assertEqual(twice.user_removed, [PUSH])
        self.assertEqual(
            twice.entries[0], {"value": PUSH, "existed_before": False, "user_removed": True}
        )
        # The record keeps the removal, so every later run keeps honouring it.
        thrice = merge_owned_strings(twice.settings, ASK, OWNED, twice.entries)
        self.assertFalse(thrice.changed)
        self.assertEqual(thrice.user_removed, [PUSH])

    def test_a_string_the_user_put_back_after_removing_it_becomes_theirs(self) -> None:
        once = merge_owned_strings({}, ASK, OWNED)
        removed = merge_owned_strings({"permissions": {"ask": [COMMIT]}}, ASK, OWNED, once.entries)
        self.assertEqual(removed.user_removed, [PUSH])
        restored = merge_owned_strings(
            {"permissions": {"ask": [COMMIT, PUSH]}}, ASK, OWNED, removed.entries
        )
        self.assertFalse(restored.changed)
        self.assertEqual(
            restored.entries[0], {"value": PUSH, "existed_before": True, "user_removed": False}
        )
        self.assertEqual(
            owned_strings_to_remove(restored.settings, ASK, restored.entries), [COMMIT]
        )

    def test_strings_dropped_from_the_owned_set_go_only_if_the_installer_added_them(self) -> None:
        once = merge_owned_strings(with_ask(USER_SETTINGS, PUSH), ASK, OWNED)
        self.assertEqual(once.added, [COMMIT])
        narrowed = merge_owned_strings(once.settings, ASK, [RESET], once.entries)
        self.assertTrue(narrowed.changed)
        self.assertEqual(narrowed.removed, [COMMIT])
        self.assertEqual(narrowed.added, [RESET])
        self.assertEqual(narrowed.settings["permissions"]["ask"], ["Bash(rm:*)", PUSH, RESET])

    def test_remove_restores_the_original_and_prunes_what_the_merge_created(self) -> None:
        original = {"model": "opus"}
        outcome = merge_owned_strings(original, ASK, OWNED)
        restored, changed = remove_owned_strings(
            outcome.settings, ASK, outcome.added, outcome.created_containers
        )
        self.assertTrue(changed)
        self.assertEqual(restored, original)

    def test_remove_keeps_user_authored_empty_containers(self) -> None:
        for original in ({"permissions": {}}, {"permissions": {"ask": []}}):
            with self.subTest(original=original):
                outcome = merge_owned_strings(original, ASK, OWNED)
                restored, _ = remove_owned_strings(
                    outcome.settings, ASK, outcome.added, outcome.created_containers
                )
                self.assertEqual(restored, original)

    def test_remove_keeps_a_created_container_the_user_has_since_filled(self) -> None:
        outcome = merge_owned_strings({}, ASK, OWNED)
        edited = json.loads(json.dumps(outcome.settings))
        edited["permissions"]["allow"] = ["Bash(ls)"]
        restored, _ = remove_owned_strings(edited, ASK, outcome.added, outcome.created_containers)
        self.assertEqual(restored, {"permissions": {"allow": ["Bash(ls)"]}})

    def test_remove_takes_one_copy_when_the_user_duplicated_an_owned_string(self) -> None:
        restored, changed = remove_owned_strings({"permissions": {"ask": [PUSH, PUSH]}}, ASK, [PUSH])
        self.assertTrue(changed)
        self.assertEqual(restored, {"permissions": {"ask": [PUSH]}})

    def test_remove_is_a_noop_when_nothing_given_is_present(self) -> None:
        settings = {"permissions": {"ask": ["Bash(rm:*)"]}}
        restored, changed = remove_owned_strings(settings, ASK, OWNED, ["permissions.ask"])
        self.assertFalse(changed)
        self.assertEqual(restored, settings)

    def test_a_path_that_is_not_objects_then_an_array_is_refused(self) -> None:
        for settings in (
            {"permissions": "ask"},
            {"permissions": None},
            {"permissions": {"ask": "Bash(rm:*)"}},
            {"permissions": {"ask": {"Bash(rm:*)": True}}},
        ):
            with self.subTest(settings=settings):
                before = json.dumps(settings)
                with self.assertRaises(ValueError):
                    merge_owned_strings(settings, ASK, OWNED)
                with self.assertRaises(ValueError):
                    remove_owned_strings(settings, ASK, OWNED)
                self.assertEqual(json.dumps(settings), before)

    def test_owned_strings_must_be_strings(self) -> None:
        with self.assertRaises(ValueError):
            merge_owned_strings({}, ASK, [PUSH, 3])  # type: ignore[list-item]
        with self.assertRaises(ValueError):
            merge_owned_strings({}, [], OWNED)

    def test_missing_array_reads_as_absent(self) -> None:
        self.assertIsNone(json_array_at({}, ASK))
        self.assertIsNone(json_array_at({"permissions": {}}, ASK))
        self.assertEqual(json_array_at({"permissions": {"ask": [PUSH]}}, ASK), [PUSH])

    def test_user_removed_strings_reports_recorded_and_newly_missing_strings(self) -> None:
        entries = [
            {"value": PUSH, "existed_before": False, "user_removed": False},
            {"value": COMMIT, "existed_before": True, "user_removed": False},
            {"value": RESET, "existed_before": False, "user_removed": True},
        ]
        settings = {"permissions": {"ask": [COMMIT]}}
        self.assertEqual(user_removed_strings(settings, ASK, entries), [PUSH, RESET])
        self.assertEqual(user_removed_strings({}, ASK, entries), [PUSH, COMMIT, RESET])

    def test_owned_string_entries_refuses_a_damaged_record(self) -> None:
        good = {
            "file": "settings.json",
            "json_path": ASK,
            "value": PUSH,
            "existed_before": False,
            "user_removed": False,
        }
        self.assertEqual(
            owned_string_entries({"setting_path": ASK, "owned_strings": [good]}), [good]
        )
        for record in (
            {"setting_path": ASK},
            {"setting_path": ASK, "owned_strings": "nope"},
            {"setting_path": ASK, "owned_strings": [{**good, "json_path": ["permissions", "deny"]}]},
            {"setting_path": ASK, "owned_strings": [{**good, "existed_before": "no"}]},
            {"setting_path": ASK, "owned_strings": [{**good, "value": 1}]},
            {"setting_path": ASK, "owned_strings": [good, good]},
            {"setting_path": ASK, "owned_strings": [{k: v for k, v in good.items() if k != "file"}]},
        ):
            with self.subTest(record=record):
                with self.assertRaises(ValueError):
                    owned_string_entries(record)


def list_action(path: Path, strings: list[str], *, agent: str = "claude", operation: str = "merge") -> dict:
    return {
        "kind": "json-list-merge",
        "agent": agent,
        "skill": "scope-consent",
        "path": str(path),
        "artifact_type": "settings-list-merge",
        "artifact_id": "settings-list:permissions.ask",
        "artifact_name": "permissions.ask",
        "setting_path": list(ASK),
        "strings": list(strings),
        "classification": "managed",
        "operation": operation,
        "current_signature": artifact_signature(path),
    }


def planned(root: Path, path: Path, strings: list[str], *, agent: str = "claude") -> dict:
    """Plan one list merge the way the planner does: from the file and the last record."""
    action = list_action(path, strings, agent=agent)
    key = artifact_key(action)
    previous = next((item for item in load_state(root)["artifacts"] if item.get("key") == key), None)
    current, _ = load_json_object(path)
    entries = owned_string_entries(previous) if previous is not None else []
    outcome = merge_owned_strings(current, ASK, strings, entries)
    action["operation"] = "merge" if outcome.changed else "noop"
    return {"actions": [action]}


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=4) + "\n", encoding="utf-8")


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def list_record(root: Path) -> dict:
    return next(
        item for item in load_state(root)["artifacts"] if item.get("artifact_type") == "settings-list-merge"
    )


def list_records(root: Path) -> list[dict]:
    return [
        item for item in load_state(root)["artifacts"] if item.get("artifact_type") == "settings-list-merge"
    ]


SETTINGS_FILES = {
    "claude": Path(".claude") / "settings.json",
    "antigravity": Path(".gemini") / "antigravity-cli" / "settings.json",
}


@NATIVE_WINDOWS_MUTATION_SKIP
class JsonListMergeLifecycleTests(unittest.TestCase):
    """Apply, re-apply, verify, uninstall and rollback through the real lifecycle."""

    def test_round_trip_keeps_user_permissions_and_hooks(self) -> None:
        for agent, relative in SETTINGS_FILES.items():
            with self.subTest(agent=agent), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                settings = root / relative
                write_json(settings, USER_SETTINGS)

                apply_plan(root, planned(root, settings, OWNED, agent=agent), dry_run=False)
                expected = with_ask(USER_SETTINGS, *OWNED)
                self.assertEqual(settings.read_text(encoding="utf-8"), stable_bytes(expected))
                self.assertEqual(verify(root)["status"], "ok")

                installed = settings.read_bytes()
                again = apply_plan(root, planned(root, settings, OWNED, agent=agent), dry_run=False)
                self.assertEqual(again["actions"][0]["operation"], "noop")
                self.assertFalse(again["actions"][0]["applied"])
                self.assertEqual(settings.read_bytes(), installed)
                self.assertEqual(len(list_records(root)), 1)

                uninstall(root, dry_run=False)
                self.assertEqual(settings.read_text(encoding="utf-8"), stable_bytes(USER_SETTINGS))
                self.assertEqual(list_records(root), [])

    def test_state_records_each_owned_string(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = root / SETTINGS_FILES["claude"]
            write_json(settings, with_ask(USER_SETTINGS, PUSH))
            apply_plan(root, planned(root, settings, OWNED), dry_run=False)
            record = list_record(root)
            self.assertEqual(record["setting_path"], ASK)
            self.assertEqual(record["strings"], OWNED)
            self.assertEqual(
                record["owned_strings"],
                [
                    {
                        "file": str(settings),
                        "json_path": ASK,
                        "value": PUSH,
                        "existed_before": True,
                        "user_removed": False,
                    },
                    {
                        "file": str(settings),
                        "json_path": ASK,
                        "value": COMMIT,
                        "existed_before": False,
                        "user_removed": False,
                    },
                ],
            )
            self.assertEqual(record["added_strings"], [COMMIT])

    def test_a_pre_existing_identical_user_string_survives_uninstall(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = root / SETTINGS_FILES["claude"]
            original = with_ask(USER_SETTINGS, PUSH)
            write_json(settings, original)
            apply_plan(root, planned(root, settings, OWNED), dry_run=False)
            apply_plan(root, planned(root, settings, OWNED), dry_run=False)
            uninstall(root, dry_run=False)
            self.assertEqual(read_json(settings), original)
            self.assertIn(PUSH, read_json(settings)["permissions"]["ask"])

    def test_an_owned_string_the_user_removed_is_not_added_back_and_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = root / SETTINGS_FILES["claude"]
            write_json(settings, USER_SETTINGS)
            apply_plan(root, planned(root, settings, OWNED), dry_run=False)

            data = read_json(settings)
            data["permissions"]["ask"].remove(PUSH)
            write_json(settings, data)

            for _ in range(2):
                result = apply_plan(root, planned(root, settings, OWNED), dry_run=False)["actions"][0]
                self.assertFalse(result["applied"])
                self.assertEqual(result["user_removed"], [PUSH])
                self.assertIn(PUSH, result["reason"])
                self.assertNotIn(PUSH, read_json(settings)["permissions"]["ask"])
                entry = next(e for e in list_record(root)["owned_strings"] if e["value"] == PUSH)
                self.assertTrue(entry["user_removed"])

            uninstall(root, dry_run=False)
            self.assertEqual(read_json(settings), USER_SETTINGS)

    def test_an_install_that_created_the_file_removes_it_and_its_folder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".gemini").mkdir()
            settings = root / SETTINGS_FILES["antigravity"]
            apply_plan(root, planned(root, settings, OWNED, agent="antigravity"), dry_run=False)
            self.assertEqual(
                settings.read_text(encoding="utf-8"), stable_bytes({"permissions": {"ask": OWNED}})
            )
            uninstall(root, dry_run=False)
            self.assertFalse(settings.exists())
            self.assertFalse(settings.parent.exists())
            self.assertTrue((root / ".gemini").is_dir())

    def test_a_later_run_keeps_the_origin_that_knows_the_file_was_created(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".claude").mkdir()
            settings = root / SETTINGS_FILES["claude"]
            apply_plan(root, planned(root, settings, OWNED), dry_run=False)
            apply_plan(root, planned(root, settings, [*OWNED, RESET]), dry_run=False)
            self.assertEqual(read_json(settings), {"permissions": {"ask": [*OWNED, RESET]}})
            self.assertTrue(list_record(root)["uninstall"]["created_file"])
            uninstall(root, dry_run=False)
            self.assertFalse(settings.exists())

    def test_uninstall_prunes_only_containers_the_merge_created(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = root / SETTINGS_FILES["claude"]
            write_json(settings, {"model": "opus"})
            apply_plan(root, planned(root, settings, OWNED), dry_run=False)
            data = read_json(settings)
            data["permissions"]["allow"] = ["Bash(ls)"]
            write_json(settings, data)
            uninstall(root, dry_run=False)
            self.assertEqual(read_json(settings), {"model": "opus", "permissions": {"allow": ["Bash(ls)"]}})

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = root / SETTINGS_FILES["claude"]
            write_json(settings, {"permissions": {"ask": []}})
            apply_plan(root, planned(root, settings, OWNED), dry_run=False)
            uninstall(root, dry_run=False)
            self.assertEqual(read_json(settings), {"permissions": {"ask": []}})

    def test_rollback_restores_the_previous_owned_set(self) -> None:
        for scoped_to_run in (False, True):
            with self.subTest(scoped_to_run=scoped_to_run), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                settings = root / SETTINGS_FILES["claude"]
                write_json(settings, USER_SETTINGS)
                apply_plan(root, planned(root, settings, OWNED), dry_run=False)
                second = apply_plan(root, planned(root, settings, [PUSH, RESET]), dry_run=False)
                self.assertEqual(
                    read_json(settings)["permissions"]["ask"], ["Bash(rm:*)", PUSH, RESET]
                )

                rollback(root, run_id=second["run_id"] if scoped_to_run else None, dry_run=False)
                self.assertEqual(read_json(settings), with_ask(USER_SETTINGS, *OWNED))
                self.assertEqual(list_record(root)["strings"], OWNED)
                self.assertEqual(verify(root)["status"], "ok")

                uninstall(root, dry_run=False)
                self.assertEqual(read_json(settings), USER_SETTINGS)

    def test_rolling_back_an_older_run_waits_for_the_later_run_that_added_strings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = root / SETTINGS_FILES["claude"]
            write_json(settings, USER_SETTINGS)
            first = apply_plan(root, planned(root, settings, OWNED), dry_run=False)
            second = apply_plan(root, planned(root, settings, [*OWNED, RESET]), dry_run=False)
            installed = settings.read_bytes()

            # Undoing the first run alone would drop the record that owns RESET
            # and leave RESET in the array with no owner.
            [older] = [
                item
                for item in load_run_actions(root, load_state(root), first["run_id"])
                if item.get("artifact_type") == "settings-list-merge"
            ]
            issue = json_list_rollback_issue(older, load_state(root))
            self.assertIsNotNone(issue)
            self.assertIn(RESET, issue)
            with self.assertRaisesRegex(ValueError, "a later run added owned strings"):
                rollback(root, run_id=first["run_id"], dry_run=False)
            self.assertEqual(settings.read_bytes(), installed)

            rollback(root, run_id=second["run_id"], dry_run=False)
            self.assertEqual(read_json(settings), with_ask(USER_SETTINGS, *OWNED))
            rollback(root, run_id=first["run_id"], dry_run=False)
            self.assertEqual(read_json(settings), USER_SETTINGS)
            self.assertEqual(list_records(root), [])

    def test_rolling_back_an_older_run_is_allowed_when_later_runs_added_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = root / SETTINGS_FILES["claude"]
            write_json(settings, USER_SETTINGS)
            first = apply_plan(root, planned(root, settings, OWNED), dry_run=False)
            data = read_json(settings)
            data["permissions"]["ask"].remove(COMMIT)  # the user takes one out
            write_json(settings, data)
            later = apply_plan(root, planned(root, settings, OWNED), dry_run=False)
            self.assertEqual(later["actions"][0]["user_removed"], [COMMIT])

            rollback(root, run_id=first["run_id"], dry_run=False)
            self.assertEqual(read_json(settings), USER_SETTINGS)
            self.assertEqual(list_records(root), [])

    def test_rollback_keeps_user_edits_made_after_install(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = root / SETTINGS_FILES["claude"]
            write_json(settings, USER_SETTINGS)
            apply_plan(root, planned(root, settings, OWNED), dry_run=False)
            data = read_json(settings)
            data["env"] = {"LANG": "C"}
            data["permissions"]["ask"].append("Bash(curl:*)")
            write_json(settings, data)
            rollback(root, dry_run=False)
            expected = with_ask(USER_SETTINGS, "Bash(curl:*)")
            expected["env"] = {"LANG": "C"}
            self.assertEqual(read_json(settings), expected)
            self.assertEqual(list_records(root), [])

    def test_rollback_of_the_run_that_created_the_file_deletes_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".claude").mkdir()
            settings = root / SETTINGS_FILES["claude"]
            apply_plan(root, planned(root, settings, OWNED), dry_run=False)
            self.assertTrue(settings.exists())
            rollback(root, dry_run=False)
            self.assertFalse(settings.exists())
            self.assertTrue((root / ".claude").is_dir())

    def test_a_symlinked_settings_file_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real = root / "dotfiles" / "settings.json"
            write_json(real, USER_SETTINGS)
            settings = root / SETTINGS_FILES["claude"]
            settings.parent.mkdir(parents=True)
            settings.symlink_to(real)
            before = real.read_bytes()

            with self.assertRaisesRegex(ValueError, "symlinked settings file"):
                apply_plan(root, {"actions": [list_action(settings, OWNED)]}, dry_run=False)
            self.assertEqual(real.read_bytes(), before)
            self.assertTrue(settings.is_symlink())

            # A planned skip never opens the file, so it must not abort the plan.
            skip = list_action(settings, OWNED, operation="skip")
            skip.update(classification="conflict", reason="settings file is a symlink")
            result = apply_plan(root, {"actions": [skip]}, dry_run=False)["actions"][0]
            self.assertFalse(result["managed"])
            self.assertEqual(list_records(root), [])
            self.assertEqual(real.read_bytes(), before)

    def test_a_settings_file_that_became_a_symlink_is_left_alone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = root / SETTINGS_FILES["claude"]
            write_json(settings, USER_SETTINGS)
            apply_plan(root, planned(root, settings, OWNED), dry_run=False)
            real = root / "dotfiles" / "settings.json"
            real.parent.mkdir()
            settings.rename(real)
            settings.symlink_to(real)
            before = real.read_bytes()

            planned_uninstall = plan_uninstall_action(list_record(root), root)
            self.assertEqual(planned_uninstall["operation"], "skip-conflict")
            with self.assertRaisesRegex(ValueError, "refusing rollback"):
                rollback(root, dry_run=False)
            uninstall(root, dry_run=False)
            self.assertEqual(real.read_bytes(), before)
            self.assertTrue(settings.is_symlink())

    def test_invalid_json_is_left_alone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = root / SETTINGS_FILES["claude"]
            settings.parent.mkdir(parents=True)
            settings.write_text("{ not json\n", encoding="utf-8")

            skip = list_action(settings, OWNED, operation="skip")
            skip.update(classification="conflict", reason="settings file is not valid JSON")
            result = apply_plan(root, {"actions": [skip]}, dry_run=False)["actions"][0]
            self.assertFalse(result["managed"])
            self.assertEqual(settings.read_text(encoding="utf-8"), "{ not json\n")
            with self.assertRaisesRegex(ValueError, "not valid JSON"):
                apply_plan(root, {"actions": [list_action(settings, OWNED)]}, dry_run=False)
            self.assertEqual(settings.read_text(encoding="utf-8"), "{ not json\n")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = root / SETTINGS_FILES["claude"]
            write_json(settings, USER_SETTINGS)
            apply_plan(root, planned(root, settings, OWNED), dry_run=False)
            settings.write_text("{ broken by hand\n", encoding="utf-8")

            planned_uninstall = plan_uninstall_action(list_record(root), root)
            self.assertEqual(planned_uninstall["operation"], "skip-conflict")
            self.assertEqual(planned_uninstall["reason"], "settings file is not valid JSON")
            with self.assertRaisesRegex(ValueError, "refusing rollback"):
                rollback(root, dry_run=False)
            uninstall(root, dry_run=False)
            self.assertEqual(settings.read_text(encoding="utf-8"), "{ broken by hand\n")
            self.assertEqual(verify(root)["status"], "failed")

    def test_verify_holds_the_install_to_the_strings_it_added(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = root / SETTINGS_FILES["claude"]
            write_json(settings, with_ask(USER_SETTINGS, PUSH))
            apply_plan(root, planned(root, settings, OWNED), dry_run=False)

            data = read_json(settings)
            data["permissions"]["allow"].append("Bash(ls)")
            data["permissions"]["ask"].remove(PUSH)  # the user's own copy
            write_json(settings, data)
            self.assertEqual(verify(root)["status"], "ok")

            data["permissions"]["ask"].remove(COMMIT)  # the string the install added
            write_json(settings, data)
            report = verify(root)
            self.assertEqual(report["status"], "failed")
            check = next(
                c for c in report["results"][0]["checks"] if c["name"] == "managed-strings-present"
            )
            self.assertFalse(check["ok"])
            self.assertIn(COMMIT, check["detail"])

    def test_rollback_is_refused_before_any_edit_when_a_record_is_damaged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = root / SETTINGS_FILES["claude"]
            write_json(settings, USER_SETTINGS)
            apply_plan(root, planned(root, settings, OWNED), dry_run=False)
            installed = settings.read_bytes()
            record = list_record(root)
            self.assertIsNone(json_list_rollback_issue(record))
            for field, value in (
                ("added_strings", None),
                ("removed_strings", [3]),
                ("owned_strings", [{"value": PUSH}]),
                ("setting_path", ["permissions", "deny"]),
            ):
                with self.subTest(field=field):
                    self.assertIsNotNone(json_list_rollback_issue({**record, field: value}))
            self.assertEqual(settings.read_bytes(), installed)

    def test_a_first_run_that_added_nothing_does_not_hide_later_additions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = root / SETTINGS_FILES["claude"]
            original = with_ask(USER_SETTINGS, *OWNED)
            write_json(settings, original)
            first = apply_plan(root, planned(root, settings, OWNED), dry_run=False)["actions"][0]
            self.assertEqual(first["operation"], "noop")

            # The user deletes the file; the next run creates it, so it takes no
            # backup, and its additions must still leave on uninstall.
            settings.unlink()
            apply_plan(root, planned(root, settings, [*OWNED, RESET]), dry_run=False)
            self.assertEqual(read_json(settings), {"permissions": {"ask": [RESET]}})
            self.assertEqual(list_record(root)["uninstall"]["action"], "json-list-remove")
            uninstall(root, dry_run=False)
            self.assertFalse(settings.exists())


class OwnedStringStateTests(unittest.TestCase):
    def test_owned_string_files_translate_with_the_record(self) -> None:
        artifact = r"C:\Users\...\.claude\settings.json"
        state = {
            "schema_version": 2,
            "artifacts": [
                {
                    "key": f"claude:settings-list:permissions.ask:{artifact}",
                    "agent": "claude",
                    "skill": "scope-consent",
                    "artifact": artifact,
                    "artifact_type": "settings-list-merge",
                    "managed": True,
                    "setting_path": ASK,
                    "owned_strings": [
                        {
                            "file": artifact,
                            "json_path": ASK,
                            "value": PUSH,
                            "existed_before": False,
                            "user_removed": False,
                        }
                    ],
                    "uninstall": {"action": "json-list-remove"},
                }
            ],
            "runs": [],
            "uninstall_records": [],
        }
        translated = state_for_root(state, PurePosixPath("/mnt/c/Users/..."))  # type: ignore[arg-type]
        item = translated["artifacts"][0]
        self.assertEqual(item["artifact"], "/mnt/c/Users/.../.claude/settings.json")
        self.assertEqual(item["owned_strings"][0]["file"], item["artifact"])
        self.assertEqual(owned_string_entries(item)[0]["value"], PUSH)

    def test_the_merge_mechanism_is_declared(self) -> None:
        self.assertIn("json-list-merge", MECHANISMS)

    def test_only_a_shared_settings_file_shares_its_created_fact(self) -> None:
        def records(*skills: str) -> list[dict]:
            return [
                {
                    "artifact_type": "settings-hook-merge",
                    "artifact": "/fake/.claude/settings.json",
                    "skill": skill,
                    "uninstall": {"action": "merge-remove", "created_file": index == 0},
                }
                for index, skill in enumerate(skills)
            ]

        # A single merge that is not scope-consent leaves its record exactly as it was.
        alone = records("autonomous-research-loop-runtime")
        before = json.loads(json.dumps(alone))
        mark_created_settings_file_groups(alone)
        self.assertEqual(alone, before)

        # A scope-consent merge, or more than one merge, makes the file shared.
        for skills in (
            ("autonomous-research-loop-runtime", "scope-consent"),
            ("autonomous-research-loop-runtime", "writing-gate-runtime"),
        ):
            shared = records(*skills)
            mark_created_settings_file_groups(shared)
            self.assertEqual([item.get("delete_settings_file_if_empty") for item in shared], [True, True], skills)


if __name__ == "__main__":
    unittest.main()
