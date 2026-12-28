# Informal-to-Lean Formalization Runbook

Use this template to take an informal proof and turn it into Lean declarations
that both typecheck and actually support the informal claim. It is local-first:
it decides whether and at what granularity to formalize before any Lean is
written, maps every informal step to a Lean declaration, reuses existing Mathlib
results instead of re-proving them, and gates acceptance behind a scanner-first
verification that keeps **typecheck status** and **claim-support status**
strictly separate. A theorem that compiles but escapes via `sorry`, a vacuous
hypothesis, or an added axiom is NOT a supported claim.

It composes `lean-formalization-intake` for the local-first suitability
decision, `formal-skeleton-helper` for minimal statement stubs and namespace
wrappers, `lean-explore-mcp` for reuse search before stating new lemmas,
optional `opengauss` for guided prove/draft fill when installed and ready,
`lean-strict-verification-gate` for the scanner-first verification, and
`cross-agent-delegation` for the fresh-context cross-check handoff.
`decision-doubt-loop` supplies the fresh-context discipline for the acceptance
decision. It is a guidance runbook, not runnable code; the agent runs the Lean
toolchain, the scanner, and the cross-check.

## Formalization Metadata

| Field | Value |
|---|---|
| Run ID |  |
| Informal statement ref (paper / proof / lemma id) |  |
| Target Lean package (Mathlib version / project) |  |
| Lean toolchain version |  |
| Created at |  |
| Updated at |  |
| Parent owner |  |
| Workspace (holds skeleton, sorry ledger, scanner output, cross-check packet) |  |
| Status | `intake` |

Status values: `intake`, `suitable`, `in-progress`, `blocked`, `verified`,
`abandoned`.

`verified` is reachable only after a clean typecheck AND an independently
confirmed claim-support status from a fresh context. A clean compile alone never
sets `verified`.

## Phase Plan

Apply every phase, in order.

| Phase | Objective | Skill | Inputs | Outputs | Status |
|---|---|---|---|---|---|
| F1. Intake & suitability | Local-first decision on whether to formalize and at what granularity. | `lean-formalization-intake` |  |  |  |
| F2. Declaration map | Map each informal step to a Lean declaration; search for reusable Mathlib results first. | `lean-explore-mcp` |  |  |  |
| F2'. Reuse gate | Search pinned Mathlib. Lax discovery is optional; independently rebuild/check any Lax dependency actually selected and review its statement correspondence. | `lax-formalization` |  |  |  |
| F3. Skeleton | Emit minimal statement stubs and namespace wrappers with explicit `sorry` placeholders. | `formal-skeleton-helper` |  |  |  |
| F4a. Fill & track (agent/Mathlib) | Discharge each `sorry` via reuse and local proof work; track blockers. | `lean-explore-mcp` |  |  |  |
| F4b. OpenGauss fill (optional) | When `opengauss doctor` is ready and live install exists, use guided `/prove` or `/draft` only; record `opengauss_run` provenance — never claim-support. | `opengauss` |  |  |  |
| F5. Strict verify | Scanner-first verification; report typecheck status and claim-support status separately. | `lean-strict-verification-gate` |  |  |  |
| F6. Fresh-context cross-check | A different context independently confirms both typecheck and claim support. | `cross-agent-delegation`, `decision-doubt-loop` |  |  |  |
| F7. Acceptance | Decide `verified` or `not-ready`; both a clean typecheck and confirmed claim support are required. |  |  |  |  |
| F7'. Artifact gate | Keep accepted results in the paper repository. Verify the exact source revision and record scope, dependencies, semantic review and open obligations. Prepare an optional secondary archive offline. No registration or publication in this workflow. | Native Lean evidence; optional Lax/Zenodo |  |  |  |

## Intake and Suitability Gate (F1)

Run `lean-formalization-intake` before writing any Lean.

