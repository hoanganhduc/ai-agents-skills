# Architecture

This page explains how the repository turns one canonical skill catalog into
agent-specific files for Codex, Claude, DeepSeek, GitHub Copilot, OpenCode,
Antigravity CLI, Grok, and Kimi Code.

The manifests are the source of truth:

- `manifest/skills.yaml` defines canonical skill names, descriptions,
  supported agents, dependencies, and aliases.
- `manifest/profiles.yaml` defines selectable skill bundles.
- `manifest/artifacts.yaml` defines optional templates, personas,
  instruction docs, entrypoints, and management notices.
- `manifest/runtime.yaml` defines portable runtime runners and runtime-backed
  skill files that may be copied into a local runtime root.
- `manifest/delegation.yaml` defines cross-provider delegation policy,
  research model requirements, active/reference providers, and nested worker
  limits. The `delegate-agent` CLI consumes this policy for parent-owned live
  external CLI dispatch after explicit opt-in and run-specific probes.
- `manifest/dependencies.yaml` and `manifest/system-dependencies.yaml` define
  logical tools and sanitized maintainer-system dependency observations.

The primary manifests are JSON-compatible YAML files loaded and validated by
`installer/ai_agents_skills/manifest.py`. The JSON Schemas under
`manifest/schema/openclaw/` are for the gated OpenClaw integration pipeline,
not the primary installer manifest format.

The installer resolves those manifests into per-agent target artifacts and
records ownership in the selected root's installer state file. Existing
unmanaged files are skipped by default.

Install flow:

1. Resolve selected skills and artifacts from `--skill`, `--skills`,
   `--profile`, `--artifact`, `--artifacts`, or `--artifact-profile`.
2. Detect available agent homes under the selected `--root`.
3. Resolve the requested install mode, then apply per-agent loader
   compatibility before linking, referencing, or copying canonical skill bodies
   into each supported target format.
4. Add managed instruction blocks only for skills or artifacts that are
   installed, adopted, migrated, updated, or already managed.
5. Add root-scoped `runtime-file` actions for selected runtime-backed skills
   according to `--runtime-profile` and `--runtime-root`.
6. Record hashes, source paths, install modes, and ownership metadata for
   verification, uninstall, and rollback.

Artifact classes:

