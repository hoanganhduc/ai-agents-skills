"""Idempotent merge of a single managed hook entry into a JSON settings file.

JSON cannot carry the Markdown managed-block comment markers used elsewhere in
this installer, so a managed settings entry is identified by two tag fields,
``_managedBy`` and ``_id``. The pair (MANAGED_BY, managed_id) makes an entry
idempotently upsertable and removable without moving or modifying any
user-authored entry. A full merge-then-remove round trip restores the file to
its pre-merge shape, except that a stripped copy of the managed entry adopted
by the merge leaves with it.

A JSON array of plain strings, such as Claude's ``permissions.ask``, cannot
carry those tags either: the host reads every entry as a rule, and it rewrites
the list itself. There the installer owns individual strings, and ownership
lives only in the installer state, one entry per string (see
:func:`merge_owned_strings` and :func:`owned_string_entries`).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MANAGED_BY = "ai-agents-skills"
MANAGED_BY_KEY = "_managedBy"
MANAGED_ID_KEY = "_id"
OWNED_STRING_FLAGS = ("existed_before", "user_removed")


def json_path_value(settings: dict[str, Any], path: list[str]) -> tuple[bool, Any]:
    """Return whether a dotted JSON path exists and its value."""
    current: Any = settings
    for key in path:
        if not isinstance(current, dict) or key not in current:
            return False, None
        current = current[key]
    return True, current


def merge_json_value(
    settings: dict[str, Any],
    path: list[str],
    value: Any,
) -> tuple[dict[str, Any], bool, list[str], bool, Any]:
    """Set one scalar path without replacing unrelated user configuration.

    Returns ``(merged, changed, created_containers, original_exists,
    original_value)``. Existing non-object intermediate values are conflicts.
    """
    if not path:
        raise ValueError("managed JSON setting path must not be empty")
    result = json.loads(json.dumps(settings))
    original_exists, original_value = json_path_value(result, path)
    current: dict[str, Any] = result
    created: list[str] = []
    traversed: list[str] = []
    for key in path[:-1]:
        traversed.append(key)
        if key not in current:
            child = {}
            current[key] = child
            created.append(".".join(traversed))
        else:
            child = current[key]
        if not isinstance(child, dict):
            raise ValueError(f"settings field `{'.'.join(traversed)}` must be an object when present")
        current = child
    changed = not original_exists or original_value != value
    if changed:
        current[path[-1]] = value
    return result, changed, created, original_exists, original_value


def restore_json_value(
    settings: dict[str, Any],
    path: list[str],
    *,
    installed_value: Any,
    original_exists: bool,
    original_value: Any,
    created_containers: list[str] | None = None,
) -> tuple[dict[str, Any], bool]:
    """Restore one managed scalar if the installed value is still present."""
    exists, current_value = json_path_value(settings, path)
    if not exists:
        return json.loads(json.dumps(settings)), False
    if current_value != installed_value:
        raise ValueError(f"managed JSON setting `{'.'.join(path)}` changed since install")
    result = json.loads(json.dumps(settings))
    parent: dict[str, Any] = result
    for key in path[:-1]:
        child = parent.get(key)
        if not isinstance(child, dict):
            raise ValueError(f"settings field `{key}` changed since install")
        parent = child
    if original_exists:
        parent[path[-1]] = original_value
    else:
        parent.pop(path[-1], None)
        created = set(created_containers or [])
        for depth in range(len(path) - 1, 0, -1):
            container_path = path[:depth]
            if ".".join(container_path) not in created:
                continue
            ancestor: dict[str, Any] = result
            for key in container_path[:-1]:
                child = ancestor.get(key)
                if not isinstance(child, dict):
                    break
                ancestor = child
            child = ancestor.get(container_path[-1])
            if isinstance(child, dict) and not child:
                del ancestor[container_path[-1]]
    return result, True


def load_json_object(path: Path) -> tuple[dict[str, Any], bool]:
    """Read a JSON object from ``path`` as ``(data, existed)``.

    A missing file yields an empty object. A file that is not valid JSON, or
    whose top level is not an object, raises ``ValueError`` so the caller
    refuses to overwrite an unparseable user settings file rather than
    clobbering it.
    """
    if not path.exists():
        return {}, False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"settings file is not valid JSON: {path}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"settings file must contain a JSON object: {path}")
    return data, True


def is_managed_entry(entry: Any, managed_id: str) -> bool:
    return (
        isinstance(entry, dict)
        and entry.get(MANAGED_BY_KEY) == MANAGED_BY
        and entry.get(MANAGED_ID_KEY) == managed_id
    )


def _is_orphaned_entry(item: Any, tagged: dict[str, Any]) -> bool:
    """True when ``item`` is an untagged copy of exactly what this merge writes.

    A settings writer that keeps only the keys it knows about strips
    ``_managedBy`` and ``_id`` and leaves the entry itself behind, unowned. The
    next merge would find no managed entry and append a second copy, so the
    stripped entry is treated as this installer's own orphan and re-tagged in
    place. The match is exact: any extra field, or any difference in the hook
    command, keeps the entry user-authored and untouched.
    """
    if not isinstance(item, dict):
        return False
    if MANAGED_BY_KEY in item or MANAGED_ID_KEY in item:
        return False
    return item == {k: v for k, v in tagged.items() if k not in (MANAGED_BY_KEY, MANAGED_ID_KEY)}


def _hook_event_list(settings: dict[str, Any], event: str) -> list[Any]:
    hooks = settings.get("hooks")
    if hooks is None:
        return []
    if not isinstance(hooks, dict):
        raise ValueError("settings field `hooks` must be an object when present")
    event_entries = hooks.get(event)
    if event_entries is None:
        return []
    if not isinstance(event_entries, list):
        raise ValueError(f"settings field `hooks.{event}` must be an array when present")
    return event_entries


def merge_hook_entry(
    settings: dict[str, Any],
    event: str,
    entry: dict[str, Any],
    managed_id: str,
) -> tuple[dict[str, Any], bool, dict[str, bool]]:
    """Idempotently upsert one managed hook entry under ``hooks.<event>``.

    The entry is tagged with the managed markers. If a managed entry with the
    same id already exists it is replaced; otherwise the entry is appended. An
    untagged entry identical to what this merge writes is adopted in place
    rather than duplicated (see :func:`_is_orphaned_entry`), and a repeat of the
    owned entry is collapsed to one, so an external writer that strips the
    markers cannot make the hook accumulate copies. Every other entry is never
    moved or modified.

    Returns ``(merged, changed, created)`` where ``created`` records whether the merge
    had to create the ``hooks`` object and/or the ``hooks.<event>`` list. Pass
    ``created`` to :func:`remove_hook_entry` so uninstall prunes only what the
    merge added and never a user-authored empty container.
    """
    result = json.loads(json.dumps(settings))
    hooks_existed = isinstance(result.get("hooks"), dict)
    event_existed = hooks_existed and isinstance(result["hooks"].get(event), list)
    created = {"hooks": not hooks_existed, "event": not event_existed}
    existing = _hook_event_list(result, event)
    tagged: dict[str, Any] = {MANAGED_BY_KEY: MANAGED_BY, MANAGED_ID_KEY: managed_id}
    tagged.update({k: v for k, v in entry.items() if k not in (MANAGED_BY_KEY, MANAGED_ID_KEY)})
    new_list: list[Any] = []
    placed = False
    for item in existing:
        if is_managed_entry(item, managed_id) or _is_orphaned_entry(item, tagged):
            # The first occurrence keeps its position; any further copy of the
            # same entry -- tagged or stripped -- is a duplicate of the one
            # entry this installer owns and is dropped.
            if not placed:
                new_list.append(tagged)
                placed = True
            continue
        new_list.append(item)
    if not placed:
        new_list.append(tagged)
    if new_list == list(existing):
        return result, False, created
    hooks = result.setdefault("hooks", {})
    hooks[event] = new_list
    return result, True, created


def extract_hook_entry(settings: dict[str, Any], event: str, managed_id: str) -> dict[str, Any] | None:
    for item in _hook_event_list(settings, event):
        if is_managed_entry(item, managed_id):
            return item
    return None


def remove_hook_entry(
    settings: dict[str, Any],
    event: str,
    managed_id: str,
    created: dict[str, bool] | None = None,
) -> tuple[dict[str, Any], bool]:
    """Remove the managed hook entry, leaving every user-authored entry and
    container intact.

    ``created`` (as returned by :func:`merge_hook_entry`) lets the removal prune
    the ``hooks.<event>`` list and/or the ``hooks`` object when, and only when,
    the merge created them. Without it, an emptied container is left in place so
    a user-authored empty container is never deleted. With it, a full
    merge-then-remove round trip restores the file to its pre-merge shape --
    minus any stripped copy of the managed entry that the merge adopted, which
    belongs to this installer and leaves with the entry it duplicated.
    Returns ``(merged, changed)``.
    """
    created = created or {}
    result = json.loads(json.dumps(settings))
    hooks = result.get("hooks")
    if not isinstance(hooks, dict):
        return result, False
    event_entries = hooks.get(event)
    if not isinstance(event_entries, list):
        return result, False
    kept = [item for item in event_entries if not is_managed_entry(item, managed_id)]
    if len(kept) == len(event_entries):
        return result, False
    if kept:
        hooks[event] = kept
    elif created.get("event"):
        del hooks[event]
    else:
        hooks[event] = kept  # preserve a user-authored (now empty) event list
    if not hooks and created.get("hooks"):
        del result["hooks"]
    return result, True


@dataclass(frozen=True)
class OwnedStringsMerge:
    """What one merge of owned strings into a JSON array did.

    ``settings`` is the merged copy and ``changed`` says whether it differs from
    the input. ``entries`` holds one ownership entry per owned string, in the
    order asked for: ``value``; ``existed_before``, true when the string is the
    user's, because it was in the array before this installer would have added
    it or because the user wrote it back after removing it, so it is never
    removed; and ``user_removed``, true when the user has taken out a string the
    installer owned, so it is not added back. ``added`` and ``removed`` are the
    strings this merge wrote and took out, and ``created_containers`` names, as
    dotted paths, the objects and the array it had to create; together they let
    one run be undone without touching anything else. ``user_removed`` lists the
    owned strings left out, for the caller to report.
    """

    settings: dict[str, Any]
    changed: bool
    created_containers: list[str]
    entries: list[dict[str, Any]]
    added: list[str]
    removed: list[str]
    user_removed: list[str]


def json_array_at(settings: dict[str, Any], path: list[str]) -> list[Any] | None:
    """Return the array at a JSON path, or ``None`` when a key on it is missing.

    An intermediate value that is not an object, or a last value that is not an
    array, raises ``ValueError``: the strings in it cannot be told apart, so
    nothing in it may be edited.
    """
    if not path:
        raise ValueError("managed JSON array path must not be empty")
    current: dict[str, Any] = settings
    for depth, key in enumerate(path[:-1], start=1):
        if key not in current:
            return None
        child = current[key]
        if not isinstance(child, dict):
            raise ValueError(f"settings field `{'.'.join(path[:depth])}` must be an object when present")
        current = child
    if path[-1] not in current:
        return None
    array = current[path[-1]]
    if not isinstance(array, list):
        raise ValueError(f"settings field `{'.'.join(path)}` must be an array when present")
    return array


def _owned_string_list(strings: list[str]) -> list[str]:
    """Check that ``strings`` are strings, and drop repeats keeping the first."""
    if not isinstance(strings, list) or not all(isinstance(value, str) for value in strings):
        raise ValueError("owned strings must be a list of strings")
    return list(dict.fromkeys(strings))


def _array_creating_containers(settings: dict[str, Any], path: list[str]) -> tuple[list[Any], list[str]]:
    """Return the array at ``path``, creating what is missing, and what was created.

    The path must already have passed :func:`json_array_at`.
    """
    created: list[str] = []
    current: dict[str, Any] = settings
    for depth, key in enumerate(path[:-1], start=1):
        if key not in current:
            current[key] = {}
            created.append(".".join(path[:depth]))
        current = current[key]
    if path[-1] not in current:
        current[path[-1]] = []
        created.append(".".join(path))
    return current[path[-1]], created


def _remove_last_copy(array: list[Any], value: str) -> bool:
    for index in range(len(array) - 1, -1, -1):
        if array[index] == value:
            del array[index]
            return True
    return False


def merge_owned_strings(
    settings: dict[str, Any],
    path: list[str],
    strings: list[str],
    previous_entries: list[dict[str, Any]] | None = None,
) -> OwnedStringsMerge:
    """Add the owned strings missing from the array at ``path``, and only those.

    ``previous_entries`` are the entries the last merge into this array recorded
    (see :func:`owned_string_entries`). They are what tells this installer's
    strings from the user's: without them every owned string already present
    counts as the user's. A string that is already present is never added
    again; one the record marks as added or as already there, and that is now
    missing, was removed by the user and is reported instead of being put back;
    and a string the installer added that is no longer in ``strings`` is taken
    out, one copy, because nothing would own it any more. New strings go at the
    end, after every entry the array already holds, and nothing else in
    ``settings`` is moved or modified.
    """
    wanted = _owned_string_list(strings)
    wanted_set = set(wanted)
    result = json.loads(json.dumps(settings))
    array = json_array_at(result, path)
    present = list(array) if array is not None else []
    previous = {entry["value"]: entry for entry in previous_entries or []}
    entries: list[dict[str, Any]] = []
    added: list[str] = []
    user_removed: list[str] = []
    for value in wanted:
        before = previous.get(value)
        if value in present:
            # Still the installer's only if the record says it added the string
            # and the user has not removed it since; a string the user removed
            # and then wrote back is theirs now.
            owned = before is not None and not before["existed_before"] and not before["user_removed"]
            entries.append({"value": value, "existed_before": not owned, "user_removed": False})
        elif before is not None:
            entries.append({"value": value, "existed_before": before["existed_before"], "user_removed": True})
            user_removed.append(value)
        else:
            entries.append({"value": value, "existed_before": False, "user_removed": False})
            added.append(value)
    removed = [
        value
        for value, entry in previous.items()
        if value not in wanted_set
        and not entry["existed_before"]
        and not entry["user_removed"]
        and value in present
    ]
    if not added and not removed:
        return OwnedStringsMerge(result, False, [], entries, [], [], user_removed)
    target, created = _array_creating_containers(result, path)
    for value in removed:
        _remove_last_copy(target, value)
    target.extend(added)
    return OwnedStringsMerge(result, True, created, entries, added, removed, user_removed)


def remove_owned_strings(
    settings: dict[str, Any],
    path: list[str],
    strings: list[str],
    created_containers: list[str] | None = None,
) -> tuple[dict[str, Any], bool]:
    """Remove one copy of each of ``strings`` from the array at ``path``.

    Pass only strings this installer added (see :func:`owned_strings_to_remove`):
    an array entry carries no owner, so whatever is passed is removed. The copy
    removed is the last one, because the merge only ever appends. With
    ``created_containers`` (from :func:`merge_owned_strings`), the array and
    then each object above it go when the merge created them and they are now
    empty; a container the user wrote stays, empty or not.
    Returns ``(merged, changed)``.
    """
    result = json.loads(json.dumps(settings))
    array = json_array_at(result, path)
    if array is None:
        return result, False
    changed = False
    for value in _owned_string_list(strings):
        changed = _remove_last_copy(array, value) or changed
    if not changed:
        return result, False
    created = set(created_containers or [])
    for depth in range(len(path), 0, -1):
        if ".".join(path[:depth]) not in created:
            continue
        parent: Any = result
        for key in path[: depth - 1]:
            parent = parent.get(key) if isinstance(parent, dict) else None
        if isinstance(parent, dict) and parent.get(path[depth - 1]) in ({}, []):
            del parent[path[depth - 1]]
    return result, True


def owned_strings_to_remove(
    settings: dict[str, Any],
    path: list[str],
    entries: list[dict[str, Any]],
) -> list[str]:
    """Return the strings an uninstall takes out: the ones this installer added.

    A string that existed before install is the user's and is never returned,
    and neither is one the user has removed, even if an identical string is in
    the array again.
    """
    array = json_array_at(settings, path)
    if array is None:
        return []
    return [
        entry["value"]
        for entry in entries
        if not entry["existed_before"] and not entry["user_removed"] and entry["value"] in array
    ]


def user_removed_strings(
    settings: dict[str, Any],
    path: list[str],
    entries: list[dict[str, Any]],
) -> list[str]:
    """Return the owned strings in ``entries`` that the array no longer holds.

    That is every string a record already marks as removed by the user, and
    every other one that has gone from the array since the record was written.
    """
    array = json_array_at(settings, path)
    present = array if array is not None else []
    return [entry["value"] for entry in entries if entry["user_removed"] or entry["value"] not in present]


def user_removed_notice(strings: list[str]) -> str:
    """Say which owned strings were left out because the user had removed them."""
    return f"the user removed these owned strings, so they were not added back: {json.dumps(strings)}"


def owned_string_entries(record: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the per-string ownership entries of one state record, checked.

    Each entry records the file, the JSON path of the array, the exact string,
    whether it existed before install, and whether the user has removed it. The
    record's own ``artifact`` stays the path every operation uses; the entry's
    copy describes it. An entry that is malformed, repeats a string or names
    another array than its record is refused, because removing a string on the
    word of a damaged record could take out one the user wrote.
    """
    entries = record.get("owned_strings")
    setting_path = record.get("setting_path")
    if (
        not isinstance(entries, list)
        or not isinstance(setting_path, list)
        or not setting_path
        or not all(isinstance(key, str) for key in setting_path)
    ):
        raise ValueError("installer state record does not hold owned strings with their JSON path")
    seen: set[str] = set()
    checked: list[dict[str, Any]] = []
    for entry in entries:
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("file"), str)
            or entry.get("json_path") != setting_path
            or not isinstance(entry.get("value"), str)
            or entry["value"] in seen
            or not all(isinstance(entry.get(flag), bool) for flag in OWNED_STRING_FLAGS)
        ):
            raise ValueError("installer state record has a malformed owned-string entry")
        seen.add(entry["value"])
        checked.append(dict(entry))
    return checked
