"""Read-only comparison and explicitly authorized publication of reviewed checkpoints."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.parse import urlsplit

from publication_scan import scan_public_text
from state_transaction import commit_transaction, iteration_ledger_paths


def validate_policy(url: str, branch: str | None) -> None:
    parts = urlsplit(url)
    local = parts.scheme == "file" and not parts.netloc and parts.path.startswith("/")
    remote = parts.scheme == "https" and parts.hostname and not parts.username and not parts.password
    if (not (local or remote) or parts.query or parts.fragment or "@" in url or
            not re.fullmatch(r"[a-zA-Z0-9._:/~+-]+", url)):
        raise ValueError("use a pinned HTTPS or absolute file URL without credentials")
    if branch is not None and not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9._/-]*", branch):
        raise ValueError("invalid publication branch")


def _git(root: Path, *args: str, data: bytes | None = None, index: Path | None = None) -> str:
    env = {k: os.environ[k] for k in ("HOME", "USER", "LOGNAME") if k in os.environ}
    env.update(PATH="/usr/bin:/bin", GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1")
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    try:
        return subprocess.check_output(
            ["/usr/bin/git", "--no-optional-locks", *args], cwd=root, env=env,
            input=data, stderr=subprocess.PIPE, timeout=90).decode().rstrip("\n")
    except (OSError, UnicodeError, subprocess.SubprocessError):
        raise RuntimeError("reviewed Git operation failed") from None


def _check(root: Path, url: str, branch: str | None = None) -> str:
    validate_policy(url, branch)
    current = _git(root, "symbolic-ref", "-q", "--short", "HEAD")
    if (_git(root, "rev-parse", "--show-toplevel") != str(root)
            or (branch is not None and current != branch)
            or _git(root, "remote", "get-url", "--all", "origin") != url
            or (branch is not None and _git(root, "remote", "get-url", "--push", "--all", "origin") != url)):
        raise ValueError("unexpected project root, branch or origin")
    return current


def _heads(root: Path, url: str, branch: str | None = None) -> dict[str, str]:
    current = _check(root, url, branch)
    heads = {}
    for line in _git(root, "ls-remote", "--heads", "origin").splitlines():
        sha, ref = line.split("\t")
        if not re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", sha) or not ref.startswith("refs/heads/"):
            raise ValueError("invalid Git head")
        heads[ref.removeprefix("refs/heads/")] = sha
    if current not in heads:
        raise ValueError("the current branch must already exist on origin")
    return heads


def snapshot(root: Path, url: str) -> dict[str, str]:
    """Fetch objects by id without merging, checking out or creating branches."""
    try:
        heads = _heads(root, url)
        del heads[_check(root, url)]
        if heads:
            _git(root, "fetch", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules",
                 "--no-auto-maintenance", "origin", *sorted(set(heads.values())))
        return heads
    except (RuntimeError, ValueError, KeyError):
        return {"error": "incomplete analysis"}


def covered(root: Path, url: str, heads: dict[str, str], argument: str) -> bool:
    """Check citations only. Assessing usefulness is the reviewer's responsibility."""
    if "incomplete analysis" in argument.lower() or heads.get("error") == "incomplete analysis":
        return False
    try:
        latest = _heads(root, url)
        del latest[_check(root, url)]
        if latest != heads:
            return False
        missing = set(heads.values())
        for line in argument.splitlines():
            if not line.startswith("- "):
                continue
            fields = [part.strip().strip("`") for part in line[2:].split("|", 2)]
            if len(fields) != 3 or not all(fields):
                continue
            prefix, path, _ = fields
            hits = [sha for sha in missing if prefix in (sha[:12], sha)]
            if len(hits) == 1 and _git(root, "cat-file", "-t", f"{hits[0]}:{path}") == "blob":
                missing.remove(hits[0])
        return not missing
    except (ValueError, KeyError, RuntimeError):
        return False


