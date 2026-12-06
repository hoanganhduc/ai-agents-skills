---
name: scope-consent-runtime
description: Runtime helper for scope-consent. Use to print the host ask rules the installer writes for the seven scope-consent action groups, print the OpenCode and Kimi snippets to paste, or report read-only what each target has configured.
metadata:
  short-description: Print scope-consent ask rules and snippets; read-only doctor
---

# Scope Consent Runtime

This companion skill holds the executable helper of the `scope-consent` skill:
the list of the seven action groups and the renderers that turn it into each
host's ask rules. The installer reads the same files from this repository when
it plans, so the `rules` command prints exactly what the installer writes.

It is intentionally runtime-backed and is installed only for targets that
support runtime skill helpers. It is not an OpenClaw skill-file target. The
contract, the action groups and what each host enforces are in the
`scope-consent` skill.

## Runtime commands

The runtime prints the rules the installer writes, the snippets to paste, and a
read-only report of what each target has:

```bash
bash "${AAS_RUNTIME_ROOT:-$HOME/.local/share/ai-agents-skills/runtime}/run_skill.sh" \
  skills/scope-consent-runtime/run_scope_consent.sh rules claude
bash "${AAS_RUNTIME_ROOT:-$HOME/.local/share/ai-agents-skills/runtime}/run_skill.sh" \
  skills/scope-consent-runtime/run_scope_consent.sh snippet kimi
bash "${AAS_RUNTIME_ROOT:-$HOME/.local/share/ai-agents-skills/runtime}/run_skill.sh" \
  skills/scope-consent-runtime/run_scope_consent.sh doctor
```

On native Windows:

```powershell
$runtime = if ($env:AAS_RUNTIME_ROOT) { $env:AAS_RUNTIME_ROOT } else { "$env:LOCALAPPDATA\ai-agents-skills\runtime" }
& "$runtime\run_skill.ps1" "skills/scope-consent-runtime/run_scope_consent.ps1" rules claude
& "$runtime\run_skill.ps1" "skills/scope-consent-runtime/run_scope_consent.ps1" snippet kimi
& "$runtime\run_skill.ps1" "skills/scope-consent-runtime/run_scope_consent.ps1" doctor
```

`rules <agent>` works for `claude`, `antigravity`, `codex`, `grok` and
`codewhale`, and shows the rules for the platform it runs on; `snippet <agent>`
works for `opencode` and `kimi`. `doctor` reports, per target, whether the
contract block is present and first, the ask rules the installer wrote, and
owned rules the user removed by hand. It reports what is configured, not
whether a host asks. It never opens Kimi's `config.toml` or OpenCode's
`opencode.json`, which can hold secrets, and reports them as not checked.
