# Writing Style Settings

This is the canonical, general writing-style policy for reusable writing tasks.
It applies to writing-producing workflows unless a higher-priority instruction,
project rule, or approved domain overlay says otherwise.

## Scope

Use this policy for drafts, research notes, reports, reviews, digests, role
prompts, summaries, and other user-facing prose. Code style and repository
conventions still come from the target project first.

## Precedence

Apply writing instructions in this order:

1. active system, developer, project, and user instructions for the current
   task;
2. accepted current-task style additions that do not conflict with higher
   priority instructions;
3. skill-specific task instructions;
4. active domain overlays;
5. this general policy;
6. approved reusable session additions mapped to stable active requirement IDs.

Persisted but unapproved session candidates are not active policy.

## Project Settings

At the user's request, a project may change a default or make an exception to
a rule of this policy or its overlays. For example, the user may ask to
emphasize a term both in the overview and at its formal definition, or to keep
a co-author's italic run-in labels in a proof overview.

Check the project's authorized settings before writing. A project preference
for how to handle LaTeX comments and superseded text applies to working
drafts. It is separate from the writing strategy for a document or section.

When drafting or substantively revising LaTeX source, if both choices are
missing and the workflow calls for a strategy choice, invite a comment
preference in the same open question. Wait for the strategy alone. A missing
comment preference never delays writing. Apply `preserve-in-drafts` by default.
Use `no-comments` only with the user's explicit approval. Do not ask about
draft comments for other formats, review alone, compilation or mechanical edits.

Record a requested exception with the affected rule, authority, reason,
approver, scope and date. A recorded setting is a project instruction under
item 1 of Precedence, and a later instruction from the user takes precedence
over it. Keep a section-specific change scoped to that section.

