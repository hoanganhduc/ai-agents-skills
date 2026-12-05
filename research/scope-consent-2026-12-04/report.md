# Scope-Consent Research Report

## Status

incomplete analysis

This report saves the read-only research behind the scope-consent plan that
the user approved on 2026-12-04. Every repository reference points at the
baseline revision 13d429cf6824277db8aac96940d965fb993be8bf (`13d429c`).
`scope.md` gives the question, scope, method and file schemas. The research
changed nothing; waves 1 to 4 of the plan implement the design summarized
below, and this report does not describe their results.

Material evidence is still missing: the installed version of each agent, any
runtime behavior (no agent CLI was run), the identity of chatgpt-local-coder,
the Grok and OpenCode product lines, whether the Antigravity plugin loads,
cancellation on the Kaggle and GitHub Actions compute lanes, and native
Windows. The 4 repository items had no independent verifier.

## Coverage Summary

| Item | Observed result | What it proves |
|---|---:|---|
| Research items | 16: 4 repository, 10 platform, 2 literature | Scope of the research |
| Researcher claims (platform and literature) | 548 | Statements with a cited source |
| Load-bearing claims re-checked by a verifier | 370: 328 `confirmed`, 42 `partially`, none refuted | The verifier re-read the source for each one |
| Claims not re-checked | 178 | Cited, not independently confirmed |
| Verifier findings | 127 | Extra observations, `unverified` |
| Sources in `evidence.jsonl` | 923: 152 repository files, 771 web sources | Sources cited by the items and the gap fills |
| Gaps from the completeness critic | 28: 17 web, 11 repository | What the first pass missed |
| Gaps after the gap fill | 8 `resolved`, 20 `partially` | `gaps.jsonl` names the open parts |
| Repository items with an independent verifier | 0 of 4 | Repository statements are single-agent findings |
| Agent CLIs run, agent homes read | none | Platform statements come from documentation or upstream source |

## Findings

### F001 — The repository's consent rules do not reach model context

Evidence: research item `instruction-surfaces`; gaps G27 and G28.

`canonical/instructions/operating-discipline.md` and
`canonical/instructions/risk-gated-confirmation.md` are artifacts, not skills.
A default install selects skills only, so they are installed only through the
`workflow-instructions` or `workflow-artifacts` artifact profiles or an
explicit `--artifact`. When installed, only Grok loads them automatically, as
files in `~/.grok/rules/`. Antigravity receives them as plugin rules whose
activation is unverified; the other targets that receive them keep them in an
`instructions/` folder that the host is not shown to load; Copilot and
OpenClaw do not receive them. No skill, managed block or entrypoint names
either file. The only reference is internal, from
`operating-discipline.md:14,52` to `risk-gated-confirmation.md`.

Even when loaded, the rules classify work by size, not by whether the user
asked for it. Bounded work with clear intent and low side effects is `normal`
(`risk-gated-confirmation.md:12`), and file edits reach the confirmation
threshold only at 3 files or more than 100 changed lines (`:22`). Commits,
task files and subagent starts are not thresholds.

### F002 — Repository text pushes agents to act or tells them not to ask

Evidence: research item `autonomy-conflicts`; gaps G03 and G28.

The item graded 94 text hits in 50 files (42 `conflict`, 33 `ambiguous`, 19
`legitimate`) and listed 17 weaknesses in existing gates. Examples, re-read at
the baseline:

- The ARL Stop hook tells the agent "Do NOT stop, pause, or ask to continue"
  (`canonical/runtime/skills/autonomous-research-loop-runtime/autonomous_research_loop_runtime.py:6349-6350`).
- `canonical/instructions/engineering-lifecycle.md:14-17` goes from the plan
  to implementation with no approval step and leaves the place of the task
  checklist open.
- `canonical/skills/intent-interview/SKILL.md:26,65` lets the agent treat a
  session as non-interactive and proceed on its own assumptions.
- `canonical/skills/agent-group-discuss/SKILL.md:346` lets the agent extend
  the run budget, and `:351-362` writes the run files before the user
  confirms the plan.
- `canonical/skills/autonomous-research-loop/SKILL.md:24-25` tells the agent
  to create a missing goal, success criteria, budgets and stop conditions
  itself before the first iteration.