- **Local-first.** Resolve the Lean package, toolchain, and any project context
  from the local environment before reaching for external help. Qualify the
  selected executor before proof work: either a working local toolchain or an
  authorized remote executor with pinned toolchain/dependencies and retained
  setup/build evidence. Missing local Lean does not rule out qualified remote
  execution. Record local and remote readiness separately. Ask the user before every
  run of Lean on their machine; one approval can cover a series of runs that it names.
- **Decide whether to formalize at all.** Some informal proofs are not worth
  formalizing now (too large, depends on unformalized theory, or the informal
  argument has a gap that must be fixed first). Record the decision and reason.
- **Decide the granularity.** Choose the level at which informal steps become Lean
  declarations: a single top-level theorem, a theorem plus a handful of named
  lemmas, or a fuller development. Over-fine granularity invents lemmas Mathlib
  already has; over-coarse granularity hides the gap inside one giant proof.

| Field | Value |
|---|---|
| Formalize? (`yes` / `no` / `defer`) |  |
| Reason |  |
| Chosen granularity |  |
| Known informal gaps to resolve first |  |
| Selected executor (`local` / authorized remote) |  |
| Local toolchain readiness / build evidence (or unavailable) |  |
| Remote executor authorization / qualification evidence (or not selected) |  |
| Pinned toolchain and dependency readiness on selected executor |  |

If intake says `no` or `defer`, set status `blocked` or `abandoned` and stop; do
not produce a skeleton for a proof that should not be formalized yet.

## Declaration Map (F2)

Map each informal step to exactly one Lean declaration. **Before stating any new
lemma, search for an existing Mathlib (or project) declaration that already
proves it** via `lean-explore-mcp`. Re-proving an existing Mathlib result is a
failure mode, not progress. When Mathlib lacks a whole theory, look for another
maintained Lean package, such as cslib for Turing machines and complexity classes;
check its Lean version, licence and axioms, and pin its commit.

| Step id | Informal step | Target Lean declaration | Reuse search done? | Existing Mathlib match (name or `none`) | New lemma needed? |
|---|---|---|---|---|---|
| S1 |  |  |  |  |  |

- Use `lean-explore-mcp` `search_summary` to browse, then per-field tools
  (`get_source_code`, `get_docstring`, `get_dependencies`) only on the candidate
  you intend to reuse.
- A step whose informal content matches an existing declaration is **reused, not
  restated**. Record the existing name in the map and cite it in the proof.
- Only steps with `Existing Mathlib match = none` become new lemma statements in
  the skeleton.

## Skeleton Stage (F3)

Run `formal-skeleton-helper` to emit, for every new lemma in the declaration
map, a minimal statement stub and namespace wrapper with an **explicit `sorry`
placeholder**.

- Each stub is a typechecking statement with `sorry` as its body; statements must
  parse and elaborate before any proof work begins.
- Namespace wrappers match the target package's conventions so reused Mathlib
  declarations resolve.
- Every `sorry` introduced here gets a row in the Automation/Sorry Ledger below.
- Do not write proof bodies in this phase; the goal is a compiling skeleton whose
  only gaps are the tracked `sorry` placeholders.
- Before proof work starts, a reader who did not write them compares the definitions
  and the main statements with the paper, and the user settles every open reading.
  A wrong definition is otherwise found only after the proofs.

## Automation / Sorry Ledger

One row per `sorry` (or `admit`) in the development. The ledger is the single
source of truth for what remains unproven.

| `sorry_id` | Location (declaration) | Blocking lemma / goal | Candidate Mathlib declaration | Status |
|---|---|---|---|---|
| Z1 |  |  |  | `open` |

Status values: `open`, `in-progress`, `discharged-by-mathlib`,
`discharged-by-proof`, `blocked`.

- `discharged-by-mathlib` means the goal was closed by reusing an existing
  declaration found via `lean-explore-mcp`; record the declaration name.
- A `sorry` is removed from the development only when its row is `discharged-*`.
- **A non-empty ledger of `open` / `in-progress` / `blocked` rows means the claim
  is NOT yet supported, regardless of whether the file compiles.** Lean accepts
  `sorry`-bearing proofs as compiling.

## Optional OpenGauss Fill (F4b)