When authorized, keep one JSON file per project outside the manuscript
repository under `~/.local/share/ai-agents-skills/writing-projects/` or
`%LOCALAPPDATA%\ai-agents-skills\writing-projects\` on Windows. Otherwise keep
the settings in session context. Validate the record against
`project-settings.schema.json` beside this installed policy. The repository
source is `canonical/schemas/writing-style/project-settings.schema.json`.
Use `comment_policy_source` of `user` for an explicit choice and `default`
for the fallback. Preserve other recorded settings.

## Activation

Every writing-producing workflow must identify the active style profile before
final prose is delivered. A finalizable workflow must record at least
`style_profile_ref`, `policy_hash`, `active_overlays`, `active_requirement_ids`,
and `style_applied`.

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

For an untitled draft retain its task-local
reference and bind it to the main file when known. A chapter included by a
master inherits that document's choice. If two masters give a shared fragment
conflicting instructions, ask which delivery is being revised. Preserve the
reference on a confirmed rename. Bind overrides to a section label or unique
heading path and record the revision where the override began. Check the
reference again if headings change.

Keep previous decisions when the user changes a choice. Other working records
use `strategy_record_ref`. The user may change the choice for one section
without changing other sections or documents.

The optional [LaTeX writing strategy sheet](../templates/latex-writing-strategy.md)
contains a blank form, a reader workflow and two filled comparisons. Use the
quick reference above when the template is absent. Offer the full examples
through the existing writing artifact profile if requested. A selection does
not install software or grant access to sources.

## Context To Inspect

Before drafting or revising, inspect the relevant draft, notes, source material,
prior examples, templates, house style, venue instructions, and supplied
formatting constraints. If expected context is absent, say so and state the
assumption instead of inventing a house style.

When suggesting a revision, inspect the text around it and the rest of the
document for the same idea or term, and report the consequences of the change
together with the suggestion: passages it would repeat or contradict, terms it
would use before their definition or definitions it would make redundant,
transitions or cross-references it would break, and agreed structure it would
disturb. Give the follow-up edits for each consequence, so the whole change
can be approved at once. If a change has no such consequences, say so and say
what was checked.

When proposing a wording change, show the whole paragraph with the change
applied, not only the changed sentence: a sentence is judged in its context.

In a document with several authors, check who wrote a passage before editing
it, with `git blame` for text tracked in Git or the corresponding command for
text tracked in another version-control system. Correct only the faulty part
of a mathematical, logical or grammatical error when the correction preserves
the claim. Even for a suspected error, get the user's explicit approval before
changing a frozen claim, hypothesis, conclusion, scope or caveat. Any other
edit to another author's text also needs the user's approval.

## Claim And Evidence Discipline

Keep claims separate from evidence, assumptions, caveats, and open gaps. Do not
make unsupported claims sound more certain. Preserve caveats unless the user
explicitly asks to change them.

Before substantive drafting or rewriting that could change an argument, extract
the atomic claims and map each substantive claim to its support. Freeze the
claims that must remain unchanged and list any claims that the author allows to
evolve. After revision, audit every added, removed, strengthened, weakened, or
unsupported claim, together with every change to a caveat or support mapping.
Remove unsupported additions or obtain explicit acceptance for them. A revision
is not ready until its caveats and limitations still match the intended
argument and the claim-level changes are visible.

Do not present a proposal without clear, concrete evidence. Support every
proposed change, and every claim in a review, report, or reply, with a verbatim
quotation identified by its line or page, a receipt, or command output, for
example the exact text to be changed and the text that motivates the change.
Treat any unsupported claim as unverified.

Purely mechanical edits that cannot alter a claim, such as correcting a typo or
normalizing whitespace, do not require a claim ledger.

## Audience And Purpose

Choose wording for the reader and task. Prefer direct explanations over
decorative phrasing. Keep background only when it helps the reader understand
the contribution, decision, or result.

## Structure

Organize prose so the reader sees the purpose before the details. Use headings,
short paragraphs, and local transitions where they reduce ambiguity. Avoid
duplicated explanations and unused definitions.

Give each paragraph one main job. A paragraph break should mark a new step in
the explanation rather than serve as decoration.

## Sentence-Level Defaults

Use short, precise sentences. Prefer common terminology over private names. When
a non-common concept is necessary, define it before first use and explain its
role briefly.

Do not end a sentence with a clause that comments on its content instead of
adding to it, such as ", highlighting the importance of ...". State the
specific consequence, or drop the clause.

Make every sentence add something. Cut a sentence that only restates the one
before it, and a sentence that neither supports the argument, states the role
of a statement, nor helps the reader to the next step. Do not introduce a
concept and then introduce it again in other words. When two phrasings are
equally precise, use the shorter.

Prefer verbs to nominalizations: "we prove", not "we provide a proof of"; "the
algorithm runs in", not "the running time of the algorithm is". Do not put
"very" or "quite" before a technical adjective.

Do not begin a sentence with a bare "This" as its subject; name what it refers
to, as in "This lemma", "This construction", or "This bound". The closing
formula "This completes the proof." is the one exception.

Use at most one hedge in a sentence: "it is not hard to see that one can
readily verify that ..." stacks two.

Do not restate in words what a formula beside it already says, and do not open
two consecutive sentences with the same word.

## Reuse Before Inventing

Do not reinvent what already exists. Before naming a concept, choosing
notation, or writing out an argument, search the sources closest to the topic,
such as the works the text builds on and the most closely related prior work.
When a concept already has a name there, use that name and the wording those
sources usually use, and do not define a new term or a synonym for it. When a
published result, definition, construction, or method already gives what is
needed, cite it and use it instead of deriving it again. Include a new proof
of a published result only for a stated reason, such as a known gap in the
published argument. Coin a new term only when no existing one fits, and then
define it once and say why it is needed.

Cite the work itself, as in [3]. Add a locator, as in [3, Theorem 2.1], only
when the reader needs it to check a step: when an argument relies on a
specific statement that the text does not restate. History, motivation,
credit for an idea, definitions and terminology take a plain citation.

## Grammar And Scope

An opening participial phrase must modify the grammatical subject of its main
clause. If the intended actor differs, replace the phrase with an explicit
clause; otherwise the sentence attributes the action to the wrong object.

Use commas to distinguish a nonrestrictive clause from a restrictive clause.
Set off information that can be removed without changing the referent, and do
not set off information that selects the referent. Determine the distinction
from meaning rather than mechanically from `that` versus `which`. Insert a
comma when its absence would make scope ambiguous or place two mathematical
symbols next to one another without a readable boundary.

Choose `a` or `an` by the pronunciation of the following word, symbol,
abbreviation, or initialism, not by its first written letter.

## Research-Paper Sentence Openings

For research papers, research notes, reports, and reviews, write full
grammatical sentences. Avoid command-style sentence openings such as "Set",
"Put", "Define", "Choose", "Write", "Consider", "Apply", "Observe", "Denote",
"Take", "Fix", "Say", "Project", "Work", or "Relabel" when a declarative
sentence gives the same meaning. Standard discipline-specific setup or reminder
openings, such as "Let ... be ...", "Suppose ...", "Assume ...", and
"Recall ...", are allowed when they are the clearest form.

In particular, do not open a sentence with "Write"; prefer "Let ..." or a
declarative sentence, and use "Set", "Denote", or "Observe that" only when no
declarative sentence is as concise.

## Formatting Defaults

Use formatting only when it helps scan or verify the content. Keep lists
parallel. Prefer inline equations or identifiers unless display formatting is
needed for readability or mathematical importance.

## LaTeX Source Preservation And Line Discipline

These rules apply to every writing workflow that creates or edits a `.tex`
file, regardless of subject, genre, template, or downstream venue.

Never place prose from more than one complete sentence on the same physical
source line. A single sentence may occupy one source line or span several when
emphasis or readability requires it. Apply the same line discipline to active
prose and prose preserved inside LaTeX comments. This is a source-code rule
only: it does not control line wrapping, sentence layout, or pagination in the
generated PDF.

Wrapping prose at a fixed width is not a readability reason, so do not
hard-wrap a sentence at a fixed column. Break a sentence across source lines
only at a meaningful boundary, such as between "If ..." and "then ..." in a
statement, or before a display. Such breaks keep the source easy to diff and
search; arbitrary breaks scatter one sentence over several diff hunks.

When revising an existing `.tex` file, do not delete source merely because it
is no longer needed. Comment out the superseded or unused lines and add the
replacement separately, so the previous source remains visible and can be
restored later if needed. Delete content from a `.tex` file only when deletion
is genuinely necessary for the requested result. This content-preservation
rule does not prohibit deleting a whole unnecessary file; file deletion remains
subject to the ordinary scope and safety rules for filesystem changes.

Comment preservation applies to working drafts. A camera-ready or submission
source carries no LaTeX comments, not even preserved superseded text: before
delivering such a source, remove the comments, and rely on version control to
keep the earlier text.

Only an explicit `no-comments` choice under Project Settings permits removing
draft comments and deleting superseded source as a matter of course. In that
case, rely on version control for the earlier text. The rule
for camera-ready and submission sources does not change. A `%` that only ends a
line to suppress a space is not a comment for these rules.

Author-note and to-do macros count as comments here. Before delivering such a
source, remove each note together with its macro call rather than only
switching the macro off, and check the compiled PDF for leftover notes. A macro
that marks a change, such as one for added or deleted text, wraps paper text:
remove the macro, keep the text the author's decision leaves, and ask the
author about any change not yet decided.

Removal, rather than comment preservation, is mandatory when confidentiality,
privacy, security, licensing, anonymization or redaction, or unsafe executable
content requires it. Remove only the affected content and preserve the
remainder when doing so is safe.

## Uncertainty And Gaps

State material assumptions, unchecked evidence, and blocked inspection. Use
`incomplete analysis` when material scope remains uninspected.

When reporting a problem in the source of a typeset document, check the latest
PDF the user has received, and label the problem as visible in that PDF or as
source-only. For a visible problem, give the page and the margin line number;
if the PDF has no line numbers, say so and give the page.

## Session Updates

When the user gives a new durable writing requirement, apply it to the active
task if compatible with higher-priority instructions. Capture it as a
`pending record` with source phrase, normalized rule, scope, conflicts, approval
state, and proposed destination. Do not promote it into canonical policy without
explicit approval.

## Domain Overlays

Domain overlays may add or specialize this policy. They must not silently weaken
hard general rules. Any override must record the authority, reason, approver,
and target scope.
