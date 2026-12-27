# Paper companion workflow

Use this job to build the companion repository and website of one paper with
the `paper-companion` skill, or to bring them up to date with a new version of
the paper. The original paper and research repository are read-only; the
companion repository holds copies. This is an agent runbook, not an automatic
publisher: each step marked *approval* waits for the user.

Every paper has the same repository: the files, folders and texts of the
runtime's `companion-template/`. Fill the places it marks and change nothing
else; only the Lean code is the paper's own. A needed change is made in the
template first, with the user's approval, and then in every repository. Do not
keep a second copy of the template here.

## Job brief

| Field | Decision |
|---|---|
| Paper | Title as plain text, arXiv identifier and version (`pending` while awaiting the first identifier, `none` without arXiv), and where the LaTeX source comes from |
| Lean project | Repository and commit; Lean release (4.35.0 or later); Mathlib commit; other pinned dependencies |
| Companion repository | Local path; intended GitHub owner and name; public (Verify gets 16 GB of memory, and a website is possible on the free plan) or private (8 GB) |
| Main theorems | Label in the paper, Lean name, file; the one module that declares them all |
| Licences | Lean code Apache-2.0; the copy of the paper as the author chooses, or none when arXiv has only its own licence |
| Authorship | Who made the formalization, how the work is cited, and the one sentence on the use of AI, with the tools and models that the user names |
| Resources | Where Lean runs: only on GitHub, or also on which machine; free disk and memory before each build |

## Steps

1. Copy the paper into `paper/` as `paper.tex` (best one file, as on arXiv), `refs.bib`
   and the PDF compiled from them, and the Lean project into the top of a new folder,
   without its `.git`, `.lake`, `.gitignore`, README and workflows. *Approval:* every edit of
   the copied Lean code, such as removed axioms or renamed libraries.
2. *Approval:* `init --repo R` with the template values; show the plan, then
   `init --apply`. Add to an existing `lakefile.toml` what the template's one has.
3. Run `check`. List every edit the TeX filter needs. *Approval:* the list of TeX
   edits.
4. Prepare the Lean project: `allowNonModules = true`, and every library with proofs in
   the four files that the skill names. *Approval:* every run of Lean on the user's machine
   (`lake-manifest.json` first, then `lake build -q`). Where Lean runs only on GitHub,
   take `lake-manifest.json` from the research repository, and compare the code without
   its comments with the last version that was built.
5. For each main theorem: marks in `paper/paper.tex`, its statement in `Challenge.lean`
   with the paper's statement quoted in its docstring, the definitions behind it in
   `Challenge/`, its name in `comparator.json`, and its differences in
   `CORRESPONDENCE.md`. For every marked name, a line in `Meta/AxiomsAudit.lean`.
   *Approval:* each statement to check, after the user has compared it with the paper, for
   exactly the differences that are recorded. Compare the definitions in `Challenge/` with
   those of the project at the end of this step.
   For a project with an existing proof inventory or field tables, follow the skill's
   optional checks for larger formalizations. Compare the old and new declaration
   names, field assignments and paper references. Regenerate the audit with
   `python3 scripts/check_axioms.py --write-audit`. Check that proofs after a
   `restated` environment appear on the page of the original statement.
6. For an existing README, start from the previous text and keep what remains accurate.
   Keep the README focused on the problem, main idea, results, limitations and how to
   verify them. Keep essential assumptions beside each result. Link to the relevant
   section of `CORRESPONDENCE.md` for worked examples, alternative formulations,
   proof comparisons and detailed costs. Check that the summary makes sense on its
   own and that a specialist can follow each link. Use consistent links to published
   results in prose and keep full citations together.
   Use one format for the paper link, BibTeX, `CITATION.cff` and `formalization.yaml`.
   Replace the pending identifier in all four places and confirm the primary class
   before publication. Fill the places that `check` lists. *Approval:* the text on authorship, AI use, review
   status and citation.
7. Fill `scripts/expected_paper_labels.tsv` with the rows that the generator prints, their
   numbers and pages compared with the PDF, and run
   `python3 scripts/gen_correspondence.py`; run `check` (`other_files` may fail until
   step 8), then `ready`. Look at each `not_run` item by hand, as its text says, and record
   the result. Read the generated passage summaries and any detailed field descriptions
   for unfinished sentences, including before citations. Correct the former in `PASSAGES`
   and the latter in the Markdown rows. Regenerate and check again.
8. Make it a repository for readers, as the skill's section says: files, Lean modules,
   comments, texts, the statement on AI, no mention of ai-agents-skills. *Approval:* the
   list of files and modules that go, and the reading by agents that get only the folder.
   Give readers the same questions without prior findings. Ask what they understood,
   where they got stuck, which examples helped and which details could move to the
   index. Include a reader with a general background in the field who has never read
   the paper.
   A repository that has not passed this step is not ready, even when Lean accepts it.
9. *Approval:* readers who did not write them compare the Lean comments, the documents
   and the marks with the paper and the Lean statements. Correct what a second reader
   confirms. Have the readers revisit the revised passages and keep suggestions for
   the manuscript separate. After Verify, even a changed comment in a Lean file needs a new run.
10. Steps 8 and 9 moved lines: run `python3 scripts/gen_correspondence.py`, correct the
    links to lines, and run `check` until nothing fails. The user reads `README.md` and the
    list of what becomes public. *Approval for each:* the first commit; creating the GitHub
    repository; the push; the tag of the version; starting Verify.
11. Verify builds the website from the same run's `verification` artifact using
    the builder in `site/` and tests the pages in Chrome. Check both jobs, download
    the `site` artifact and inspect the pages and their link to the verification run.
    Each publication to `gh-pages` and the initial GitHub Pages setting require approval.
    Publish only a successful run for the intended commit.

For a new version of the paper, follow the skill's section "Versions of the paper":
replace the copy, compare the changed passages with their Lean versions again, correct the
numbers, pages and quotations in every text except the older sections of `paper/CHANGES.md`,
add the section of the version above them, and repeat steps 7 to 11 for what changed. The
skill also says what to do once arXiv shows the version and when the paper has appeared.

## Record

| Step | Result | Approved by and when |
|---|---|---|
| init | | |
| TeX and Lean edits | | |
| Statements to check, each compared with the paper | | |
| Authorship, AI use, citation | | |
| check / ready | | |
| Repository for readers | | |
| Independent reading | | |
| What becomes public | | |
| Commit, repository, push | | |
| Verify on GitHub | | |
| Website | | |
| New version of the paper | | |