def binding(url: str, branch: str, n: int, files: dict[str, bytes]) -> str:
    """Bind the host's approval to one destination, iteration and set of bytes."""
    digests = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
    packet = json.dumps([url, branch, n, digests], sort_keys=True).encode()
    return "reviewed-git-" + hashlib.sha256(packet).hexdigest()


def publish(root: Path, url: str, branch: str, n: int, files: dict[str, bytes]) -> str:
    required = {"argument.md", "review.json"}
    if not required <= set(files) <= required | {"branches.json"}:
        raise ValueError("unexpected publication files")
    ref = "refs/heads/" + branch
    base = _heads(root, url, branch)[branch]
    head = _git(root, "rev-parse", "HEAD")
    if head != base and _git(root, "show", "-s", "--format=%P", head) != base:
        raise ValueError("divergent local history")
    prefix = f"research-loop/iterations/iter{n:04d}"
    title = f"Record reviewed iteration {n}"
    # A temporary index cannot capture the user's staged changes or drafts.
    with tempfile.TemporaryDirectory() as tmp:
        index = Path(tmp) / "index"
        _git(root, "read-tree", base, index=index)
        for name, data in sorted(files.items()):
            oid = _git(root, "hash-object", "-w", "--stdin", data=data)
            _git(root, "update-index", "--add", "--cacheinfo", f"100644,{oid},{prefix}/{name}", index=index)
        tree = _git(root, "write-tree", index=index)
    if tree == _git(root, "rev-parse", base + "^{tree}"):
        return base
    if _git(root, "ls-tree", base, "--", prefix):
        raise ValueError("refusing to overwrite an existing checkpoint")
    changes = _git(root, "diff", "--no-renames", "--name-only", base, tree, "--")
    if set(changes.splitlines()) != {f"{prefix}/{name}" for name in files}:
        raise ValueError("unexpected publication scope")
    if head == base:
        if (_git(root, "diff", "--cached", "--name-only") or os.path.lexists(root / prefix)
                or _git(root, "rev-parse", "HEAD") != base):
            raise ValueError("pending edits or concurrent checkout")
        tip = _git(root, "commit-tree", tree, "-p", base, "-m", title)
        _check(root, url, branch)
        _git(root, "merge", "--ff-only", "--no-autostash", "--no-stat", "--no-edit", tip)
    else:
        if (_git(root, "show", "-s", "--format=%s", head) != title or
                _git(root, "rev-parse", head + "^{tree}") != tree):
            raise ValueError("unrelated unpublished commit")
        tip = head
    # Compare-and-swap only a verified direct child. The lease also rejects
    # deletion of the destination between inspection and transport.
    if (_git(root, "show", "-s", "--format=%P", tip) != base
            or _git(root, "rev-parse", "HEAD") != tip or _heads(root, url, branch)[branch] != base):
        raise ValueError("publication parent changed")
    _git(root, "-c", "remote.origin.mirror=false", "push", "--no-follow-tags",
         "--recurse-submodules=no", f"--force-with-lease={ref}:{base}", "origin", f"{tip}:{ref}")
    if _heads(root, url, branch)[branch] != tip:
        raise RuntimeError("publication not confirmed")
    return tip


def pending(run: Path, root: Path, url: str, branch: str) -> None:
    """Retry authorized rows in order. Never repurpose a draft for another origin."""
    for path in iteration_ledger_paths(run):
        for line in scan_public_text(path, ledger=True).splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            ids = row.get("evidence_checked", {}).get("source_ids", [])
            if not any(item.startswith("reviewed-git-") for item in ids):
                continue
            n = row["iteration"]
            folder = run / f"reviewed/iter{n:04d}"
            if (folder / "published").exists():
                continue
            names = ["argument.md", "review.json"]
            if (folder / "branches.json").exists():
                names.append("branches.json")
            files = {name: scan_public_text(folder / name) for name in names}
            if binding(url, branch, n, files) not in ids:
                raise ValueError("publication content or destination changed")
            tip = publish(root, url, branch, n, files)
            commit_transaction(folder, text_files={"published": tip + "\n"},
                               expected_absent=["published"])
