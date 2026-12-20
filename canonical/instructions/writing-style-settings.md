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

## Activation

Every writing-producing workflow must identify the active style profile before
final prose is delivered. A finalizable workflow must record at least
`style_profile_ref`, `policy_hash`, `active_overlays`, `active_requirement_ids`,
and `style_applied`.

## Project Settings

At the user's request, a project may change a default or make an exception to
a rule of this policy or its overlays. For example, the user may ask to
emphasize a term both in the overview and at its formal definition, or to keep
a co-author's italic run-in labels in a proof overview.

Before the first writing task in a project, look for its settings record. If
the record is missing or does not say how to handle LaTeX comments and
superseded text in working drafts, ask the user only that question before
writing, and record the answer. If the user gives no answer, apply and record
the default for comments, and leave the other recorded settings in force.

Record any other change or exception when the user asks for it: name the rule
it affects, and record the authority, reason, approver, target scope, and date
of the override.

Keep one JSON file per project outside the manuscript repository, so that
co-authors and shared editors such as Overleaf do not receive it: under
`~/.local/share/ai-agents-skills/writing-projects/`, or
`%LOCALAPPDATA%\ai-agents-skills\writing-projects\` on Windows. Check the file
against `canonical/schemas/writing-style/project-settings.schema.json`. A
recorded setting is a project instruction under item 1 of Precedence; a later
instruction from the user takes precedence over it, and the record is then
updated.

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
text tracked in another version-control system. If another author's text
contains a mathematical, logical, or grammatical error, rewrite or correct only
the faulty part. Any other edit to another author's text needs the approval of
the user as project owner.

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

Comment preservation in working drafts is a default: a project's settings may
instead keep no comments in its working drafts and delete superseded source,
relying on version control for the earlier text; see Project Settings. The rule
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