| Artifact class | Current behavior |
|---|---|
| `skill-file` | Default `auto` mode links Claude skill files to canonical `SKILL.md`. Codex, CodeWhale, OpenCode, Antigravity, Grok, Kimi, and chatgpt-local-coder copy the full canonical skill body and support files by default; Codex uses copied regular files because symlinked discovery is not assumed and its install must remain self-contained. DeepSeek and Copilot resolve to reference adapters. CodeWhale writes directory-layout skills under `~/.codewhale/skills/<skill>/`; Antigravity writes flat global Markdown files under `~/.gemini/antigravity-cli/skills/<skill>.md` or the validated migrated `~/.gemini/config/skills/<skill>.md`; Grok, Kimi, and chatgpt-local-coder write their own directory-layout skill trees. Explicit modes remain target-gated: Copilot blocks symlink mode, and OpenClaw blocks symlink and reference modes. |
| `skill-support-file` | Symlinks canonical references, scripts, assets, templates, and agent notes when the effective skill install remains symlinked; copied in copy mode; skipped in reference mode. |
| `instruction-block` | Adds or updates a managed block in `AGENTS.md` or `CLAUDE.md` only when the matching skill artifact is installed, adopted, updated, or migrated. The `scope-consent` block holds the scope-and-consent contract word for word and is placed ahead of the other managed blocks. It is the only per-skill block written to Copilot's `~/.copilot/copilot-instructions.md` and, only when CodeWhale already loads that file, to CodeWhale's `~/.codewhale/AGENTS.md`. |
| `management-notice` | Optional top-level managed block explaining that this repo is the source and local agent homes are runtime targets. |
| `agent-persona` | Optional reviewer/persona files. Codex receives TOML custom agents, Claude, OpenCode, and Kimi receive Markdown subagents, Antigravity receives plugin-scoped Markdown agent definitions, Grok receives Claude-style Markdown subagents (name/description overlay; Claude tool-restriction frontmatter is not enforced on Grok), Copilot receives `.agent.md` custom-agent profiles, DeepSeek receives reference prompts, and chatgpt-local-coder receives Markdown files that are inert storage rather than registered subagents. |
| `template` | Optional research, report, specification, and task templates. |
| `instruction-doc` | Optional workflow reference documents installed outside skill folders. |
| `entrypoint-alias` | Optional quick-action aliases. Claude, OpenCode, and Grok receive command files; Antigravity receives flat global Markdown skill aliases; Codex, DeepSeek, and chatgpt-local-coder receive reference documents; Kimi has no commands-dir loader (skills are invoked as `/skill:<name>`). |
| `plugin` | Antigravity receives a managed `ai-agents-skills` plugin marker and payload directory when Antigravity artifacts are installed. |
| `mcp-config` | Antigravity receives a no-op plugin-scoped `mcp_config.json` scaffold with an empty `mcpServers` map. |
| `hook-config` | Antigravity receives a no-op plugin-scoped `hooks.json` scaffold. |
| `settings-file` | Antigravity receives a sparse no-op `settings.json` scaffold in its global CLI home, except where the `scope-consent` ask strings own that file; a scaffold record an earlier install left there is then retired from the state, and the file is left as it is. |
| `settings-hook-merge` | When the autonomous-research-loop runtime is installed for Claude, one managed `hooks.Stop` entry (tagged `_managedBy`/`_id`) is idempotently merged into `~/.claude/settings.json` and removed on uninstall; user-authored hooks are preserved. When the writing-gate runtime is selected for Claude on Linux, macOS or WSL, three more managed entries are merged the same way: `hooks.PreToolUse` for `Write|Edit|MultiEdit`, `hooks.PostToolUse` for `Read|Write|Edit|MultiEdit` and `hooks.SessionStart` for `compact`. |
| `settings-list-merge` | When `scope-consent` is installed for Claude or Antigravity, the ask rules that the `scope-consent-runtime` runtime renders are added as owned strings to `permissions.ask` in `~/.claude/settings.json` or `~/.gemini/antigravity-cli/settings.json`, after the user's own. The state records each string with its file, its JSON path and whether it was there before install. Re-apply does not add back an owned string the user removed and reports it; uninstall and rollback remove only strings the installer added and only containers the merge created. |
| `native-hook-file` | When the autonomous-research-loop runtime is installed for Grok, the autoloop `Stop` hook installs as a discrete fully-owned `~/.grok/hooks/ai-agents-skills-autoloop.json`; `~/.grok/settings.json` is never written because Grok does not read it for hooks. |
| `native-rules-file` | When `scope-consent` is installed for Codex, its ask rules install as a discrete fully-owned `~/.codex/rules/ai-agents-skills.rules` of `prefix_rule(..., decision = "prompt")` lines for shell commands, which uninstall removes. |
| `settings-compat-merge` | When a Grok surface is installed, a managed `[compat.claude]` block (skills/agents/rules/hooks = false) is idempotently merged into `~/.grok/config.toml` so the native install presents a single self-contained view; the block is removed on uninstall and user-authored TOML is preserved. When `scope-consent` is installed, the same mechanism merges a managed `[permission]` ask block into `~/.grok/config.toml`, skipped with the reason when the user already has a `[permission]` table, and a managed `[[rules]]` block into `~/.codewhale/permissions.toml`; a scope-consent block edited by hand since install is left as it is, with the reason. |
| `settings-value-merge` | Manages one dotted JSON setting while preserving unrelated user configuration. The ChatGPT Local Coder target uses it for `skills.scanHostOnly=true`; uninstall restores the original scalar or removes only containers created by the installer. |
| `runtime-file` | Root-scoped copied runtime runners and skill helper files. Runtime files are never installed as per-agent skills and are verified by transformed source hash, newline policy, mode, and secret scan. |
| `command` | Reserved optional target class for direct command wrappers. |
| `tool-shim` | Reserved optional target class for DeepSeek or runtime helper tools. |

Target rendering is intentionally adapter-heavy where native behavior has not
been proven. Codex personas are TOML custom-agent files, Claude, OpenCode, and
Kimi personas are Markdown subagents, Antigravity personas are plugin-scoped
Markdown agent definitions, Grok personas are Claude-style Markdown subagents
(name/description overlay only), Copilot personas are `.agent.md` custom-agent
profiles, and DeepSeek personas are reference prompts. Claude, OpenCode, and
Grok entrypoint aliases are command files, Antigravity entrypoint aliases are
flat global Markdown skill aliases, Codex, DeepSeek, and chatgpt-local-coder
entrypoint aliases are reference documents under `instructions/entrypoints`, and
Kimi does not install command-file entrypoint aliases.

