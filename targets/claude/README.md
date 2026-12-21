# Claude Target

Generated Claude artifacts use canonical skill names. Legacy slash commands can
remain as aliases, but the installed skill folder and `SKILL.md` frontmatter
should use the canonical name.

In auto mode, Claude skill files are symlinked to canonical repo skill files
when the filesystem supports it. Claude personas are Markdown subagent files,
and entrypoint aliases are installed as command files.

The four-document writing set is routed through one managed block in
`~/.claude/CLAUDE.md`; policy text stays in the separate instruction documents.
An incomplete or modified set removes the managed router instead of installing
a negative fallback policy.

Zotero and Calibre integrations must not maintain separate path assumptions in
Claude commands or skills. They should call the shared profile-aware wrappers
and defer library authority decisions to the generated local-library profile.

## Autonomous loop enforcement

Claude is the one target with built-in interactive enforcement. When the
autonomous-research-loop runtime is installed, the installer merges one managed
`hooks.Stop` entry into `~/.claude/settings.json` (the `settings-hook-merge`
surface). The entry is tagged `_managedBy`/`_id`, is idempotent, and is removed
on uninstall; user-authored hooks are preserved. The hook is fail-open: set
`AUTOLOOP_DISABLE=1`, remove the loop's registry entry, or create a
`STOP_REQUESTED` sentinel in the loop directory to release a session. Headless
batch runs use `autoloop_driver.sh`, which sets `AUTOLOOP_DRIVER=1` so the
interactive hook stands down. See [Architecture](../../docs/architecture.md) for
the full stop policy and the honest per-target enforcement matrix.

## Writing gate

When the `writing-gate-runtime` skill is selected for install on Linux, macOS
or WSL, the installer merges three more managed entries into
`~/.claude/settings.json`, through the same `settings-hook-merge` surface; a
Windows target gets no hooks. Before a Write, Edit or MultiEdit call on a
scientific text file (every `.tex` file, and `.md` or `.txt` files in folders
such as `paper`, `drafts` or `reports`), the gate denies the write until the
agent has read `writing-style-settings.md`, and for `.tex` also
`math-manuscript-style.md`, in full in the same session, and names the files to
read. After the write it returns the mechanical findings to the agent. When the
context is compacted, the session reads the rules again. Subagents are tracked
separately. The gate is fail-open, even when its script cannot start; set
`AAS_WRITING_GATE=off` when starting
Claude to turn it off. See the `writing-gate-runtime` skill for the scope and
its limits.