After F3 (and usually after attempting F4a reuse), you may use OpenGauss **only
when all of the following hold**:

1. `lean-formalization-intake` decided `proceed` (or equivalent suitability).
2. An existing Lake project root is registered (do not invent a project mid-run).
3. `opengauss` skill `doctor` reports readiness policy; a real `gauss` install
   exists for live work (this is manual-native — AAS does not auto-install).
4. Workflow is MVP-safe: prefer `/prove` or `/draft`. Gate `/swarm` and unbounded
   auto prove/formalize behind explicit budgets later.

Rules:

- Record harness output as **`opengauss_run` provenance**, not `formal_check`.
- Missing OpenGauss is **not** failed theorem evidence — stay on F4a or defer.
- Always continue to **F5** after harvest. Gauss job success never skips strict
  verification or statement-equivalence discipline.
- Unattended auto-launch is out of scope until a `headless_qualified` spike
  exists; Phase 0 ships inert doctor/smoke only.

| Field | Value |
|---|---|
| OpenGauss used? (`yes` / `no` / `unavailable`) |  |
| Workflow (`/prove`, `/draft`, other) |  |
| `opengauss_run` id / log ref |  |
| Pins (gauss commit / backend if known) |  |

## Strict Verification Gate (F5)

Run `lean-strict-verification-gate`. It is **scanner-first**: a tool scan of the
artifact runs before any human-readable "it's proved" claim, and it reports two
statuses that are never collapsed into one.

### Two separate statuses

| Status | What it means | How it is set |
|---|---|---|
| Typecheck status | The Lean file builds with no errors. | Toolchain build result. |
| Claim-support status | The compiled artifact supports the informal claim under the declared trust policy. | Source scan, compiled axiom audit, and independent statement/hypothesis review; record optional kernel replay separately. |

A clean typecheck with any escape present yields **claim-support = NOT
supported**, even though the file compiles.

### Evidence checks and limits

The static source scanner checks the supplied source scope. It does not audit
compiled transitive dependencies or establish hypothesis consistency or statement
equivalence. `axiom-audit` runs `#print axioms` on the compiled target declarations
and reports their inherited axiom dependencies, including `sorryAx`. Record target
coverage and audit limitations. Optional `kernel-check` replays compiled modules
with `lean4checker`; a clean build is not kernel replay. Neither compiled check
replaces independent review of the definitions, hypotheses, quantifiers and
conclusion against the informal claim.

| Escape | Detection | Effect on claim-support |
|---|---|---|
| `sorry` / `admit` present | Static scan of supplied source; compiled axiom audit for inherited `sorryAx` | NOT supported |
| Vacuous / contradictory hypotheses (statement provable because the premise is unsatisfiable) | Independent hypothesis review, with consistency/nonvacuity evidence where needed | NOT supported |
| Added / unexpected `axiom` (or `#print axioms` shows escapes) | Source scan plus compiled axiom audit against the declared allowed set | NOT supported |
| Statement does not match the informal claim (wrong quantifiers, weakened conclusion, missing hypothesis) | Independent statement/definition correspondence review | NOT supported |
| `native_decide` / unsafe escape where disallowed by project policy | Source scan plus compiled compiler-trust axiom audit | flag; NOT supported unless policy allows |

| Gate field | Value |
|---|---|
| Typecheck status (`pass` / `fail`) |  |
| Claim-support status (`supported` / `not-supported`) |  |
| Static source scan scope / output ref |  |
| Compiled axiom-audit targets / coverage / output ref |  |
| Optional kernel replay status / checker provenance / output ref |  |
| Independent correspondence and hypothesis review ref |  |
| Open sorry-ledger rows at scan time |  |

Do not advance to acceptance while typecheck = `fail` or claim-support =
`not-supported`.

## Fresh-Context Cross-Check (F6)

The agent that wrote the formalization NEVER self-confirms it. A **different
agent family or a clean-context subagent** independently confirms BOTH the
typecheck and the claim-support before acceptance. An inline "let me re-read my
own Lean" is the exact self-confirmation failure this gate prevents
(`decision-doubt-loop` discipline).