Copilot is included in default target detection when `~/.copilot` exists.
Existing repository-level `.github/*` files do not activate the personal
Copilot target. The installer currently writes personal Copilot skill adapters
to `~/.copilot/skills/<skill>/SKILL.md` and optional personal custom-agent
profiles to `~/.copilot/agents/*.agent.md`. It also writes one managed block,
the `scope-consent` contract, to `~/.copilot/copilot-instructions.md`, which
Copilot CLI loads as personal instructions in every session; no other
instruction block goes there. Repository Copilot surfaces such as
`.github/skills`, `.github/agents`,
`.github/copilot-instructions.md`, and `.github/instructions/**/*.instructions.md`
are reported in precheck metadata but are not written by the home-root
installer path.

OpenCode is included in default target detection when `~/.config/opencode`
exists. The installer writes user-global OpenCode skills, rules, agents,
commands, templates, and instruction docs under `~/.config/opencode`. Project
`.opencode/` directories remain project-local and do not activate the global
install target.

Antigravity is included in default target detection when
`~/.gemini/antigravity-cli` exists. The installer writes flat global Markdown
skills under `~/.gemini/antigravity-cli/skills/`, managed global context blocks
under `~/.gemini/GEMINI.md`, and the managed `ai-agents-skills` plugin payload
under `~/.gemini/antigravity-cli/plugins/ai-agents-skills/`. On a vendor-migrated
home, the validated skill and plugin roots are `~/.gemini/config/skills/` and
`~/.gemini/config/plugins/ai-agents-skills/`. The settings scaffold remains
`~/.gemini/antigravity-cli/settings.json` in either layout. Project-local
`.agents/` directories remain project/workspace-local and do not activate the
global Antigravity target.

Grok is included in default target detection when `~/.grok` exists. The
installer copies directory-layout `SKILL.md` files under `~/.grok/skills/`,
managed instruction blocks into `~/.grok/AGENTS.md` (there is no `GROK.md`),
subagents into `~/.grok/agents/`, commands into `~/.grok/commands/`, and
instruction docs into `~/.grok/rules/`. The optional autoloop hook installs as a
discrete `~/.grok/hooks/ai-agents-skills-autoloop.json`, and a managed
`[compat.claude]` block is merged into `~/.grok/config.toml` so the native
install presents a single self-contained view. Because Grok's `[compat.claude]`
ride-along is default-on, installing both Claude and Grok would otherwise
double-load every managed surface from both homes. `GROK_HOME`-relocated
installs are unsupported: unset `GROK_HOME` before installing.

Kimi Code is included in default target detection when `~/.kimi-code` exists.
The installer copies directory-layout `SKILL.md` files under
`~/.kimi-code/skills/`, managed instruction blocks into `~/.kimi-code/AGENTS.md`,
personas into `~/.kimi-code/agents/`, and inert templates/tools/instructions
support storage. Copy mode is the default. The installer does not rewrite
`config.toml` (hooks stay manual). Unattended ARL force-continue uses
`drive --provider kimi`. Host-owned ARL panel phases use `drive --panel
on|auto|off` so multi-agent advice/review stays outside the primary sandbox.
`KIMI_CODE_HOME`-relocated installs are unsupported: unset `KIMI_CODE_HOME`
before installing. See `targets/kimi/README.md`.

Codex user-level skills target `~/.codex/skills` in this setup. The optional
`.agents/skills` layout is treated as a compatibility or workspace target when
detected, not as the default global Codex target.

Scope-consent ask rules: when the `scope-consent` skill is installed for a
target, the installer also writes host ask rules for the skill's seven action
groups, as the runtime of the `scope-consent-runtime` skill renders them. The
installer reads that runtime from this repository, so the rules depend only on
`scope-consent` being installed. Claude and Antigravity get
owned `permissions.ask` strings in `~/.claude/settings.json` and
`~/.gemini/antigravity-cli/settings.json`, Codex a fully owned
`~/.codex/rules/ai-agents-skills.rules`, Grok a managed `[permission]` block in
`~/.grok/config.toml`, and CodeWhale a managed `[[rules]]` block in
`~/.codewhale/permissions.toml`. Kimi's `config.toml` and OpenCode's
`opencode.json` can hold secrets and are not written; the runtime's `snippet`
command prints a snippet to paste instead. Copilot gets no rules in this
version. The rule strings are chosen by ai-agents-skills. No rule covers the
`remote-bridge` send command, so the `agent-group-discuss` and loop
notifications continue unchanged, and a chat message the agent decides to send
on its own is covered by the contract text only, with no host prompt. Each
host's documentation says the host asks before a matching action; that was not
tested on installed versions. A host matches a command as it is written, and
path rules cover only the host's own file tools, so the rules are not a
security boundary. Private folders and switched-off groups come only from the
user's local list,
`~/.local/share/ai-agents-skills/scope-consent/local.json` (under
`XDG_DATA_HOME`, or `%LOCALAPPDATA%` on Windows, when that is set to a folder
inside the home folder), which nothing in this repository fills in.
`canonical/skills/scope-consent/SKILL.md` says what each host enforces and what
is unverified, and `canonical/skills/scope-consent-runtime/SKILL.md` shows the
runtime commands.

