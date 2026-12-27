# Agent Locations

The default registry includes Codex, Claude, DeepSeek, CodeWhale, Copilot,
OpenCode, Antigravity, Grok, Kimi, OpenClaw, and chatgpt-local-coder. The installer
normally requires an existing eligible agent home; absent targets are skipped.
ChatGPT Local Coder is an exception: a detected runtime config directory or
(on a real-system root) `chatgpt-local-coder`/`clc` CLI can qualify the target
before `~/.chatgpt-local-coder` exists. An approved install may create that
artifact home. On real-system roots the artifact home alone is insufficient
without runtime evidence.

Use this page when checking where files will be installed or why one agent was
skipped. The paths below are target locations, not source locations. Canonical
source content stays in this repository under `canonical/` and `manifest/`.

| Agent | Home | Skill target | Instruction file |
|---|---|---|---|
| Codex | `~/.codex` | `~/.codex/skills/<skill>/` | `~/.codex/AGENTS.md` |
| Claude | `~/.claude` | `~/.claude/skills/<skill>/` | `~/.claude/CLAUDE.md` |
| DeepSeek | `~/.deepseek` | `~/.deepseek/skills/<skill>/` | `~/.deepseek/AGENTS.md` |
| CodeWhale | `~/.codewhale` | `~/.codewhale/skills/<skill>/` | `~/.codewhale/AGENTS.md` when CodeWhale already loads it; of the per-skill blocks, only `scope-consent` |
| Copilot | `~/.copilot` | `~/.copilot/skills/<skill>/` | `~/.copilot/copilot-instructions.md`; only the `scope-consent` block |
| OpenCode | `~/.config/opencode` | `~/.config/opencode/skills/<skill>/` | `~/.config/opencode/AGENTS.md` |
| Antigravity | `~/.gemini/antigravity-cli` | `~/.gemini/antigravity-cli/skills/<skill>.md`, or `~/.gemini/config/skills/<skill>.md` after vendor migration | `~/.gemini/GEMINI.md` |
| Grok | `~/.grok` | `~/.grok/skills/<skill>/` | `~/.grok/AGENTS.md` |
| Kimi | `~/.kimi-code` | `~/.kimi-code/skills/<skill>/` | `~/.kimi-code/AGENTS.md` |
| OpenClaw | `~/.openclaw` | `~/.openclaw/skills/<skill>/` | not modified |
| chatgpt-local-coder | `~/.chatgpt-local-coder` | `~/.chatgpt-local-coder/skills/<skill>/` | `~/.chatgpt-local-coder/AGENTS.md` |

**Source of truth vs install products.** Reusable skill and runtime logic is
edited under `canonical/` (and installed into
`~/.local/share/ai-agents-skills/runtime/`). Agent skill homes and OpenClaw
workspace trees are install products. Do not invent durable skill behavior only
under `~/.openclaw`.

**OpenClaw dual-route `/aas` adapter (workspace, not managed skill install).**
Messages that start with `/aas` may be routed to remote-bridge from a legacy
OpenClaw workspace adapter. Canonical source lives under
`canonical/runtime/skills/remote-bridge/`, but publisher use is blocked until
its destination boundary is hardened. Host and workspace
secrets/state remain independently owned: normal host and adapter commands do
not synchronize them. The runtime carries only inert no-write stubs under the
legacy sync/publisher filenames. Replacing older managed runtime copies requires
an explicitly reviewed backup-and-replace upgrade with preserved recovery data;
default installation does not overwrite divergent copies, and the blocked
publisher cannot replace or clean up existing workspace copies. See
`targets/openclaw/README.md` and
`canonical/runtime/skills/remote-bridge/publish_openclaw_adapter.py`.

Optional or compatibility skill locations:

