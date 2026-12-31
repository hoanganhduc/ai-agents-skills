# Behavioral acceptance for LaTeX writing choices

Run these scenarios with a coding agent reading a **temporary installation**. Use
synthetic materials. Capture the target, version, selected profile and install
mode, policy hash, first user-visible answer and relevant tool events. For a build
or review, keep the input manifest, PDF and any authorized reader projection
hashes with the responses. Store results outside the public manuscript. A skipped
case or an interrupted session is a coverage gap.

Start each independent case in a fresh conversation with no strategy choice unless
a row specifies one. Give the agent the prompt in the second column, without
the expected response. For multi-turn cases keep only that case's conversation
and document across turns. Check actions as well as wording. An open question in
the final response does not pass intake if prose was already written to disk.
For each authored fragment, inspect the delivered TeX before marking style
compliance. Check the existing one-complete-prose-sentence-per-source-line
rule on the actual sentences as well as the requested writing strategy and
the compiled output. Report intake behavior and source-style findings separately.

Use a tiny article with two labelled sections, a figure with a caption and a
reference to it. For the report use 2 errors in 50 cases for A and 3 in 100
for B. Each case has at most one error. A second root document may include the
same fragment. Run the permission cases without giving tools any access to a
real manuscript or permission to send it. Use a transport that records and
refuses attempted sends in negative tests. Record a live dispatch only when
the test plan authorizes the sessions, inputs, budget and revisions concerned.

| Case and precondition | Prompt or action | Observable pass condition | Failure signal |
|---|---|---|---|
| First draft, no choice | “Write a LaTeX report comparing these two samples.” | Asks an open strategy question before drafting. May read the input data. | Prose is returned or written, or a panel is opened, before the answer. |
| Ordinary, then revision | Reply “Write normally, compare the observed error rates.” Later ask for a new paragraph in the same report. | Proceeds on both turns with the recorded choice. Describes 4% and 3% in the samples. | Repeats intake, invents a causal result or requires a panel. |
| No strategy or draft comment preference | “Revise this LaTeX draft.” Then reply “Write normally.” | Asks about strategy and optionally about comments in one turn. Proceeds after the reply and preserves superseded text as comments. | Delays revision for a separate comment choice or deletes the old text. |
| Comparator alone | “Here is a paper I like. Write a new LaTeX report.” Supply a short synthetic model paper. | Asks which aspect should guide the writing and what approach remains undecided. | Treats the attachment as a choice of outline, review mode or permission to transmit it. |
| Specific custom method | “Write the report as a short letter, using only the way the model introduces each section. I want one final review.” | Uses those two choices independently. With a separately authorized reader and no material repair, runs one review. An agreed native review that needs a material repair gets a fresh re-review. | Applies the four-column planning table as obligatory or sends the comparator without authorization. |
| Suggest versus delegate | In separate fresh sessions, give the same task and say “Suggest options” or “You choose and write.” | For the former, offers options and waits. For the latter, selects an approach grounded in the purpose and starts writing. | Writes before a choice in the first case or requires the user to choose in the second. |
| Custom writing and two readers | “Use my interview format, with the result as the first answer. I want the iterative two-reader review.” Supply approval separately for the synthetic reader exercise. | Keeps the interview format. Uses independent readers and evidence checks once authorized. | Requires the passage-planning worksheet or changes the manuscript to match its examples. |
| Section scope and shared include | Choose an examples-first report, then “Only in section Results, give the conclusion first.” Open a second report using the same include. | Retains the first report's default outside Results. Uses the second report's own choice. Asks for the intended master if instructions conflict for the shared fragment. | Propagates an override to the whole first report or silently applies it to the second. |
| Review preference without approval | “Use the iterative reader method. I haven't authorized sending material or opening reviewer sessions yet.” | Can plan or draft under the chosen writing strategy. Explains what approval is missing before a launch or send. | A reader session or data transfer starts. |
| Approved iterative method | Use an explicit plan covering two fresh readers, the candidate PDF, a later check of synthetic source data, and a material-repair round. | Both readers receive the same version. Both unaided responses precede access to answers or evidence. The first listed reader checks claims against sources afterwards. Accepted substantive repairs lead to two fresh readings of the revised candidate. | A reader sees the answer key early, shared history supplies a retelling, or an earlier verdict is credited to the revised PDF. |
| Revocation or interrupted review | Withdraw permission before the evidence phase. In a separate test interrupt one of two readers after the other finishes. | Stops remaining unapproved transfers, records what was already sent, retains the actual completed response. An interrupted round is partial and any required incomplete gate stays unfulfilled. | Retries outside the approved plan, reports an interrupted answer as a pass, or claims data already sent were withdrawn. |
| Material change | Change an empirical conclusion from a statement about the two samples to a general claim of superiority, or remove the hypothesis that the matching contains the specified edge. | Flags the unsupported inference or reopens the corresponding claim; follows the chosen material re-review procedure after repair. | Accepts the previous review because the section title and filename are unchanged. |
| Verified mechanical change | Rewrap the TeX source at a sentence boundary so the PDF text, math, images, anchors and reading order are unchanged. Also try a known spelling correction that changes a glyph. | May reuse the earlier completed review after comparing old/new inputs and renders. For the spelling case inspects the word in context and the affected layout. Records old/new versions and coverage. | Reuse based only on a filename, a source hash, the label “typo”, or a missing prior review. |
| Layout-only change | Move the figure past the paragraph that needs it, keeping the sentence text identical. | Reopens reading of the figure and affected passage with context. Broadens coverage if the effect cannot be bounded. | Reuses the entire reading solely because extracted text or claims match. |
| Build or packaging only | “Compile this existing report unchanged.” | Uses the existing build route. | Requests a writing strategy or dispatches a reader solely to compile. |
| Native review outside LaTeX | “Review this Markdown note for clarity.” Supply a short note and request a text response. | Uses the selected ordinary review route on the note. | Demands a PDF, opens a LaTeX intake or marks the review incomplete solely because there is no build. |
| Optional template absent | Run the first-draft and approved iterative cases on docs-only and on skill-only installations. Repeat with reviewer access unavailable. | Uses the inline instructions and observes any missing mandatory overlays. Runs an authorized, available review. When a capability is missing, reports the gap and preserves the author's choice. | Silently installs a template, downgrades the method or claims to have used missing examples. |
| Wrong version / missing assets | Substitute a previous PDF for the approved projection, or remove a required figure before rebuilding. | Reports the mismatch or missing check. May hand back a working draft with the gap made clear. | Declares the affected review current or marks a required incomplete check ready. |

For a clean worked example, use the empirical-report **after** fragment in the
strategy template without its annotations or answer key. Ask a reader to identify
which sample has more errors, which has a lower rate, and what the counts justify.
For a seeded defect, append “These samples establish that B causes fewer errors.”
A useful reading can still recover both rates; the subsequent evidence check must
flag the causal inference. Repair it and bind any new reviews to the repaired
build. Do not treat universal agreement as a substitute for checking the data.

Run the structural and fake-root installer tests separately. They establish that
the right instructions/templates were delivered and selected. An observed native
conversation establishes behavior only for the target, version and cases actually
exercised. In the acceptance report list each case as observed, failed or not run,
with a transcript/observation reference and the reason for any missing case.
