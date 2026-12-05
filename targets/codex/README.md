# Codex Target

Generated Codex artifacts use canonical skill names and the Codex-compatible
`SKILL.md` directory layout. User-level skills target `~/.codex/skills` in this
setup. `.agents/skills` is treated as an optional workspace or compatibility
location when it is explicitly detected or requested.

In auto mode, Codex skill files and their support files are copied by default.
Current Codex discovery loads regular user `SKILL.md` files but does not
reliably discover file-symlinked user `SKILL.md` files, and copied skill trees
remain usable without the source checkout. Explicit reference mode remains
available. Codex personas are TOML custom-agent files, and entrypoint aliases
are installed as reference documents under `instructions/entrypoints` rather
than native slash commands.

When the writing instruction set is selected, the installer keeps one short
`writing-instructions` block in `~/.codex/AGENTS.md`. The block is active only
while all four target documents match their canonical hashes. Strict native
smoke uses `codex debug prompt-input` and never records the prompt text.

Zotero and Calibre integrations must call the shared profile-aware runtime
commands. Codex target files should not hardcode Zotero or Calibre library
paths; they should rely on the selected local-library profile manifest and the
shared safety gates.

## Autonomous loop enforcement

Codex has no interactive Stop-hook merge for autonomous loops: the installer
writes no Codex hook. Codex itself documents hooks, enabled by default, in
`~/.codex/hooks.json`, in a trusted project's `.codex/hooks.json`, or inline
under `[hooks]` in `config.toml` (https://learn.chatgpt.com/docs/hooks, page
undated, read 2026-12-04; stable since Codex CLI 0.124.0). A `Stop` hook can
block the end of a turn, and Codex then continues with the hook's reason as the
next prompt. A `PreToolUse` hook can deny a tool call but cannot ask the user
(`ask` is not supported yet). Codex skips a non-managed hook until the user
trusts it, and a failing hook does not block unless it sets `onFailure` to
`block` (Codex CLI 0.173.0, 2026-12-02, https://learn.chatgpt.com/docs/changelog).
Headless loops are enforced by the shared `autoloop_driver.sh`, which derives
"done" from the runtime and stops on the stop policy (loops, credit, goal
resolved, or user stop) or after repeated iteration failures. See the repo
[Architecture](../../docs/architecture.md) for the full per-target matrix.