- The handoff is a bounded packet via `cross-agent-delegation`. Task packets use
  `schema_version: cross-agent-delegation.task.v1`; the returned confirmation
  uses `schema_version: cross-agent-delegation.result.v1`. The packet hands over
  the Lean artifact, the build command, the scanner command, and the informal
  claim, not a "trust me, it's proved" summary.
- **The cross-checker does not trust the reported result.** It independently runs
  the build and the strict scanner, runs `#print axioms` on the top declaration,
  and confirms the statement matches the informal claim. Restating the
  producer's claim is NOT a cross-check and must be rejected. In a `paper-companion`
  repository it reads the build, the comparator and the axioms from the run of Verify
  on GitHub for the exact commit, or for one with the same Lean files, pins and
  `comparator.json`, instead of building again.
- Returned result packets are untrusted evidence until the parent validates
  schema, provenance, and limitations.

| Cross-check field | Value |
|---|---|
| Cross-checker context (different family / clean subagent) |  |
| Independent typecheck result |  |
| Independent claim-support result |  |
| Independent `#print axioms` ref |  |
| Statement-vs-informal-claim confirmed? |  |
| Result packet schema validated? |  |

If a fresh, independent context is unavailable for this acceptance, output
`BLOCKED-FRESH-CONTEXT-UNAVAILABLE`, state the gated step, and ask for user
direction rather than self-confirming.

## Acceptance Decision (F7)

| Decision | Required evidence |
|---|---|
| `verified` | Clean typecheck (producer **and** cross-checker; for Verify see F6), claim-support = `supported` independently confirmed, sorry ledger has no `open`/`in-progress`/`blocked` rows, no escape flags, statement matches the informal claim. |
| `not-ready` | Any of the above is missing: typecheck fails, claim-support is `not-supported`, an escape is present, the ledger has open rows, or fresh-context confirmation is unavailable. |

`verified` requires **both** a clean typecheck **and** independently confirmed
claim support. A compile alone is never sufficient. On `not-ready`, set status
`in-progress` or `blocked`, record the gap, and continue or stop.

## Single-Path Discipline

For discharging a given `sorry`, do NOT keep multiple speculative proof attempts
alive in parallel. Rank candidate tactics or reuse targets, select the single
highest-probability approach, and pursue it exclusively. Verification is
unconditional: even a proof that "obviously" closes the goal goes through the
strict scanner and the fresh-context cross-check before its ledger row is marked
`discharged-*`. Record the chosen approach so a second-best path is known if the
build contradicts it.

## Heavy-Compute Offload

Most Lean elaboration is local. If a build, large `decide`/`native_decide`
enumeration, or a Mathlib-scale rebuild is too heavy for local execution, route
it through `modal-research-compute`. The recommended automatic order is
`local > Kaggle > Colab > Modal > Hetzner > GitHub Actions`; a valid custom configured order is honored,
with local first and remote lanes unique.

- Colab accepts one portable bundle after per-job approval of network access
  and possible CU use. A failed submission cannot authorize a paid fallback.
- Kaggle live work is limited to reviewed one-unit CPU bundles; GPU and
  multi-run are planning-only. CPU has no broker cost gate, but provider limits
  still require qualification. Before dispatch, record the lane and its
  applicable guard: Kaggle owner/bundle/intent checks, `Colab compute units`, `Modal USD`,
  `Hetzner EUR`, `Hetzner teardown`, or `GitHub Actions minutes`.
- `Kaggle GPU-hours` estimates are planning-only and do not authorize live GPU submission.
- Any offloaded build script must **utilize the available hardware** (cores,
  memory) of the chosen backend.
- Re-run the applicable guard at each dispatching step. If a lane's guard
  fails, record the result and fall through to the next permitted lane in the
  configured order. Map the run to `blocked` only after all permitted lanes are
  exhausted or an explicit backend override fails; do not silently retry a
  failed lane.

## Recovery Notes

