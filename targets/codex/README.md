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

## Scope-consent ask rules

When the `scope-consent` skill is installed, the installer writes
`~/.codex/rules/ai-agents-skills.rules`, a separate rules file it owns whole,
with one `prefix_rule(..., decision = "prompt")` line per shell command of the
skill's seven action groups; the `scope-consent-runtime` skill's `rules codex`
command prints the exact text. Codex asks before each matching command, also
inside the sandbox, and reads rules files when it starts. The file holds no
`match` or `not_match` examples: one failing example makes Codex fall back to
an empty policy, which drops your own rules too. Uninstall removes the file.

Rules cover shell commands only. `apply_patch` edits, reads, web search and MCP
tools never consult them, so the agent-configuration, task-file and
private-folder parts of the groups have no Codex rule; an MCP tool can be set to
prompt only in `config.toml`, which the installer does not edit. A rule matches
the argument list token by token, so `git -C . push`, or a command inside a
script with redirections, `$(...)` or variables, does not match. The e-mail,
Zotero and Calibre commands, written as their skills show them
(`launcher=...` then `"$launcher" ...`, or
`"${AAS_RUNTIME_ROOT:-...}/run_skill.sh" ...`), are such scripts, so their
rules do not fire; the `run_skill.sh` rules match only a runner called by its
absolute path. The installer rules ask before every
`python3 -m installer.ai_agents_skills` call, and before the installer's `make`
and `bootstrap.sh` targets that can write (install, uninstall, rollback,
provisioning, `antigravity-fixup` and the OpenClaw apply targets), dry runs
included. Unverified: whether
`make install ARGS="... --apply"` is split into plain words, and how a command
that starts with `~` is treated.
`approval_policy = never` and `--yolo` turn a prompt into a rejection,
`codex exec` declines it, an `auto_review` reviewer can answer it, and
`--ignore-rules` skips the file
(https://learn.chatgpt.com/docs/agent-configuration/rules.md, read 2026-12-05,
when Codex CLI 0.174.0 of 2026-12-04 was the newest release).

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
