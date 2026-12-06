# DeepSeek Target

Generated DeepSeek skills are adapters. They use canonical names but must not
claim Codex or Claude-specific metadata is enforced by DeepSeek.

The npm-distributed TUI formerly named `deepseek-tui` is now `codewhale`.
Installer and delegation internals keep the logical `deepseek` target key for
compatibility, but CLI discovery should prefer `codewhale` / `codewhale-tui`
commands and treat older `deepseek` command names as fallback aliases.

CodeWhale reads its model endpoint from the `DEEPSEEK_BASE_URL` environment
variable in its non-interactive `exec` path; the config-file `base_url` is
honored only by the interactive TUI. So a valid API key is not sufficient on its
own: without `DEEPSEEK_BASE_URL` the headless call has no endpoint and prints
`DEBUG DEEPSEEK_BASE_URL not set` with no output. The delegation dispatcher
defaults `DEEPSEEK_BASE_URL` to `https://api.deepseek.com` when it is unset, and
the external-agent precheck reports it under `endpoint` so `doctor` flags a
missing endpoint instead of reporting the provider ready on the API key alone.
Set `DEEPSEEK_BASE_URL` explicitly to route through a different (e.g. proxy)
endpoint.

## Headless delegation transport (host-probed 2026-07-30)

`codewhale exec` takes the prompt as a positional argv value; it does not read
the user prompt from stdin (a piped prompt exits with a usage error). The
managed dispatcher therefore delivers deepseek prompts runtime-argv style, as
the trailing positional argument, and inserts `--model` before the `exec`
subcommand when the template does not pin one (`--reasoning-effort` stays an
exec-subcommand flag in the operator template). codewhale 0.9.1 exits 0 with
empty stdout/stderr when the prompt exceeds a few thousand characters (probed:
2400 completed, ~3500 failed silently), so the dispatcher fails closed above
2,000 characters with `shell_argument_limit` instead of recording a silent
empty participant; keep briefs compact until a fixed CLI version is verified.
A zero-byte successful result validates as `empty_stdout`.

In auto mode, DeepSeek skill files remain reference adapters until native
loader evidence proves another mode. DeepSeek personas and entrypoint aliases
are reference prompts/docs, not claims that DeepSeek enforces Codex or Claude
registration semantics.

The writing-document bundle receives a short managed router in
`~/.deepseek/AGENTS.md`. This is a static install contract; native loading must
remain reported as unverified when no compatible DeepSeek/CodeWhale CLI is
available.

The `scope-consent` contract is one of the managed blocks in
`~/.deepseek/AGENTS.md`. The separate `codewhale` target writes that one block,
and no other per-skill block, to `~/.codewhale/AGENTS.md`, but only when
CodeWhale already loads that file. CodeWhale loads a single global instruction
file: the first of `~/.codewhale/AGENTS.md`, `~/.agents/AGENTS.md` and
`~/.deepseek/AGENTS.md` that loads (codewhale-engine 0.10.4,
https://docs.rs/crate/codewhale-engine/0.10.4/source/src/project_context.rs,
read 2026-12-04). It skips a missing, empty or whitespace-only file and a
symlink (codewhale-tui 0.9.12,
https://docs.rs/crate/codewhale-tui/0.9.12/source/src/project_context.rs,
read 2026-12-04). Writing the block into a `~/.codewhale/AGENTS.md` that
CodeWhale skips would make that file load and hide the other two, so the
installer skips the block there and reports why. The block in
`~/.deepseek/AGENTS.md` reaches CodeWhale only when neither
`~/.codewhale/AGENTS.md` nor `~/.agents/AGENTS.md` loads; this installer does
not manage `~/.agents/AGENTS.md`.

## Scope-consent ask rules (CodeWhale)

When the `scope-consent` skill is installed for the `codewhale` target, the
installer merges a managed block of `[[rules]]` tables into
`~/.codewhale/permissions.toml`, the sibling of CodeWhale's `config.toml` and
its only rule source; the `scope-consent-runtime` skill's `rules codewhale`
command prints the block. Each table holds only `tool`, `command` or `path`,
and `action = "ask"`, because CodeWhale refuses unknown keys. A file whose
`rules` is a plain table or an inline array is left alone with that reason.
Uninstall removes the block.

A `command` rule matches whole words from the start of the command, ignoring
case. Path rules name exact files only, so `tasks/`, folders in agent homes and
private folders cannot be covered, and neither can the runtime script commands.
Path rules cover CodeWhale's file tools only, not a shell command that reads or
writes the file, and the rules for task files name `write_file` and
`edit_file`, so an edit through `apply_patch` is not covered. For a Windows
target the installer writes no rule that names a path under the home folder,
because how CodeWhale compares a Windows path is unverified. A symlinked
`permissions.toml` is left alone, and a managed block edited by hand since
install is left as it is, with the reason.
Full Access (`--full-access`, `codewhale exec --auto`) ignores ask rules,
`approval_policy = never` turns them into rejections, and Auto-Review lets a
model reviewer decide. The legacy `deepseek` target gets no rules; CodeWhale is
inferred, not verified, to read `~/.deepseek/permissions.toml` instead only when
`~/.deepseek/config.toml` is its active config. Unverified: whether an invalid
`permissions.toml` stops CodeWhale, and whether ask rules match chained
commands outside Auto-Review
(https://raw.githubusercontent.com/codewhale-hq/Codewhale/v0.10.4/docs/CONFIGURATION.md
and CodeWhale's execpolicy crate at the same tag, read 2026-12-05; npm
`codewhale` 0.10.4 of 2026-11-23).

Zotero and Calibre adapters should remain thin. They must not hardcode local
database or library paths, and they should route through the shared
profile-aware runtime commands used by the other agents.

## Autonomous loop enforcement

DeepSeek has no built-in autonomous-loop enforcement: skills are adapters with
no managed settings/hook surface or headless runner here. CodeWhale itself
documents hooks, which this installer does not write: hooks in
`~/.codewhale/config.toml`, where a `tool_call_before` hook can allow, deny or
ask. A hook `ask` forces the approval prompt in the Ask and Auto-Review modes,
and Full Access ignores it. No hook can keep the agent from stopping, because
`turn_end` only observes. Hooks fail open by default, gate only the root agent,
and fire in headless `codewhale exec` only with `--hooks` (CodeWhale's HOOKS.md
on the main branch, https://raw.githubusercontent.com/Hmbown/CodeWhale/main/docs/HOOKS.md,
read 2026-12-04; the Full Access, fail-open and `--hooks` statements were also
read at the v0.10.4 tag of 2026-11-24, the `turn_end` statement at v0.9.12, and
the `ask` prompt statement in CodeWhale's CONFIGURATION.md at v0.9.12). Loop stop-conditions
remain policy-based via the installed `autonomous-loop-enforcement` rule. See the
repo [Architecture](../../docs/architecture.md) for the full per-target matrix.
