---
name: writing-gate-runtime
description: Runtime helper for the writing gate. Its Claude Code hooks deny a write to a scientific text file until the agent has read the writing rules in full in the same session, then check the written text for the mechanical rules. Use to inspect the gate read-only, run the mechanical checks on a file, or self-test it.
metadata:
  short-description: Read-the-rules-before-writing gate for scientific text files
---

# Writing Gate Runtime

This runtime skill holds the helper behind the writing gate. When it is
selected for Claude on Linux, macOS or WSL, the installer adds three managed
hooks to `~/.claude/settings.json`; a Windows target gets no hooks:

- after a Read call, the gate records which writing rules this agent read in
  full: the general writing policy and the math overlay, as installed in the
  agent's instructions folder;
- before a Write, Edit or MultiEdit call on a file in scope, the gate denies
  the write until the required rules were read in full in this session, and
  names the files to read; the agent reads them and retries;
- after such a write, the gate checks the text just written for the rules a
  machine can check, and returns the findings to the agent as feedback, not as
  a block;
- when Claude compacts the context, the gate forgets what the session had read,
  so the agent reads the rules again before its next write.

The main agent and each subagent are tracked separately, because a subagent
does not see the main agent's context.

## Scope

By default the gate covers every `.tex` file, and `.md` and `.txt` files in a
folder named `paper`, `papers`,
`manuscript`, `manuscripts`, `draft`, `drafts`, `report`, `reports`,
`research_notes` or `thesis`, or in any folder below one, matched as whole
names with `-`, `.` and spaces read as `_`. These defaults were chosen by the agent that wrote the gate;
change them in
`${XDG_DATA_HOME:-~/.local/share}/ai-agents-skills/writing-gate/config.json`
with the keys `always_extensions`, `dir_extensions` and `dir_words`. A `.tex`
file requires both the general writing policy and the math overlay; other
files require the general policy. Only a whole read of the files in the
instructions folder counts. The hook checks the returned text and line range
against the installed file. A partial response, a missing response or a
different file cannot establish a full read. Each private receipt stores
the file's SHA-256 digest. If a policy changes, read that file again.

## Limits

- The gate sees only the agent's file tools. A file written through a shell
  command, such as `cat > main.tex`, is not gated.
- Text that stays in the chat is not gated.
- Reading the rules does not guarantee following them. The mechanical checks
  cover openers that only announce importance, trailing participial
  comments, leftover chat text and stacked hedges, and in `.tex` also chat
  formatting, a bare `\ref` and a missing comma after an introductory
  connective. The hook uses the returned patch or original file to locate
  changed lines. When both are missing, repeated fragments may produce
  warnings at several possible locations. The other rules rest on the review
  passes.
- When a rule file is not installed where the hook looks, when the record of
  a read cannot be written, or in Claude's `dontAsk` permission mode, the gate
  does not block. A hook error, or a hook script that cannot start, never
  blocks a write.
- Where the agent cannot read the rule files, the denial cannot be met: for
  example a `claude -p` run whose permission mode refuses reads outside the
  working folders, `permissions.blockReadsOutsideWorkingDirectories`, or a
  subagent without the Read tool. Set `AAS_WRITING_GATE=off` for such runs.
- Hook feedback lists at most 15 findings by line number and rule. Only
  the explicit `check` command includes source excerpts of up to 80 characters.
  Session and agent ids are cut to 128 characters.
- Set `AAS_WRITING_GATE=off` in the environment that starts the agent to turn
  the gate off.

## Runtime commands

```bash
bash "${AAS_RUNTIME_ROOT:-$HOME/.local/share/ai-agents-skills/runtime}/run_skill.sh" \
  skills/writing-gate-runtime/run_writing_gate.sh doctor
bash "${AAS_RUNTIME_ROOT:-$HOME/.local/share/ai-agents-skills/runtime}/run_skill.sh" \
  skills/writing-gate-runtime/run_writing_gate.sh check path/to/main.tex
bash "${AAS_RUNTIME_ROOT:-$HOME/.local/share/ai-agents-skills/runtime}/run_skill.sh" \
  skills/writing-gate-runtime/run_writing_gate.sh self-test
```

On native Windows:

```powershell
$runtime = if ($env:AAS_RUNTIME_ROOT) { $env:AAS_RUNTIME_ROOT } else { "$env:LOCALAPPDATA\ai-agents-skills\runtime" }
& "$runtime\run_skill.ps1" "skills/writing-gate-runtime/run_writing_gate.ps1" doctor
```

`doctor` is read-only: it reports the scope, whether the rule files exist and
how many sessions have records. `check` prints the mechanical findings for one
file. `self-test` exercises the decision logic in memory. The hook command
`hook claude` is meant for the installer's settings entries, not for direct
use.
