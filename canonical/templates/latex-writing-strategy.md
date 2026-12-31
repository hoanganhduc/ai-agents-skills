# LaTeX Writing Strategy

## Blank Strategy Sheet

Before the first draft or substantive revision, use the author's instructions and any existing record for this document. Ask about the missing choices in an open question, for example “How would you like to develop this document? If you have an example in mind, which part of it should guide the writing?” The author can choose a method, combine approaches, write as usual, or ask you to choose. If they ask only for suggestions, offer them and wait for a choice. The author's choice of a model paper establishes a comparator. Record the writing method and any review request separately.

| Field | What to enter | Your entry |
|---|---|---|
| document_ref | Existing artifact ID, or project/workspace and relative main LaTeX file. An included section belongs to its main document. |  |
| current_revision | Identifier of the version being written. |  |
| audience, prior_knowledge | Intended readers and what they can already use. |  |
| purpose | What readers should be able to understand or do. |  |
| writing_strategy | Author's choice in their own terms, or the choice they delegated and its reason. |  |
| comparator_ref, comparator_aspect | Optional reference and the particular feature to compare, such as the way its author introduces evidence. |  |
| review_choice | The review the author selected. An empty field leaves the existing workflow in effect. |  |
| section_overrides | Section label or unique heading path, starting revision and changed fields. Apply each override only within that section. |  |
| execution_approval_ref | Optional internal reference to the permission that covers the proposed actions, participants, materials and budget. |  |

Keep one record per document in an authorized private workspace or in the conversation. Refer to it from the claim ledger, revision map and review using `strategy_record_ref`. Apply new instructions to the scope the author identified. If a link to an earlier record becomes ambiguous, ask which document or section it concerns.

## Writing Style Record

| Field | Value |
|---|---|
| schema_version | `writing-style.record.v1` |
| workflow |  |
| style_profile_ref | `canonical/instructions/writing-style-settings.md` |
| policy_hash |  |
| active_overlays |  |
| active_requirement_ids |  |
| session_local_additions |  |
| conflicts |  |
| style_applied | `false` |
| style_checks |  |
| review_status | `pending` |

## Optional Iterative Reader Workflow

Keep the author's chosen writing method in the blank sheet. The passage map below is an optional way to draft. The numbered review procedure applies when the author chooses iterative reader review, including when they use another method for drafting.

If the author wants to plan by reasoning from the reader's knowledge, fill one row for each passage whose inference or transition needs testing. The worked examples illustrate this method.

| Reader already knows | Open question | Claim and supporting fact | What the next passage can use |
|---|---|---|---|
|  |  |  |  |

1. Use the author's chosen method to prepare the passage. Set a reading goal and select a concrete application a reader with the stated background can work through. Preserve facts, assumptions, sources and the applicable writing, LaTeX and domain rules.
2. Before opening sessions or transmitting material, check approval for the selected readers or substitutes, material and scope for each phase, and the budget and conditions for repetition. Use an existing approval within its scope. Ask for the missing permission before taking the affected action. A writing or review preference alone grants no permission to share a draft. Give readers only the material covered by the approval.
3. Build the candidate for the first delivery and for each subsequent delivery that introduces a material change. Give two readers in separate fresh contexts the same authorized projection of that build, including figures, captions and tables in reading order. Both readers must be independent of the writer, each other and the previous revision's sessions. Ask each for a retelling, an application to a concrete case and the precise passage or figure where an inference first needed guessing, if any. Save both responses before sharing source evidence, earlier reviews, author explanations or answer keys.
4. The first reviewer listed in the approved plan then checks the claims against the authorized sources. Continue that reviewer's current session for this evidence check or use an approved replacement session if continuation is unavailable. If using V1, follow the installed writing-review handoff and its unchanged packet contract. On a partial installation use an authorized, available native review mechanism or record the missing capability. The parent records each recommendation and the evidence for accepting, modifying or declining it. The writer makes the accepted repairs. A material repair starts a new reading round. Finish when the readers demonstrate the requested understanding, substantive findings have a disposition and the existing style, build, evidence and delivery checks pass.
5. For each delivery, record the recipe and engine, hashes of the main source and contributing inputs (includes, bibliography, local styles, figures and tables), the output PDF hash, and the hash and scope of the projection the readers saw. Check optional reuse first. A completed prior review may carry forward for a wholly mechanical correction only when an input diff and a rendered comparison show that **both meaning and reading are unchanged**. Check any changed glyphs, mathematical expressions, numbers, references, figure positions and captions in context. Record the old and new revisions and the comparison evidence. If only layout changes reading in a bounded passage, revalidate that passage and its neighbours. If the effect cannot be bounded, the content or evidence changes, or equivalence is uncertain, repeat the selected review for the delivery scope. With no valid prior review, there is nothing to reuse.
6. If a check cannot run, record the missing evidence and the existing workflow status. One completed reading is partial. Unavailable permission blocks the pending action. Only retry or replace a reader within the approved scope. A user may still request a working draft with gaps disclosed. Mark a required review complete only for the version and scope its evidence covers.

The examples below are original teaching material. Keep the notes, annotations and answer keys with the writer and evaluator. For an unaided reading, supply only the candidate and the authorized material its intended reader would see.

## Worked Example — Proof