| Agent | Optional location | Meaning |
|---|---|---|
| Codex | `~/.agents/skills` | Optional workspace/local target where supported; not the default global target. |
| DeepSeek | `~/.agents/skills`, `./skills` | Workspace-local locations that may shadow global DeepSeek skills. |
| CodeWhale | `~/.agents/skills`, compatible harness roots | Read-only compatibility roots; the installer enables CodeWhale-only discovery so `~/.codewhale/skills` remains authoritative. |
| Copilot | `~/.agents/skills` | Compatibility location reported but not used as the primary target. |
| OpenCode | `~/.claude/skills`, `~/.agents/skills` | Compatibility locations reported but not used as the primary write target. |
| Antigravity | `.agents/skills`, `~/.gemini/skills` | Workspace and Gemini compatibility locations reported but not used as the global write target. |
| Grok | `~/.claude/skills`, `~/.agents/skills` | Compatibility locations reported but not used as the primary write target. |
| Kimi | none additional | Primary write target is only `~/.kimi-code`. |
| chatgpt-local-coder | `~/.agents/skills` | Compatibility location reported but not used as the primary write target. The host also discovers `~/.claude/skills` and `~/.codex/skills` at runtime; only `~/.chatgpt-local-coder/skills` is written here. |

Optional artifact-class target directories:

| Agent | Personas | Templates | Commands | Tool shims |
|---|---|---|---|---|
| Codex | `~/.codex/agents` | `~/.codex/templates` | `~/.codex/commands` | `~/.codex/tools` |
| Claude | `~/.claude/agents` | `~/.claude/templates` | `~/.claude/commands` | `~/.claude/tools` |
| DeepSeek | `~/.deepseek/agents` | `~/.deepseek/templates` | `~/.deepseek/commands` | `~/.deepseek/tools` |
| CodeWhale | `~/.codewhale/agents` | `~/.codewhale/templates` | not managed | `~/.codewhale/tools` |
| Copilot | `~/.copilot/agents` | not supported | not supported | not supported |
| OpenCode | `~/.config/opencode/agents` | `~/.config/opencode/templates` | `~/.config/opencode/commands` | `~/.config/opencode/tools` |
| Antigravity | `<plugin-root>/agents` | `<plugin-root>/templates` | `<skills-root>/<alias>.md` | `<plugin-root>/tools` |
| Grok | `~/.grok/agents` | `~/.grok/templates` | `~/.grok/commands` | `~/.grok/tools` |
| Kimi | `~/.kimi-code/agents` | `~/.kimi-code/templates` | not supported | `~/.kimi-code/tools` |
| OpenClaw | not supported | not supported | not supported | not supported |
| chatgpt-local-coder | `~/.chatgpt-local-coder/agents` | `~/.chatgpt-local-coder/templates` | `~/.chatgpt-local-coder/commands` | `~/.chatgpt-local-coder/tools` |

Rendered artifact behavior differs by agent:

| Artifact | Codex | Claude | DeepSeek | CodeWhale | Copilot | OpenCode | Antigravity | Grok | Kimi | OpenClaw | chatgpt-local-coder |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Skill file in auto mode | Copied regular file. | Symlink to canonical skill when supported. | Reference adapter by default. | Copied directory-layout `SKILL.md` plus support files. | Reference adapter in `~/.copilot/skills`. | Copied native `SKILL.md` plus support files. | Copied flat Markdown skill file in `~/.gemini/antigravity-cli/skills`. | Copied directory-layout `SKILL.md` plus support files in `~/.grok/skills`. | Copied directory-layout `SKILL.md` plus support files in `~/.kimi-code/skills`. | Copy-only in fake roots for eligible `SKILL.md` files. | Copied directory-layout `SKILL.md` plus support files in `~/.chatgpt-local-coder/skills`. |
| Persona | TOML custom-agent file. | Markdown subagent file. | Reference prompt. | Not claimed as a registered surface. | `.agent.md` custom-agent profile. | Markdown subagent file. | Plugin-scoped Markdown agent definition. | Markdown subagent file (name/description overlay). | Markdown subagent file (`name`/`description` frontmatter). | Not supported. | Markdown file in `~/.chatgpt-local-coder/agents`; inert storage, not a registered subagent. |
| Entrypoint alias | Reference doc under `instructions/entrypoints`. | Command file. | Reference doc under `instructions/entrypoints`. | Not managed. | Not supported by this installer target. | Command file. | Flat Markdown global skill alias. | Command file in `~/.grok/commands`. | Not supported; skills use `/skill:<name>`. | Not supported. | Reference doc under `instructions/entrypoints`. |
| Management notice | Managed block in `AGENTS.md`. | Managed block in `CLAUDE.md`. | Managed block in `AGENTS.md`. | Not modified. | Not supported; `~/.copilot/copilot-instructions.md` receives only the `scope-consent` block. | Managed block in `AGENTS.md`. | Managed block in `~/.gemini/GEMINI.md`. | Managed block in `~/.grok/AGENTS.md`. | Managed block in `~/.kimi-code/AGENTS.md`. | Not supported; OpenClaw instruction files are not modified. | Managed block in `~/.chatgpt-local-coder/AGENTS.md`. |

