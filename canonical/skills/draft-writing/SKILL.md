---
name: draft-writing
description: Use when drafting, rewriting, polishing, or revising prose while preserving author intent by tracking claims, evidence, caveats, and revision deltas.
metadata:
  short-description: Claim-preserving draft writing workflow
---

# Draft Writing

Use this skill when the user wants help with a draft, section, report, article,
paper prose, grant text, response letter, or other writing where the wording may
change but the intended claims must stay controlled.

Do not use this as an AI detector. This is a procedural workflow for preserving
claims through drafting and revision.

For a mathematical manuscript, apply the checks under Signs Of Unchecked Or
Machine-Written Text in `math-manuscript-style.md` in every drafting and
revision pass, without waiting for the author to ask. If that file or section
is unavailable, say so and do not reconstruct the checks from memory.

A request to make text read less like machine-written text is a writing-quality
request: apply the active style rules, the claim audit and those checks. Do not
estimate how machine-like the text is. By default, do not use a detector's
score, add errors, slang, inconsistencies or look-alike or invisible
characters, cycle synonyms, paraphrase in bulk, or remove a watermark; if the
author asks for one of these, state its risk first and then follow the
author's decision.
Never invent details that are not in the draft, help evade similarity checks,
or hide a use of AI that the venue requires to be disclosed, whoever asks.

## Trigger Examples

- draft this section from notes
- rewrite this paragraph without changing meaning
- polish this draft but keep my claims intact
- compare two draft versions for claim drift
- identify unsupported claims before revising
- turn this outline into prose while tracking claims

For paper/book review requests, use the relevant review workflow unless the
user is asking to rewrite or prepare draft text.

For a request to write a Mathematical Reviews/MathSciNet or zbMATH
bibliographic review, load `mathscinet-zbmath-review-style.md` before drafting
or finalizing the review. This is a writing route, not the ordinary
referee-style `paper-review` route. The request does not by itself imply that
the item was supplied by either service. Do not require a provenance
declaration or stop before content access unless the user states, or the
artifact itself indicates, that it is service-supplied.

If `mathscinet-zbmath-review-style.md` is unavailable in the current install,
disclose the missing style guidance and do not claim service-format compliance.
Do not reconstruct it from memory.

## Strategy Choice for LaTeX Prose

<!-- latex-strategy-quick-reference:start -->
Before writing a first draft or making a substantive revision of LaTeX prose,
look for the user's current choice for this document and section. This applies
to reports, papers, chapters and fragments, including prose authored inside
another workflow. A task limited to reading, reviewing an existing document,
copying, compiling or a verified mechanical correction uses its existing route.
Continue to apply the general, LaTeX, domain, personal, project and venue rules
in scope, and disclose any required instruction you could not check.

1. Use an explicit choice immediately. Otherwise ask once before drafting, for example
   “How would you like to write this document? If you have a model text, what
   would you like to learn from it?” Keep the question open through the final
   message. A free-form answer must be welcome. If you offer examples, explicitly
   invite another or a combined approach. A yes/no prompt or a menu without that
   invitation fails this intake. Ask only for what is missing. A reference alone
   supplies a comparator. “Follow its structure” supplies a strategy and
   an aspect. “Write normally” is a complete choice. “Choose and write” lets
   you choose, record a brief reason and proceed. “Suggest options” calls for
   suggestions and a wait for the user's decision. While waiting, inspect the
   sources and audience. Accept custom or combined methods.
   If a working draft also lacks a project preference for LaTeX comments,
   include that optional choice in the same question. Preserve superseded
   source as comments by default. Once the strategy is clear, proceed
   without waiting for a comment preference.
2. Use one private strategy record per document. Its `document_ref` is the
   workflow's stable artifact ID, otherwise the project/workspace identity and
   project-relative main file path. Includes inherit their master's choice.
   Record the revision, audience, prior knowledge, purpose, writing strategy,
   optional comparator and aspect, review choice, section overrides and any
   execution approval reference. In an authorized private work area use
   `writing/<doc-key>/strategy.md`, with the lowercase hex SHA-256 of UTF-8
   `document_ref` as `<doc-key>`. Otherwise keep the record in session context.
   Apply the current user instruction first, then the matching section override,
   then the document choice. An unspecified review choice retains the usual
   workflow checks. Ask only for information you cannot recover.
3. For any review that opens a session or transfers data, respect the approved
   plan for who may receive what in each phase, allowed substitutes, budget
   and repeat conditions. Obtain missing authorization before acting. Reuse an
   existing approval only within its scope. Silence grants none. On revocation,
   stop pending work as possible and report actual transfers and results.
4. If the user selects iterative reader review, each substantive delivery gets
   two fresh readers, independent of the writer, each other and earlier
   revisions. Use an authorized host mechanism. Give both the same approved
   version in reading order with its figures and tables. For every such
   review, bind it to a manifest of the actual source inputs (including local
   styles, bibliography and figures), their hashes, build recipe/engine, PDF
   hash and the hash and scope of the projection the readers receive. If a
   needed input, build or reader is missing, record the affected coverage as
   incomplete. Save both uncoached retellings, applications and quoted points
   of uncertainty before giving the first listed reader the authorized sources
   to check claims. The parent resolves findings against evidence. Repair material issues and repeat on
   the new candidate. Stop when the reading goals and required checks pass
   and the remaining suggestions have reasoned dispositions.