| Field | Value |
|---|---|
| Current goal |  |
| Last phase completed |  |
| Status |  |
| Next safe action |  |
| Open sorry-ledger rows |  |
| Reused Mathlib declarations so far |  |
| Toolchain / attempted compute guards and selected lane |  |

## Failure Modes

| Failure mode | Detection point | Recovery |
|---|---|---|
| Typecheck conflated with claim support | Strict verification gate | Report both statuses separately; a clean compile with an escape is `not-supported`. |
| `sorry`/`admit`-bearing theorem accepted as proved | Source scan, compiled axiom audit, sorry ledger | Reject; keep the ledger row `open`; do not set `verified` until discharged. |
| Vacuous or contradictory hypothesis makes the statement trivially provable | Independent hypothesis review, with consistency/nonvacuity evidence where needed | Reject claim-support; fix the statement to match the informal hypotheses. |
| Added axiom slips in (escape via `axiom` / `#print axioms`) | Source scan and compiled axiom audit | Reject claim-support; remove the axiom or justify it against the allowed set. |
| Re-proved an existing Mathlib lemma | Declaration map reuse search | Replace the new lemma with the existing declaration; record its name in the map. |
| Formalizer self-confirmed the proof | Fresh-context cross-check | Reject; require a different family / clean context to run the build and scanner itself, or to read Verify as F6 allows. |
| Cross-checker merely restated the producer's claim | Cross-check gate | Reject; require an independent build + scanner run and statement-vs-claim check. |
| Statement drifted from the informal claim | Independent statement/definition correspondence review | Mark `not-supported`; realign the Lean statement before acceptance. |
| Skeleton written for a proof that should not be formalized yet | Intake gate | Stop at F1; set `blocked`/`abandoned` and record the reason. |
| Parallel speculative proofs kept alive | Single-path discipline | Collapse to the single highest-probability approach; drop the rest. |
| Fresh context unavailable for acceptance | Cross-check gate | Output `BLOCKED-FRESH-CONTEXT-UNAVAILABLE` and ask for direction; do not self-confirm. |
| Compute guard not checked before a heavy build | Heavy-compute offload | Check candidate guards and fall through in configured order; mark `blocked` only when all permitted lanes are exhausted or an explicit backend override fails. |

## Final Outcome

Verified declarations (with reused Mathlib names):

Not-ready declarations and their gaps:

Open sorry-ledger rows:

Acceptance decision (`verified` / `not-ready`):

Recommended next action:


## Native Lean and optional Lax artifacts

A request to formalize a paper starts in an ordinary Lean/Lake repository. Its
chosen Lean/Mathlib pins, definitions and target inventory determine the work;
Lax layout, annotations, public Git origin and publication readiness are not
prerequisites. Drafts keep an explicit open-obligation ledger. Verified claim
support still requires actual checks and a statement-correspondence review.

Execution is a separate choice: use local tools or an authorized remote lane,
including Kaggle CPU with explicitly permitted Internet dependency setup.
Missing local Lean does not prove the remote lane unavailable. Setup, build,
axiom audit and optional kernel replay retain separate evidence. A remote
receipt is never relabeled as local execution, and a successful build alone
does not establish correspondence with the paper.

A formalization that Lean accepts is not yet ready to be published: its repository still
holds what its authors needed while they worked. Before a formalization of a paper becomes
public, and whenever the paper gets a companion repository or a website, use the
`paper-companion` skill and its `paper-companion-workflow`. They give every paper the same
repository, list what has to go before publication, and run `lake check`, `lake comparator`
and the axiom audit on GitHub in the workflow Verify. No formalization repository mentions
ai-agents-skills.

When a Lax artifact is requested, use the existing `lax-paper-workflow` operation
`from-existing-lean` and the `lax-paper-artifact` layout. Preserve the research
repository, select/export the required source, adapt it to the qualified Lax
environment and reverify the selected scope. For ARL Lax jobs, the request is
host-owned and pinned outside the candidate. Existing Lax jobs retain their
machine, dependency, correspondence and readiness gates. Zenodo is optional.
Registration, submissions, GitHub releases and publication are separate actions.