Portable runtime runners accept workspace-relative skill commands only. They
set runtime-specific environment variables such as `AAS_RUNTIME_ROOT`,
`AAS_RUNTIME_WORKSPACE`, and `AAS_SECRETS_FILE`. OpenCode, Antigravity, and
other non-Codex targets use the neutral shared `ai-agents-skills` runtime root
unless a runtime root is supplied explicitly. Absolute paths and `..` traversal
are rejected by the runtime wrappers.

Autonomous loop enforcement:

When an autonomous loop runs, stop-condition enforcement is built in rather than
hand-wired per project. One stop policy governs it: user requirements override
everything; otherwise the loop stops only when the required iteration count is
reached, credit or a spend cap is exhausted, the stated goal is fully resolved
(agents may run an optional machine-checkable `success_check` command and record
proof/success evidence; the `done` arbiter does **not** execute that command
itself), or the user asks to stop. Nothing else is a valid stop. The policy
ships as the `autonomous-loop-enforcement` instruction rule, and a single
runtime arbiter (`done`) derives the verdict both enforcement paths consult.

- Interactive (Claude): a managed `hooks.Stop` entry is merged into
  `~/.claude/settings.json` (the `settings-hook-merge` surface). The entry invokes
  the runtime's cross-platform `hook-check` subcommand directly
  (`python3|python "<runtime>" hook-check`; no shell wrapper), so it behaves
  identically on Windows, macOS, and Linux. It reads the hook JSON on stdin and
  resolves the project root from `CLAUDE_PROJECT_DIR`, and is fail-open: any error,
  timeout, missing runtime, the `stop_hook_active` re-entrancy payload, or a kill
  switch (`AUTOLOOP_DISABLE`, removing the registry entry, or a `STOP_REQUESTED`
  sentinel) allows turn-end. It blocks turn-end only when the arbiter reports an
  active, unfinished loop for that root.
- Headless (driver): the runtime's cross-platform `drive` subcommand runs one
  agent iteration per loop (the POSIX `autoloop_driver.sh` is now a thin shim that
  delegates to it), exports `AUTOLOOP_DRIVER=1` so the interactive hook stands
  down, enforces a per-iteration timeout, and stops on the arbiter's verdict or
  after repeated iteration failures. It fails safe: if it cannot determine state,
  it stops rather than running unbounded. Optional **host-owned multi-agent
  panel** phases (`drive --panel on|auto|off`, or loop `panel.json`) run
  top-level provider CLIs for target advice and result review **outside** the
  primary agent sandbox; the primary stays single-path math/research only. See
  `docs/multi-agent-examples.md` and the ARL runtime skill.

Per-target enforcement is honest, not uniform: Claude supports both the Stop
hook and the driver; Codex and OpenCode are driver-only because the installer
writes no Stop hook for them, although Codex documents its own hooks (in
`hooks.json` or inline under `[hooks]` in `config.toml`); targets without a
headless agent run are documented as unsupported for built-in enforcement.

Safety boundary:

- auth files, API keys, provider config, session logs, downloaded libraries,
  and local runtime state are not managed by this repo
- runtime configs, databases, caches, downloaded documents, symlinks, and
  persistence-oriented scripts are denied by runtime inventory and source gates
- unmanaged user files are skipped unless `--adopt`, `--backup-replace`, or
  `--migrate` is selected explicitly
- uninstall and rollback require confirmation when applied and affect only
  recorded managed artifact paths and managed marker blocks

Related pages: [Installation](installation.md), [Agent Locations](agent-locations.md),
[Verification](verification.md), [Uninstall And Rollback](uninstall-rollback.md).