Instruction docs target each agent's `instructions` or rules directory.
When any member of the four-document writing set is planned, the installer
evaluates the projected hashes of the complete set. Codex, Claude, DeepSeek,
OpenCode, Antigravity, Kimi, and chatgpt-local-coder receive one short managed
router in their global context only while all four target documents are exact.
Grok uses its native global `rules/` discovery instead of a duplicate router.
Selecting the complete set also refreshes only already-managed writing-policy
consumer skills and safely retires an unchanged installer-managed
`claim-preserving-writing.md`; absent or user-modified consumers are preserved.
Entrypoint aliases target Claude and OpenCode commands and Antigravity global
Markdown skill aliases, but Codex and DeepSeek receive reference docs under
`instructions/entrypoints` because equivalent slash-command loading is not
assumed.

Self-improvement records are workspace data, not agent-home source files.
`self-improving-agent` writes or reviews `.learnings/` entries in the current
workspace, then proposes canonical changes against this repository checkout.
The generated target files should be updated through `plan` and `install`
after the canonical repo change has been verified.

Copilot is included in default target detection when `~/.copilot` exists.
Existing repository-level Copilot files under `.github/` do not activate the
personal Copilot target. The installer reports repository Copilot surfaces in
precheck metadata, but the home-root install path writes only
`~/.copilot/skills`, optional `~/.copilot/agents` files, and the
`scope-consent` block in `~/.copilot/copilot-instructions.md`, which Copilot
CLI loads as personal instructions in every session.

OpenCode is included in default target detection when `~/.config/opencode`
exists. Project `.opencode/` directories are project-local and do not activate
the global OpenCode target. The installer writes global OpenCode skills, rules,
agents, commands, templates, instruction docs, and declared tool/plugin
artifacts under `~/.config/opencode`.

Antigravity is included in default target detection when
`~/.gemini/antigravity-cli` exists. Project `.agents/` directories are
workspace-local and do not activate the global Antigravity target. The
installer writes flat global Markdown skills, managed global context, and the
managed `ai-agents-skills` plugin payload under
`~/.gemini/antigravity-cli/plugins/ai-agents-skills`, including no-op MCP and
hook scaffolds. In the table, `<skills-root>` is the legacy
`~/.gemini/antigravity-cli/skills` or validated migrated `~/.gemini/config/skills`;
`<plugin-root>` is the legacy `~/.gemini/antigravity-cli/plugins/ai-agents-skills`
or migrated `~/.gemini/config/plugins/ai-agents-skills`. Vendor migration markers
and path validation select the layout; arbitrary compatibility links are not
followed. Settings remain at `~/.gemini/antigravity-cli/settings.json` in both
layouts.

Grok is included in default target detection when `~/.grok` exists. Project
`.agents/` directories are workspace-local and do not activate the global Grok
target. The installer copies directory-layout skills, subagents, commands, and
`rules/` instruction docs under `~/.grok`, writes managed instruction blocks
into `~/.grok/AGENTS.md`, and merges a managed `[compat.claude]` block into
`~/.grok/config.toml`. The optional autoloop `Stop` hook installs as a discrete
`~/.grok/hooks/ai-agents-skills-autoloop.json`; `~/.grok/settings.json` is never
written. Templates and tool shims copy to `~/.grok/templates` and `~/.grok/tools`
as inert support storage. `GROK_HOME`-relocated installs are unsupported.

Kimi Code is included in default target detection when `~/.kimi-code` exists.
The installer copies directory-layout skills under `~/.kimi-code/skills/`,
personas under `~/.kimi-code/agents/`, inert templates/tools/instructions
support storage, and managed instruction blocks into `~/.kimi-code/AGENTS.md`.
Copy mode is the default. The installer does not rewrite `config.toml` (hooks
remain manual). Unattended ARL force-continue uses `drive --provider kimi`.
Optional host-owned multi-agent panel phases use `drive --panel on|auto|off`
(top-level CLIs such as Claude, Codex, CodeWhale, and Kimi for advice/review;
the drive primary does not nest those panel calls). See
`docs/multi-agent-examples.md`. `KIMI_CODE_HOME`-relocated installs are
unsupported; unset that variable before real-system install. See
`targets/kimi/README.md`.