**Notes.** Let $$G$$ be a finite simple graph, $$uv$$ an edge of $$G$$, and $$k$$ a positive integer. A matching consists of edges with no shared endpoints. The goal is to characterize a matching of size $$k$$ that must contain $$uv$$. The audience knows the definition of a matching. The author wants readers to see why deleting and reinserting the edge preserve the matching condition.

**Filled strategy sheet**

| Field | Example entry |
|---|---|
| document_ref, current_revision | `teaching/matching.tex`, draft 2 |
| audience, prior_knowledge | Discrete mathematics students who know the definition of a matching. |
| purpose | Recover both directions of the equivalence for a prescribed edge. |
| writing_strategy | Explain each operation and the property that makes it valid. |
| comparator_ref, comparator_aspect | The **Before** paragraph below. Compare where it justifies deleting the endpoints. |
| review_choice | One instructor reading at the end. |
| section_overrides, execution_approval_ref | None. The example grants no dispatch permission. |

| Reader already knows | Open question | Claim and supporting fact | What the next passage can use |
|---|---|---|---|
| A matching can include $$uv$$. | Which vertices may the other edges use? | Each other edge avoids both $$u$$ and $$v$$, by the matching condition. | Removing the chosen edge leaves a matching in the graph with both endpoints deleted. |
| A matching in that smaller graph avoids both endpoints. | Can it be extended to the required size? | Adding $$uv$$ creates no shared endpoint and increases the size by one. | This construction is the reverse direction of the equivalence. |

### Before

```latex
Let $G$ be a finite simple graph, let $uv$ be an edge of $G$, and let $k\ge 1$ be an integer.
A matching of size $k$ containing $uv$ in $G$ exists if and only if a matching of size $k-1$ in $G-\{u,v\}$ exists.
Deletion and reinsertion of $uv$ give the correspondence by disjointness.
```

### After

```latex
Let $G$ be a finite simple graph, let $uv$ be an edge of $G$, and let $k\ge 1$ be an integer.
Suppose a matching of size $k$ in $G$ contains $uv$.
Every other edge of the matching avoids both $u$ and $v$, so removing $uv$ leaves a matching of size $k-1$ in $G-\{u,v\}$.
Conversely, every edge of a matching in $G-\{u,v\}$ avoids both endpoints of $uv$.
Adding $uv$ to any such matching of size $k-1$ therefore gives a matching of size $k$ in $G$ containing $uv$.
```

**Comparison.** “Every other edge of the matching avoids both” explains why the remaining edges survive the deletion of two vertices from the graph. The final two sentences use that same fact to justify adding the prescribed edge.

**Application.** On the four-vertex path $$a,u,v,b$$ in that order, can a matching of size two contain $$uv$$? Give the relevant sentence or inference.

**Answer key for the writer/evaluator.** Deleting $$u,v$$ leaves two isolated vertices and no matching of size one. This rules out a matching of size two containing $$uv$$, even though the path has the matching $$\{au,vb\}$$.

## Worked Example — Empirical Report

**Notes.** In two synthetic evaluation samples, A had 2 errors in 50 cases and B had 3 in 100. The same rule classifies each case once as correct or erroneous. The audience knows how to count errors. The author wants the reader to compare errors per case and limit the finding to these samples. The analyst wants readers to distinguish raw counts from observed rates.

**Filled strategy sheet**

| Field | Example entry |
|---|---|
| document_ref, current_revision | `teaching/error-rates.tex`, draft 2 |
| audience, prior_knowledge | Analysts who can calculate percentages from counts. |
| purpose | Choose the appropriate denominator and state the limit of the comparison. |
| writing_strategy | Introduce the measure, compare the two samples, then give the descriptive conclusion. |
| comparator_ref, comparator_aspect | The **Before** paragraph below. Compare the order of the counts, denominators and conclusion. |
| review_choice | Iterative reader review of this comparison. |
| section_overrides, execution_approval_ref | None. Obtain approval before opening the selected sessions. |

| Reader already knows | Open question | Claim and supporting fact | What the next passage can use |
|---|---|---|---|
| The evaluation counted errors for A and B. | Which count should be divided by which sample size? | The denominators are 50 for A and 100 for B. | Compare errors per case with a common unit. |
| The observed rates are 4% for A and 3% for B. | What conclusion do these data support? | B has the lower observed rate in these samples. | The discussion can identify other evidence needed to assess effectiveness. |

### Before

```latex
The observed error rates were 4\% for A and 3\% for B.
The evaluation counted 2 errors in 50 cases for A and 3 errors in 100 cases for B.
The same rule classified each case once as correct or erroneous.
B had the lower observed rate in these samples.
```

### After

```latex
The same rule classified each case once as correct or erroneous.
We counted 2 errors in 50 cases for A and 3 errors in 100 cases for B.
Because the sample sizes differ, we divide each error count by the number of cases in its own sample.
The resulting rates are 4\% for A and 3\% for B, so B had the lower observed error rate in these samples.
```

**Comparison.** “Because the sample sizes differ” gives the reason for the calculation before interpreting the percentages. The final sentence limits the comparison to the two observed samples.

**Application.** Which sample had more errors? Which had fewer errors per case? What would you need before claiming that B caused an improvement?

**Answer key for the writer/evaluator.** B had more errors in total and fewer per case. The counts alone establish a descriptive comparison between the samples. A causal conclusion would need additional evidence about how cases and methods were assigned and how other differences were controlled.
