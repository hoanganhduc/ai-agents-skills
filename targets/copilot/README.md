# Copilot Target

Generated Copilot artifacts are adapter-only. Copilot is a default install
target for portable skill files and personas, but it does not receive Codex or
Claude instruction blocks, command aliases, templates, or `.github/*`
repository workflow files from this installer.

The one exception is the `scope-consent` contract. The installer writes that
single managed block (`ai-agents-skills:scope-consent`), and no other per-skill
block, to `~/.copilot/copilot-instructions.md`. Copilot CLI loads that file as
personal instructions in every session
(https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-config-dir-reference,
page undated, read 2026-12-04, when Copilot CLI 1.0.120 of 2026-12-03 was the
newest release). Copilot reads the file from `$COPILOT_HOME` instead when that
variable is set, and a session started with `--no-custom-instructions` loads no
custom instructions.

Copilot gets no host ask rules for the scope-consent action groups in this
version: the installer writes no Copilot settings or hooks, so only the
contract block reaches it.

Copilot skills should stay thin and reference the canonical skill sources.
Runtime-backed behavior must go through the shared runtime files selected by
the installer, and evidence-bearing delegated work must be parent-owned and
validated before it is used in synthesis.

## Native launcher trust contract

The host restoration system owns the native Copilot launcher and npm runtime.
Credential-bearing launches use the single target-scoped authority
`~/.config/ai-agents-skills/providers/copilot.env`; literal environment names
are not recoverable authority paths. The installed launcher must resolve an
immutable content-addressed npm closure of the form
`~/.local/share/coding-system/npm-closures/sha256-<arch>-<source-sha256>-<tree-sha256>/.../npm-loader.js`
and verify the recorded launcher-source, rendered-launcher, Node executable,
npm source, npm tree, and loader SHA-256 evidence immediately before execution.
The compatibility loader under `~/.npm-global/lib/node_modules` is discovery
only and is not an execution authority.

The final Node process environment is built from an empty environment: fixed
`PATH=/usr/local/bin:/usr/bin:/bin`, the explicitly declared non-secret keys in
`manifest/target-state.yaml`, and only the five Copilot credential keys from
the strict authority. The authority pointer itself never reaches Node. An
absent closure is `NOT_CONFIGURED`; any wrapper, executable, loader, or npm-tree
digest drift is `TECHNICAL_FAIL`, never an authentication failure.

## Autonomous loop enforcement

Copilot has no built-in autonomous-loop enforcement: it is adapter-only with no
managed settings/hook surface or headless runner in this installer. Copilot CLI
itself documents hooks, which this installer does not write: personal hooks in
`~/.copilot/hooks/*.json` or under `hooks` in `~/.copilot/settings.json`. A
`preToolUse` hook can allow, deny or ask, and an `agentStop` hook can block the
end of a turn up to 8 consecutive times
(https://docs.github.com/en/copilot/reference/hooks-reference, page undated,
read 2026-12-04; personal hook files since Copilot CLI 0.0.422 of 2026-03-05,
`ask` since 1.0.4 of 2026-03-11). Loop
stop-conditions on this target remain policy-based via the installed
`autonomous-loop-enforcement` rule. See the repo
[Architecture](../../docs/architecture.md) for the full per-target matrix.
