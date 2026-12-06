# Grok Target

Grok (xAI's `grok` CLI) is a full install target for ai-agents-skills.

The installer writes Grok-native user-global surfaces under the fixed home
`~/.grok` (`%USERPROFILE%\.grok` on Windows):

- `~/.grok/skills/<skill>/SKILL.md` (plus copied `scripts/`, `references/`)
- `~/.grok/AGENTS.md` (managed instruction and management-notice blocks; there
  is no `GROK.md`)
- `~/.grok/agents/<name>.md` (subagents)
- `~/.grok/commands/<name>.md` (slash-command entry points)
- `~/.grok/rules/<name>.md` (instruction docs)
- `~/.grok/templates/`, `~/.grok/tools/` (inert support storage)
- `~/.grok/hooks/ai-agents-skills-autoloop.json` (optional autoloop tier)
- `~/.grok/config.toml` (managed `[compat.claude]` block, and a managed
  `[permission]` block when `scope-consent` is installed)

Install the Grok CLI first:

```bash
curl -fsSL https://x.ai/cli/install.sh | bash
```

```powershell
irm https://x.ai/cli/install.ps1 | iex
```

## Copy mode

Auto mode copies the full canonical `SKILL.md` body (directory layout,
matching `08-skills.md`) into `~/.grok/skills/<skill>/`. Copy keeps the install
self-contained and independent of the repository checkout and of the
`[compat.claude]` ride-along. Symlink loading is unverified for Grok and is
privilege-gated on Windows, so it is not used by default.

Grok does not use XDG base directories: everything lives under the fixed
`~/.grok` home, so no `XDG_CONFIG_HOME`/`XDG_DATA_HOME` relocation applies to
the native install.

## GROK_HOME is unsupported

`GROK_HOME` relocates the directory Grok reads at runtime (05-configuration.md).
Relocated installs are **unsupported**: an install into `~/.grok` while Grok
reads an overridden directory is invisible on every OS. **Unset `GROK_HOME`
before installing.** The native smoke pins `GROK_HOME` to the selected root so
it inspects the installed tree regardless of the developer's real `GROK_HOME`.

## `[compat.claude]` double-load caveat

Grok's `[compat.claude]` ride-along is default-on and scans `~/.claude/skills/`,
`~/.claude/` (`CLAUDE.md`), `~/.claude/rules/`, and `~/.claude/settings.json`.
When both `claude` and `grok` are installed, Grok loads managed skills from
**both** `~/.grok/skills/` and `~/.claude/skills/`, and managed instruction text
from **both** `~/.grok/AGENTS.md` and `~/.claude/CLAUDE.md`, duplicating every
managed slash command and instruction block.

To present a single self-contained view, the installer merges a managed block
into `~/.grok/config.toml`:

```toml
[compat.claude]
skills = false
agents = false
rules = false
hooks = false
```

The block is idempotent and is removed on uninstall; user-authored TOML in
`config.toml` is preserved.

## Scope-consent ask rules

When the `scope-consent` skill is installed, the installer merges a managed
`[permission]` block with an `ask` array into `~/.grok/config.toml`; the
`scope-consent-runtime` skill's `rules grok` command prints it. Commands use
`Bash(<command> *)`, and a command of several words also the plain prefix
`Bash(<command>)`, which matches the bare command too and also a longer word
such as `git commit-tree`. `Edit(...)` and `Read(...)` rules use absolute
paths, because Grok expands no `~`, and cover Grok's file tools only, not a
shell command that reads or writes the file. For a Windows target the installer
writes no rule that names a path under the home folder, because how Grok
matches a Windows path is unverified. When the file already has your own
`[permission]` table, `[[permission.rules]]` or `permission` keys, the block is
skipped with that reason, since a second `[permission]` table is a TOML error;
add the rules to your own table instead. Uninstall removes the block.

Keep rules of your own out of the managed block. A block edited by hand since
install is left as it is, with that reason, so it no longer follows new rule
sets, and uninstall removes the whole block, your lines included. To keep your
own Grok permission rules in `~/.grok/config.toml`, write your own
`[permission]` table and add the rules `rules grok` prints to it; the installer
then leaves the file alone. A project's `.grok/config.toml` is another place
for them.

Any deny beats any ask, and any ask beats any allow, across all files. Grok 1.x
also reads the Claude-format `permissions.ask` in `~/.claude/settings.json`
until its Claude-import marker is set, and there the `~/` and `//` path anchors
are literal text that matches nothing. In 1.x, always-approve modes skip ask
rules on non-shell tools. Unverified: which Grok line is installed, and how 2.x
treats ask rules in Auto and always-approve modes (the 1.x user guide in the
Grok source tree at 1.0.45 of 2026-09-29, and
https://docs.grok.com/build/features/permissions.md, undated, read 2026-12-05).

## Hooks

The optional autoloop `Stop` hook installs as a discrete, fully-owned native
hook file `~/.grok/hooks/ai-agents-skills-autoloop.json` with Grok's documented
shape (`{"hooks": {"Stop": [...]}}`, 10-hooks.md). Grok does **not** read
`~/.grok/settings.json` for hooks, so that file is never written. The hook is
only installed when the `autonomous-research-loop-runtime` is selected.

Whether a Grok `Stop` hook can block depends on the Grok line. The 1.x user
guide in the Grok source tree documents that it can: exit code 2, or
`"decision": "block"`, blocks the stop and sends the reason to the model for
another round, and after 8 continuations in one turn Grok ends the turn anyway
(https://raw.githubusercontent.com/xai-org/grok-build/d92c5b0b8582fda358de1f97446aa74af44a464f/crates/codegen/xai-grok-pager/docs/user-guide/10-hooks.md,
version 1.0.5 of 2026-08-19; the 1.0.45 tree of 2026-09-29 still says so). The
current Terminal UI hooks page (https://docs.grok.com/build/features/hooks.md,
undated and not tied to a CLI version, read 2026-12-04, when the newest Grok
Build release was 2.0.9 of 2026-12-03) names only `PreToolUse` and
`UserPromptSubmit` as events that gate what happens next and documents no way
for `Stop` to block. Runtime behavior on 2.x is unverified.

## Subagents

Subagents install as Claude-style `~/.grok/agents/<name>.md` files. They act as
name/description overlays only: Claude tool-restriction frontmatter is not
resolved to Grok tool ids and is not enforced on Grok.

## Instruction docs and support storage

Instruction docs copy to `~/.grok/rules/`. Grok 1.0.5 `inspect --json` confirms
that these files are loaded as global rules, so the writing bundle does not add
a duplicate router in `AGENTS.md`. Native smoke checks the four current writing
rules and rejects a still-loaded retired compatibility rule. This proves
version-scoped discovery, not model obedience. `~/.grok/templates/` and
`~/.grok/tools/` are
inert support storage referenced by skill relative paths; Grok does not load
them as surfaces.

## Native smoke

Native Grok smoke, when the `grok` CLI is available, runs `grok inspect --json`
in a `GROK_HOME`-pinned isolated environment and checks:

- managed skill file shape under `~/.grok/skills/`
- installed skills and at least one rendered persona appear in the inspect output

The smoke resolves a bare `grok` (never the `grok-remote` proxy) so it does not
bring up a network tunnel. Native Windows execution still requires a host-side
smoke pass before claiming real Windows loader/runtime verification.

Project-local `.agents/` directories do not activate the global Grok target by
themselves.

## Delegation

Grok is also a cross-agent delegation provider. Live dispatch is CLI-based
through `grok --prompt-file /dev/stdin`. With a resolved model, automatic
selection first runs bare `grok models` and accepts only an exact anchored
available-model row (`* <model>` with an optional `(default)` suffix). Exact
membership selects bare Grok and pins `--model`; on POSIX, model probes, remote
readiness checks, and actual Grok children use umask `0077` so any Grok-created
cache stays private. Missing, failed, timed-out, or
non-matching membership permits the `grok-remote` fallback tier. Without a
resolved model, automatic selection uses bare Grok only and does not authorize
the proxy. Generic provider prechecks are bare-only and never version-probe an
automatically discovered proxy. The parent dispatcher sets no multi-session
environment override and adds no route flags. Explicit `AAS_GROK` and
`AAS_GROK_DISPATCH_COMMAND`
overrides remain authoritative and are not silently replaced. A selected proxy
relies on its active managed profile; concurrent proxy participants must use
the same ready profile and concrete model/release identities. The dispatcher
checks `grok-remote doctor --json`, accepts only an exact
`grok-remote.profile-status.v1` result in `ready` or `degraded` state, and
requires its `model_id` to match the resolved model. Invalid or non-ready
results fail closed, and private topology is not recorded. The dispatcher first
requires `--help` to advertise that exact command, so older proxies fail closed
without receiving `doctor` as ordinary Grok input. Grok authenticates through
an interactive OIDC session rather than an API-key environment variable. See
the repo
[Architecture](../../docs/architecture.md) for the full per-target matrix.

## Autonomous research loop force-continue (driver)

**Provider id is always `grok`.** There is no `grok-remote` provider. The on-disk
CLI may resolve to bare `grok` / `grok.exe` or to a model-gated `grok-remote`
fallback.

### What enforces force-continue

| Mechanism | Role on Grok |
|---|---|
| **`drive --provider grok`** | **Only hard force-continue** — external process spawns one headless iteration at a time until `done` |
| `arm --driver` | Registry ownership; interactive hooks stand down while the driver PID is live |
| Stop hook (`~/.grok/hooks/ai-agents-skills-autoloop.json`) | **Soft, version-dependent** — Grok 1.x documents that `Stop` can block, up to 8 continuations per turn; the current docs.grok.com hooks page names no blocking `Stop` (see Hooks above) |
| Skill / AGENTS.md text | Soft instructions only |

Interactive Grok chat is for status and forks. Long unattended runs must use the
headless driver, not a single chat session.

### Binary resolution (drive / `agent-cmd --provider grok`)

Preference, aligned with installer `GROK_CLI_TOOL_SPEC`:

1. `AAS_AUTOLOOP_CMD_GROK` (full shell template)
2. `AAS_AUTOLOOP_BIN_GROK` (explicit binary path)
3. `AAS_GROK` (same override as installer/delegation)
4. Bare platform candidates:
   - Linux/WSL: `grok`, `~/.local/bin/grok`, `~/.grok/bin/grok`
   - macOS: same plus `/opt/homebrew/bin/grok`, `/usr/local/bin/grok`
   - Windows: `%USERPROFILE%\.grok\bin\grok.exe`, `grok.exe`, `grok`
5. When `AAS_GROK_LATEST_MODEL` is set, the resolver probes distinct bare
   executables with `grok models`. On POSIX, every selected Grok subprocess,
   including remote readiness checks and the actual drive child, uses umask
   `0077`. Exact
   membership selects bare Grok and adds `-m <model>`; non-confirmation authorizes the platform proxy candidates
   (`grok-remote`, `~/grok-proxy/grok-remote`, or `grok-remote.cmd`). Duplicate
   candidate paths resolving to the same executable are probed only once. An
   automatic proxy fallback is returned only after `--help` advertises
   `grok-remote doctor --json` and that exact doctor contract reports `ready` or
   `degraded` with the same resolved model; blocked, mismatched, malformed, and
   inconsistent results fail closed.

When `AAS_GROK_LATEST_MODEL` is unset, the driver uses bare Grok, records that
latest-model verification was not performed, and never auto-invokes the proxy.

Native smoke and prechecks still resolve **bare `grok` only** (never open the
proxy tunnel). Do not point `AAS_GROK` at `grok-remote` for diagnostic smoke
unless you intentionally accept tunnel side effects.

### Start a driven loop (cross-platform)

From a checkout that has the runtime skill installed (paths may be the
repo `.venv` python or the installed runtime copy):

```bash
# Linux / macOS
python3 path/to/autonomous_research_loop_runtime.py drive \
  --dir /path/to/loop \
  --root /path/to/project \
  --provider grok \
  --max-failures 3 \
  --max-quota-waits 0
```

```powershell
# Windows (PowerShell)
py path\to\autonomous_research_loop_runtime.py drive `
  --dir C:\path\to\loop `
  --root C:\path\to\project `
  --provider grok `
  --max-failures 3 `
  --max-quota-waits 0
```

Convenience wrappers shipped with the runtime skill:
`run_autonomous_research_loop.sh`, `.bat`, and `.ps1` (same arguments after the
subcommand).

Each iteration runs with the project **root as cwd** so Grok sees the correct
workspace even if the driver process was started elsewhere.

### Remote control (Zulip + Telegram)

Install the `remote-bridge` skill (all non-OpenClaw targets). Prefer **Zulip** for
control (`aas-remote` / `job/<id>`) and **Telegram** for mobile notify (dedicated
bot). Arm a job, set `AAS_REMOTE_JOB_ID` / `AAS_AUTOLOOP_NOTIFY=zulip`, then
`drive --provider grok --notify zulip`. See `skills/remote-bridge/SKILL.md`.

### Progress updates while driving

`drive` (unless `--no-progress`) and `watch` keep a live surface next to the ledger:

| Path | What it is |
|---|---|
| `<loop>/LIVE_STATUS.md` | Human one-pager rewritten after every cycle / watch event |
| `<loop>/driver_logs/progress.jsonl` | Append-only structured events (`drive_start`, `iteration_ok`, …) |
| `<loop>/PROGRESS_REPORT.md` | Longer narrative each agent iteration should append |
| stderr of `drive` | One progress line per event |

Optional push notify (email, chat webhook, etc.):

```bash
… drive --dir <loop> --provider grok \
  --notify-cmd 'echo "$AUTOLOOP_TEXT" >> /tmp/autoloop-notify.log'
… watch --dir <loop> --poll 60 \
  --notify-cmd 'echo "$AUTOLOOP_TEXT" >> /tmp/autoloop-notify.log'
```

`watch` is read-only and can run beside an already-started `drive`.

### Kill switches

| Action | Linux/macOS | Windows PowerShell |
|---|---|---|
| Stop loop | `touch <loop>/STOP_REQUESTED` | `New-Item -ItemType File <loop>\STOP_REQUESTED` |
| Pause | `touch <loop>/PAUSE` | `New-Item -ItemType File <loop>\PAUSE` |
| Resume pause | `rm <loop>/PAUSE` | `Remove-Item <loop>\PAUSE` |
| Disable hooks env | `AUTOLOOP_DISABLE=1` | `$env:AUTOLOOP_DISABLE=1` |
| Disarm registry | `… disarm --dir <loop>` | same |

### Probe which binary will be used

```bash
python3 path/to/autonomous_research_loop_runtime.py agent-cmd \
  --provider grok --dir /path/to/loop
```

Inspect `providers.grok.binary` and `binary_found` in the JSON output.