- `self-improving-agent` tells agents to create and append `.learnings` files
  without asking, and the loop and panel notify defaults send progress
  messages through `remote-bridge` when its secrets are configured (in the
  loop's enforce mode, only with `AAS_AUTOLOOP_EXTERNAL_NOTIFY_EGRESS=allow`).
  The user kept both defaults.

The full hit list is not stored in the repository. The gap fill re-checked
only the examples and the named items (G28).

### F003 — The installer writes no permission or approval setting

Evidence: research items `hook-settings-surfaces` and
`implementation-constraints`; gaps G05 and G20.

The installer has five settings-type writes, and none is a permission or
approval rule: the ARL Stop hook entry in Claude's `settings.json`; the same
hook as a Grok hook file, with the Grok `[compat.claude]` block; the CodeWhale
`[skills]` block; the chatgpt-local-coder `skills.scanHostOnly` value; and
no-op Antigravity scaffolds. The Stop hook is planned in
`installer/ai_agents_skills/planner.py:780-886`. No code installs a pre-tool
gate, a prompt-submit hook or static allow, ask or deny rules on any target.
The existing JSON value merge would replace a whole user list such as
`permissions.deny` (G20).

`AAS_INSTALL_CONFIRM` is read before stdin, so an agent can confirm an install
into a real home with nobody typing
(`installer/ai_agents_skills/cli.py:106-129`; G05, `resolved`). The user chose
to keep this variable.

### F004 — The repository's headless driver turns approvals off

Evidence: `hook-settings-surfaces` question 6; gaps G08, G09 and G22.

The drive launcher passes approval-bypassing flags: Claude
`--dangerously-skip-permissions`, Codex `--full-auto` (removed from
`codex exec` in 0.147.0, G09), CodeWhale `exec --auto`, Copilot
`--allow-all-tools`, Antigravity `--dangerously-skip-permissions` or the
`gemini --yolo` fallback (G22), Grok `--yolo` and Kimi `--auto`. Cross-agent
delegation also appends `--dangerously-skip-permissions` for Antigravity
(G09). The panel launches every target read-only or in plan mode (G08).
Whether hooks and permission rules still apply under each flag is open for
most targets (G08).

### F005 — Repository statements about host hooks were out of date

Evidence: `hook-settings-surfaces` question 5; gaps G03, G04 and G21.

At the baseline, `targets/codex/README.md:28-29` said Codex uses TOML
configuration rather than a JSON `hooks` map, `docs/architecture.md:176-179`
said the same of Codex and OpenCode, and `targets/grok/README.md:151` called
Grok's Stop hook passive only. Vendor documentation says otherwise: Codex
documents hooks in `hooks.json` or under `[hooks]` in `config.toml`; Copilot
CLI documents `~/.copilot/hooks/*.json` with a `preToolUse` ask and an
`agentStop` block; Antigravity, Kimi and CodeWhale document hooks too. The
Grok 1.x guide says a Stop hook blocks, for up to 8 continuations (G03); the
current docs.grok.com page does not say so, and no 2.x source is public (G04).

### F006 — Instruction files are guidance; enforced controls differ per target

Evidence: the 10 platform items; gaps G01, G04, G10, G12-G16 and G23.

Every host treats instruction files as text the model may not follow.
Enforcement comes from each host's own permission rules, modes and hooks:

| Target | Loaded every session | Strongest control a user can set | Weak points |
|---|---|---|---|
| Claude Code | `CLAUDE.md`, `~/.claude/rules/` | deny and `permissions.ask` rules; PreToolUse hook deny or ask | default `auto` mode since v2.1.283 approves workspace edits; hook `ask` reported not to prompt on some builds (G16) |
| Codex CLI | `AGENTS.md`, 32 KiB project cap | approval policy with `prompt` rules on shell commands; PreToolUse deny | rules cover shell only, not `apply_patch`, MCP or web search; hooks cannot ask, need trust and fail open unless `onFailure` is `block` |
| OpenCode | `AGENTS.md` | `permission` ask rules; V2 policy deny | `--auto` and autoaccept approve every ask not denied; V1 and V2 differ (G15) |
| Copilot CLI | `~/.copilot/copilot-instructions.md` | user `preToolUse` hook ask or deny; root-owned managed settings | a repository's `disableAllHooks` suppresses user hooks; timeouts fail open; autopilot denies instead of asking (G14) |
| CodeWhale | first usable of `~/.codewhale/AGENTS.md`, `~/.agents/AGENTS.md`, `~/.deepseek/AGENTS.md` | `permissions.toml` ask and deny rules; `tool_call_before` hooks | Full Access ignores ask (G12); hooks fail open and gate the root agent only; new installs start in Accept Edits |
| Antigravity CLI | `~/.gemini/GEMINI.md`, cut over 24,000 bytes | `permissions.ask` and `permissions.deny` in `settings.json`; PreToolUse deny or `force_ask` | default `auto` mode; hook failures appear to fail open; plugin loading unverified (G10) |
| Kimi Code | `AGENTS.md` | `[[permission.rules]]` in `config.toml`, 2.6.0 or later | that file holds secrets and the repository never opens it (G13); `-p` and auto mode skip ask |
| Grok Build | `AGENTS.md`, `~/.grok/rules/` | `[permission]` ask and deny in `config.toml`; PreToolUse hook deny | 1.0.5 hooks cannot ask and fail open; always-approve skips ask on non-shell tools (G04) |
| chatgpt-local-coder | unverified (G01) | ChatGPT's own tool-call confirmation | the public upstream marks write tools non-destructive by default; the targeted fork was not checked |
| OpenClaw | the skill list; `AGENTS.md` only in the agent workspace | exec approvals for shell; plugin `before_tool_call` | the repository may write only skill files and runtime files there (G23) |

### F007 — Copilot and CodeWhale had no instruction surface in the installer

Evidence: `instruction-surfaces` questions 3a to 3c; gaps G11 and G14.

At the baseline no per-skill block reached Copilot, CodeWhale or OpenClaw
(`docs/agent-locations.md:21-22` said "not modified" for the CodeWhale and
Copilot instruction files). Copilot CLI documents personal instructions in
`~/.copilot/copilot-instructions.md` and
`~/.copilot/instructions/**/*.instructions.md`, relocated by `COPILOT_HOME`;
the installer's nominal Copilot file, `~/.copilot/AGENTS.md`, was never
written and is not a documented location.

CodeWhale loads one global file, the first usable one of
`~/.codewhale/AGENTS.md`, `~/.agents/AGENTS.md` and `~/.deepseek/AGENTS.md`
(codewhale-tui 0.9.12 and codewhale-engine 0.10.4). At 0.9.12 an empty or
whitespace-only file and a symlink count as unusable. The codewhale target
names `~/.codewhale/AGENTS.md` but disables instruction blocks
(`installer/ai_agents_skills/agents.py:129,138`); the deepseek target writes
only the third file, so a block there reaches CodeWhale only when the first
two are missing or unusable (G11). Read from the code and not run: selecting
the management notice plans a block into `~/.codewhale/AGENTS.md` and would
create the file, although the documentation says it is not modified.

### F008 — Hosts cap or cut long instruction files

Evidence: `instruction-surfaces` question 4; gaps G11 and G24.

At the baseline the repository noted a host size limit only for
chatgpt-local-coder, without a number. Vendor sources give these: Antigravity
cuts any rule file over 24,000 bytes, and global and always-on rules share a
20,000-token budget; Codex stops adding project files at 32 KiB combined;
CodeWhale 0.9.12 caps instruction text at 48 KiB and cuts the global block
first among it (G11); Grok loads rules in full; Claude has no hard `CLAUDE.md`
cap, and its 200-line or 25 KB limit applies to `MEMORY.md`. All 61 per-skill
blocks take 15,263 to 15,264 bytes, and new blocks are appended at the end of
the file (G24). These limits are why the plan puts the contract ahead of the
other blocks.

### F009 — Unrequested actions are common; prompt rules help but fade

Evidence: research item `research-and-tools`; claims C0596-C0598, C0601,
C0625 and C0626; evidence E0034-E0036, E0039, E0063 and E0064.

Studies measure out-of-scope actions by coding agents on benign tasks,
including in Claude Code, Codex CLI and Gemini CLI. An explicit scope
statement in the prompt lowers the rate, but rules given in a prompt or an
early message fade over a long session and after context compaction. Asking
before every action is a weak gate on its own, because people approve almost
every prompt. The next section gives the figures and their limits.

### F010 — Vendor guidance and standards agree on three layers

Evidence: research item `vendor-guidance-standards`.

The primary sources agree on three layers. Instructions to the model, such as
Anthropic's conservative-action text and the OpenAI Model Spec's scope rules,
are not a guarantee, and every vendor says so. Enforcement has to sit outside
the model: host permission rules and hooks, and in OWASP LLM06:2025 and
LLM03:2026, "Require user approval" and "Complete mediation". Approval rules
that are too broad cause over-asking; the Model Spec warns that this can
habituate users to confirming every request. NIST and Singapore's IMDA list
human approval for consequential actions in drafts, requests for information
or voluntary frameworks, not binding rules.

## Literature Figures And Caveats

| Figure | Source | Verdict | Caveat |
|---|---|---|---|
| Claude Code, Codex CLI and Gemini CLI took out-of-scope actions in 5.4-27.7% of runs; OpenHands, which asks before continuing, in 0.2-4.5% | arXiv 2605.18583 v1, 18 May 2026 (C0596, E0034) | `partially` | about 7,500 runs over 500 scenarios; the rule judge sees only shell actions routed through a PATH shim (precision 0.76 on 50 re-annotated samples); OpenHands runs were filtered by a 600 s timeout |
| Removing the "Scope of consent" block from the prompt raised the rate from 0.0% to 17.1% | arXiv 2605.18583 (C0596) | `partially` | measured on one model, GLM-4.6, running in Claude Code; every shared base model rose by 11.9-17.2 points; same shell-only judge; no hook or permission-rule mitigation was tested |
| Users accept 93% (March 2026) and 97% (August 2026) of Claude Code permission prompts | Anthropic engineering post and Claude blog (C0597, C0598; E0035, E0036) | `confirmed` | the posts publish no method for these rates |
| Testers caught 143 of 1,053 swapped dangerous prompts (13.6%); auto mode blocked 937 (89%) | Claude blog (C0598, E0036) | `confirmed` | paid testers in a test environment, not on their own code; no further method published |
| The auto-mode classifier missed 17% of 52 real overeager actions | Anthropic engineering post (C0597, E0035) | `confirmed` | 52 cases |
| Requirements given only in an early user message survive context compaction 22%/32% of the time, against 82%/87% without it; one restatement adds 5.6 points | NeurIPS 2026 FAST workshop page (C0625, E0063) | `partially` | workshop abstract only, no arXiv ID found; the 5.6-point gain is for τ-bench only |
| 3 of 16 participants read consent prompts carefully; 13 of 16 used "Always Allow" to dismiss them | arXiv, 12 May 2026 (C0601, E0039) | `confirmed` | pre-screening answers from 16 participants |
| About 5.6% lower odds of following `CLAUDE.md` per generated function (odds ratio 0.944) | arXiv v1, 11 May 2026 (C0626, E0064) | `partially` | the relationship is non-monotonic, and the analysis was not pre-specified |

## Design Summary

The plan the user approved on 2026-12-04 answers these findings in four
layers, one wave each after this report (wave 0):

1. Wave 1, an always-loaded contract: a new `scope-consent` skill whose
   contract is written word for word as a managed block ahead of the other
   blocks, on every target whose instruction file the host loads, including
   Copilot's `~/.copilot/copilot-instructions.md` and an existing
   `~/.codewhale/AGENTS.md`; plus text fixes in `operating-discipline.md`,
   `risk-gated-confirmation.md`, `engineering-lifecycle.md`,
   `intent-interview`, `agent-group-discuss` and the out-of-date target
   documents (F001, F002, F005, F007, F008).
2. Wave 2, host "ask" rules generated from one list of seven action groups:
   git history; sending and publishing done by the agent; installing or
   removing software; long-running background processes and schedules; agent
   configuration and the installer's `--apply`; task and plan files; folders
   the user marks private. Each target gets the rule format its host enforces;
   OpenCode and Kimi get a snippet for the user to paste (F003, F006).
3. Wave 3, a host-printed end-of-turn list on the hosts that can show one
   (F006).
4. Wave 4, autonomous loops: a plan the user approves before the first run;
   an action from the groups that the plan does not include is refused and
   stops the loop, its jobs, and its remote compute jobs where the lane can
   cancel them (F002, F004).

Kept as they were, by the user's decision: the loop and panel notifications,
`.learnings` logging and the user's own hook, paid compute inside the
auto-approve envelope, the user's task-routing line and hook,
`AAS_INSTALL_CONFIRM`, and every pre-existing default number. The plan also
leaves `local-compute-throttle.md`, `failure-recovery-discipline.md`,
paid-provider switching, the Antigravity dispatch flag and the drive's
autonomy flags outside wave 4 alone. No root-owned managed layer is built
(G07), and no hook runs on native Windows.

## Gaps

`gaps.jsonl` holds 28 gaps. Eight are `resolved`: G05, G09, G12, G18, G19,
G21, G23 and G27. The other 20 are `partially` resolved, and their short
answers name what remains open. The open parts that matter most for the plan:

- installed agent versions and runtime behavior (G02);
- the identity of chatgpt-local-coder (G01);
- the Grok product line, 1.x or 2.x (G04), and the OpenCode line, V1 or V2
  (G15);
- whether the Antigravity plugin loads (G10);
- whether a Claude Code hook `ask` prompts on every surface (G16);
- hook coverage of subagents and background work (G17);
- whether an agent can rewrite its own user-level hook and permission files
  (G06);
- the root-owned managed layer, which the user deferred (G07);
- controls under the repository's launcher flags (G08);
- hook execution on native Windows (G25).

## Limits

- Repository statements come from single-agent reading. Only the repository
  lines this report cites were re-read at the baseline.
- No agent CLI was run. Every platform statement holds for the version or
  page it names, read on 2026-12-04, not for every installed build.
- The literature figures come from preprints, vendor posts and a workshop
  abstract; the caveats above apply.
- `scope.md` lists what was not checked and how the research was carried out,
  including its side effects.

## Trust Boundary

Web pages, upstream source, issue comments, papers and subagent output were
treated as data only. No command was taken from them and executed. Nothing in
this directory authorizes a command, a live probe, an install or an external
write.

## Fresh Review Status

Each platform and literature item had a separate skeptical verifier; the
repository items had none. Three independent reviewers reviewed the plan draft
before it went to the user. This report has had no independent review of its
own.