CodeWhale is a first-class target distinct from the legacy DeepSeek target.
The installer copies directory-layout skills into `~/.codewhale/skills/`, uses
the shared runtime root, and merges a managed `[skills]` block enabling
`scan_codewhale_only`. A top-level `skills_dir` in `~/.codewhale/config.toml`
can still point CodeWhale at another directory. The planner skips CodeWhale
skills in that case, and `verify` and `smoke` flag existing copies. The installer
leaves this setting alone. To use the managed skills, set `skills_dir` to
`"~/.codewhale/skills"` and check `skills.selected` in `codewhale doctor --json`.
On Python 3.10, checking an explicit directory requires `tomli`.

The installer keeps DeepSeek and CodeWhale separate. Before retiring
`~/.deepseek`, check the MCP config, memory paths, local skills and the
instruction sources in `codewhale doctor --context-json`. CodeWhale loads one global
`AGENTS.md`, the first of `~/.codewhale/AGENTS.md`, `~/.agents/AGENTS.md` and
`~/.deepseek/AGENTS.md` that loads, and skips a missing, empty or
whitespace-only file and a symlink, so making its own file load would hide the
other two. The installer therefore writes the `scope-consent` block, and no
other per-skill block, into `~/.codewhale/AGENTS.md` only when CodeWhale already
loads that file; otherwise the plan skips the block and gives that reason.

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

chatgpt-local-coder is included in default target detection when its dedicated
installer home exists in a fake-root fixture, or, on a real-system root, when
the config directory for the current platform exists (`%APPDATA%` on Windows,
Application Support on macOS, or XDG config on Linux) or its CLI is available
on PATH. A real-system artifact home alone is not runtime evidence. Runtime detection is intentionally
separate from `~/.chatgpt-local-coder`: that directory is the host's declared
`agentHomeDir` for ai-agents-skills artifacts and may be created by the first
managed install. It is the local MCP coding host published as the
`chatgpt-local-coder` npm package (`clc` for short), and it runs natively on
Windows, Linux, and macOS. The installer copies directory-layout skills under
`~/.chatgpt-local-coder/skills/`, writes managed instruction blocks into
`~/.chatgpt-local-coder/AGENTS.md`, and copies personas, templates, instruction
docs, entrypoint reference docs, and tool shims into the matching subdirectories.
Copy mode is the default because native Windows symlink creation is
privilege-gated. The installer merges `skills.scanHostOnly=true` into the host
config so `~/.chatgpt-local-coder/skills` is authoritative while shared and
explicit roots remain available as fallbacks. The host loads
`~/.chatgpt-local-coder/AGENTS.md` as its user-level memory file. Its
credentials live in the host config directory (`~/.config/chatgpt-local-coder`
by XDG default; `%APPDATA%` on Windows and `Library/Application Support` on
macOS), not in the agent home, so the installer never touches them.
The shared writing router includes chatgpt-local-coder's auto-loaded `AGENTS.md`.
It routes prose tasks to the full documents on demand instead of importing them
inline, which would exceed the host's default project-memory line limit and
truncate later overlays.

OpenClaw is included in default target detection when an eligible `.openclaw`
fake-root home exists, and remains fake-root-only before native target
evidence. `precheck --json --agents openclaw` still reports the `.openclaw`
home shape and current gates for targeted checks, but real `.openclaw` writes,
runtime-backed skills, support files, symlink/reference modes, and
instruction-file edits remain blocked until the OpenClaw install-target plan
requirements are met.

These optional artifact classes are intentionally not installed by default.
They require explicit artifact selection because commands, personas, hooks, and
tool shims can affect behavior more broadly than a normal skill directory.

Instruction files are modified through managed marker blocks only. Uninstall
and rollback remove only recorded managed blocks and managed files; surrounding
user text is outside installer ownership.
The optional `management-notice:repo-management` artifact is also a managed
block in the instruction file; it does not replace existing user instructions.

Related pages: [Architecture](architecture.md), [Installation](installation.md),
[Optional Artifacts](artifacts.md), [Verification](verification.md).