5. Check reuse first. A completed review may carry forward only when a diff
   of all relevant inputs and a comparison of the old and new builds show
   unchanged meaning **and** reading experience, including math, references,
   figures and captions. Record versions, evidence and coverage. A typo can
   qualify after inspection. If layout alters reading, reread the affected
   passage with its context, or the full delivery if the effect cannot be
   bounded. Changed meaning or uncertain equivalence requires the selected
   material-review procedure. Without a valid earlier review there is nothing
   to inherit. Report missing builds, permission or readers and use the native
   partial, blocked or failed outcome as applicable. Never count an interrupted
   reading as a verdict.
6. Before handing over LaTeX prose, inspect the actual source against the
   applicable writing and LaTeX rules, including in a custom or ordinary
   strategy. In particular, split any source line containing two complete prose
   sentences at their sentence boundary. Check the revised lines and affected
   output before recording style compliance.
<!-- latex-strategy-quick-reference:end -->

Use the installed `latex-writing-strategy.md` for the blank form and worked
proof/report comparisons. The quick reference also works in a skill-only
installation. Follow any selected review's existing rules and report missing
overlays or capabilities.

## Core Workflow

1. Define the writing scope and audience.
2. Inspect the local context needed to write in the requested form: current
   draft, outline, notes, source material, prior posts, templates, house style,
   venue instructions, and supplied examples. If expected context is absent,
   say so and state the style/content assumption before drafting.
3. Extract atomic claims from the current draft, outline, notes, or source
   material.
4. Classify each claim as contribution, evidence, assumption, caveat,
   comparison, recommendation, definition, result, limitation, or transition.
5. Map each substantive claim to support: source, experiment, theorem, data,
   author note, prior section, or `missing`.
6. Freeze the intended claim ledger before substantial rewriting.
   - identify the primary claim or contribution
   - list any claim IDs explicitly allowed to evolve during exploratory drafting
   - keep unlisted claims, evidence, attribution, caveats, and support status
     fixed
7. Identify the active writing-style settings before rewriting:
   - follow Project Settings in `writing-style-settings.md` for LaTeX drafts.
     When both choices are missing, include an optional comment preference
     in the strategy question. Preserve superseded source as comments by
     default and proceed once the strategy is clear
   - always load `writing-style-settings.md`
   - load `math-manuscript-style.md` for mathematical, TCS, graph-theoretic,
     formal-proof, Lean-synchronized, or LaTeX manuscript prose
   - record `style_profile_ref`, `active_overlays`, `active_requirement_ids`,
     `session_local_additions`, and `style_applied` in the draft ledger or
     revision map
8. Rewrite for structure, clarity, and style without adding unsupported claims.
9. Audit the revision delta:
   - added claim
   - removed claim
   - strengthened claim
   - weakened claim
   - changed caveat
   - unsupported claim introduced
10. Report remaining gaps before presenting the draft as ready.

Use the installed templates when available:

- `draft-claim-ledger.md` for claim extraction and support mapping
- `draft-revision-map.md` for before/after revision audits
- `writing-review.md` when a separate review phase will recommend revisions

Always apply the installed instruction doc `writing-style-settings.md`. For
mathematical or LaTeX manuscripts, also apply `math-manuscript-style.md`. In
particular, check that concepts are defined before use,
notation is not defined inside statements, unnecessary local terminology is
removed, result introductions explain each statement's role, and long proofs
begin with a clear proof idea.

## Output Rules

- Separate author-provided intent from model-inferred improvements.
- Label unsupported or newly introduced claims instead of smoothing them into
  polished prose.
- Preserve caveats unless the user explicitly asks to remove or revise them.
- Do not generate a blog post, article, report, or other format-matched draft
  before inspecting available prior examples/templates/style artifacts. If the
  repository or workspace has no such artifacts, say that explicitly.
- When making a rewrite, include a short claim-change note if the change is
  substantive.
- For review-driven revisions, close every reviewer comment in the disposition
  table. Acceptance is not required, but every decline or partial adoption needs
  a reason.
- Apply only recommendations accepted by the parent or user. Reviewer output is
  advisory and never edits the draft by itself; use `writing-review.md` for the
  shared recommendation contract.
- For finalizable draft work, record a style block or style record with
  `style_profile_ref`, `policy_hash`, `active_overlays`,
  `active_requirement_ids`, and `style_applied: true`. A bare assertion of
  `style_applied` is not enough when the workflow did not load the policy.
- If material evidence remains unchecked, say `incomplete analysis` before any
  final readiness claim.

## Boundary

This workflow tracks what is being said and whether declared support is present.
It does not independently prove claims true unless paired with verification,
review, citation lookup, tests, experiments, or formal checks.
