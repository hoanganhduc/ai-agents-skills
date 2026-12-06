# OpenCode Target

OpenCode is a full install target for ai-agents-skills.

The installer writes OpenCode-native user-global surfaces under:

- `~/.config/opencode/skills/<skill>/SKILL.md`
- `~/.config/opencode/AGENTS.md`
- `~/.config/opencode/agents/<name>.md`
- `~/.config/opencode/commands/<name>.md`
- `~/.config/opencode/templates/`
- `~/.config/opencode/instructions/`

Auto mode copies canonical skill files and support files so OpenCode installs
are self-contained across Linux, macOS, WSL, and Windows-shaped roots. Explicit
`reference` and `symlink` modes remain available, but native loader smoke must
confirm those modes before they are treated as fully verified.

The writing-document bundle is activated by a managed block in the existing
global `AGENTS.md`. The installer does not modify `opencode.json`; canonical
writing consumers load the full documents on demand.

Managed OpenCode artifacts do not configure providers, models, API keys, MCP
credentials, or other auth-bearing settings. Existing `opencode.json` and
`opencode.jsonc` files are user-owned unless a future manifest declares a
specific reversible managed config artifact.

The scope-consent ask rules are therefore a paste-in snippet, not a managed
artifact. The `scope-consent-runtime` skill's `snippet opencode` command prints
them in both forms: the V2 top-level `permissions` array and the V1 top-level
`permission` object. Paste the form your OpenCode line reads at the end of
your global config: the last matching rule wins, so a later allow overrides an
ask. `--auto`, `opencode run --auto` and autoaccept approve every ask that is
not denied, and "Allow always" saves allow rules that silence later asks. Edit
and read rules cover OpenCode's file tools only, not a shell command that
reads or writes the file. Unverified: which line is installed, and whether the
asks reach custom subagents, which use their own permissions
(https://opencode.ai/docs/permissions.md and
https://opencode.ai/v1/docs/permissions.md, read 2026-12-05, when V2 2.4.4 of
2026-12-03 and V1 1.19.6 of 2026-11-17 were the latest releases).

OpenCode project-local `.opencode/` directories are not used as the personal
global target and do not activate default detection.

Native OpenCode smoke, when the CLI is available, uses isolated XDG directories
and checks:

- `opencode debug paths`
- `opencode debug skill --pure`
- `opencode agent list --pure`

Native Windows execution still requires a host-side smoke pass before claiming
real Windows loader/runtime verification.

## Autonomous loop enforcement

OpenCode has no interactive Stop-hook merge for autonomous loops: its config is
`opencode.json`/`opencode.jsonc`, not a JSON `hooks` map. Headless loops are
enforced by the shared `autoloop_driver.sh`. See the repo
[Architecture](../../docs/architecture.md) for the full per-target matrix.
