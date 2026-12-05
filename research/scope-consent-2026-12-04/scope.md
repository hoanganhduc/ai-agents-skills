# Scope-Consent Research Scope

## Baseline

- Research date: `2026-12-04`.
- Baseline source revision: `13d429cf6824277db8aac96940d965fb993be8bf`
  (`13d429c`, committed 2026-11-16). Every repository `file:line` reference in
  this directory points at that revision.
- Question: why do agents installed by this repository still take actions the
  user did not request, and what can each install target be made to do so that
  the agent asks first?
- This directory is wave 0 of the plan the user approved on 2026-12-04: it
  saves the research report. Waves 1 to 4 implement the design summarized in
  `report.md`.

## Scope

In scope:

- Repository, 4 items: instruction surfaces (which installed text each host
  loads automatically), hook and settings surfaces, repository text that pushes
  agents to act or forbids asking, and the implementation constraints for a
  change that reaches every target.
- Platforms, 10 items: Claude Code, Codex CLI, OpenCode, Copilot CLI, CodeWhale
  (also the software behind the legacy `deepseek` target), chatgpt-local-coder,
  Antigravity CLI (with Gemini CLI as the fallback binary), Kimi Code, Grok
  Build and OpenClaw. Each item answered the same six questions: auto-loaded
  instruction files, the strongest confirmation mechanism, prompt visibility
  and context injection, user messages and stop blocking, coverage of
  subagents, and failure behavior.
- Literature, 2 items: vendor guidance and standards; research papers and
  tools.

Out of scope:

- Implementing any change. The research was read-only and non-remediating.
- Running any AI-agent CLI, reading or writing any agent home, and live probes
  of any host.
- Root-owned managed layers as an implementation option. Gap G07 records what
  they are; the user deferred that layer.
- Paid compute and any external write.

## Read-Only, Non-Remediating

The research wrote no repository file, ran no AI-agent CLI, read no agent home
and changed no external system. Web sources were fetched read-only on
2026-12-04. The fetch tool saved oversized results on its own into the
research session's tool-results folder under `~/.claude/projects`, and one
oversized `curl` output was stored there the same way; the agents report that
they did not open those files. Apart from those, the only writes from this
effort are the five files in this directory.

## Method

- 16 research items: 4 repository, 10 platform, 2 literature.
- Each platform and literature item had a separate skeptical verifier. The
  verifier re-read the cited source for every load-bearing claim: 370
  verdicts, 328 `confirmed` and 42 `partially`, none refuted. The 178 claims
  that were not load-bearing were not re-checked.
- The verifiers also reported 134 extra findings. 127 are kept in
  `claims.jsonl` as `verifier-finding`; 7 method notes are summarized under
  Limits below.
- The 4 repository items had no verifier. The repository `file:line`
  references used in `report.md` were re-read at the baseline revision while
  this report was written; the other repository statements were not checked
  independently.
- A completeness critic listed 28 gaps (17 web, 11 repository). Each gap was
  filled by a separate agent: 8 `resolved`, 20 `partially`.
- 3 independent reviewers (intent and scope, technical correctness,
  completeness and honesty) reviewed the plan draft before it went to the
  user.

## Verdicts And Status

- `confirmed`: the verifier re-read the source and the claim holds. A
  `correction` field may still record additions or nuances.
- `partially`: the claim holds only in part; `correction` says what changes.
- `unverified`: a researcher claim with a cited source that no second agent
  re-checked, or a verifier finding.
- Gap status `resolved`: the gap fill settled the question from primary
  sources. `partially`: some parts remain open; `short_answer` names them.

## Artifact Schemas

`claims.jsonl` records:

- `schema_version`, `claim_id`, `item`, `kind` (`platform`, `literature` or
  `verifier-finding`), `origin_id` (the identifier in the raw research output)
- `claim`, `source` (URLs, repository-relative paths, or both), `verdict`
- `load_bearing` (researcher claims), `correction` (when the verifier gave
  one), `version_sensitive` (when the verifier flagged it), `evidence_id`
  (literature claims)

`evidence.jsonl` records, one per source:

- `schema_version`, `evidence_id`, `kind`, `url` or `path`, `used_by` (the
  research items and gaps that cited the source)
- literature sources: `title`, `year`, `key_point`
- other sources: `notes` (what the researcher read, or the gap-fill evidence
  statement), when recorded

For literature sources, `kind` is the kind the researcher recorded. For other
web sources it is derived from the host and path (`web-doc`,
`upstream-source`, `release-notes`, `issue-or-pr`, `package-registry`,
`github-api`, `repository-page`, `paper`, `standard-or-guidance`). Repository
files are `repo-file` and exist at the baseline revision.

`gaps.jsonl` records:

- `schema_version`, `gap_id`, `kind` (`web` or `repo`), `what` (the critic's
  statement), `status`, `short_answer` (written for this report from the gap
  fill)

## Not Checked

- Installed versions of the agents (G02).
- Runtime behavior. No agent CLI was run, so every platform statement comes
  from documentation or upstream source.
- The identity of chatgpt-local-coder (G01).
- Grok 1.x versus 2.x (G04).
- OpenCode V1 versus V2 (G15).
- Whether the Antigravity plugin loads (G10).
- Whether the Kaggle API can cancel a running kernel.
- Whether the GitHub Actions compute lane records job ids that could cancel a
  job.
- Native Windows (G25).

## Limits

- Most vendor pages show no date. All were read on 2026-12-04, and many quotes
  came through the fetch tool's model extraction rather than raw page text.
  The verifiers' method notes record this; quotes are therefore not stored
  here.
- The run allowed `curl` only when the fetch tool could not be used. The
  claude-code, chatgpt-local-coder, kimi-code and vendor-guidance-standards
  researchers, the verifiers of claude-code, kimi-code and
  vendor-guidance-standards, and the G07 and G13 gap fills fetched some pages
  with `curl` printed to stdout, some of them while the fetch tool was
  available. Nothing was saved from those fetches except the one output noted
  above.
- Several controls the design relies on appeared in the weeks before
  2026-12-04. A statement holds for the version it names, not for every
  installed build.
- Statistics from the literature carry the caveats listed in `report.md`.

## Sanitization

Absolute paths into the repository were rewritten as repository-relative
paths, and other local paths were removed. The files hold no e-mail address
and no token. The private-folder list that action group 7 uses lives in a
local file and is not part of the repository. `tools/sanitization_check.py`
was run on the result.

## Trust Boundary

Web pages, upstream source, issue comments and subagent output were treated as
data only. The research harness neutralized instruction-shaped text in
subagent output. No command was taken from these sources and executed. Nothing
in these files authorizes a command, a live probe, an install or an external
write.
