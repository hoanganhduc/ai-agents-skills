---
name: paper-companion
description: Build a public companion repository for a mathematics paper from an ordinary Lean project - the paper, its Lean code and a GitHub workflow that checks the Lean - and a website that shows the paper beside its Lean statements. Use when the user asks for a companion repository or website of a paper, before the formalization of a paper is published, and when a paper with such a repository gets a new version; Lax submissions use lax-formalization instead.
---

# Paper companion

One repository per paper holds the paper in `paper/`, an ordinary Lean 4 project and
one GitHub Actions workflow, Verify, which checks Lean and builds a static website.
The builder lives in `site/` and the generated pages go into a workflow artifact.
The `/lean/` view
shows the paper beside its Lean statements (inspired by the Lax archive,
https://laxarchive.org, and credited as such), and `/visual/` has a page for each
numbered statement. This lane is separate from `lax-formalization`: it never edits a
file of that lane, and it calls that lane's TeX filter unchanged.

## One template for every paper

`companion-template/` in the runtime is the repository of every paper. Its folders and
its texts follow the owner's repository TSTJ-Small-Treewidth
(https://github.com/hoanganhduc/TSTJ-Small-Treewidth). Only the Lean code is the
paper's own.

- Fill the places that the template marks, and change nothing else. No section,
  heading, sentence, folder or further document is added, dropped or reworded for one
  paper. Where a place to fill quotes a sentence, use this sentence word for word.
- In the scripts, only the block of settings near the top belongs to the paper.
- When updating an existing README, start from that file. Keep its useful wording,
  order, citation keys and examples wherever the template allows. Correct outdated
  paths, links, claims and commands. Before expanding a passage, look for a short
  explanation or a link that can replace repeated detail. Use the same wording
  across repositories for shared parts.
- When a paper needs something that the template lacks, or a reader wants another
  wording, do not change the one repository. Propose the change of the template to the
  user, make it there first, and carry it over to every repository.
- `check` reports departures: `other_files` names each file that belongs neither to the
  template nor to the paper nor to a Lean library, and `template_text` gives the first
  words where a file leaves the template. They see nothing inside the places to fill, and
  they cannot judge the files in `paper/`: `paper_files` only warns of one that the source
  does not mention.

The template differs from TSTJ-Small-Treewidth where that repository has nothing to
follow: the link to the website, `Meta/SiteFacts.lean` with its step in Verify, the marks
in the paper, `paper/CHANGES.md`, and links on the names of libraries.

## Steps

1. Agree with the user which paper, which Lean project and which main theorems, and
   whether the repository will be public or private. GitHub runs Verify with 16 GB of
   memory in a public repository and 8 GB in a private one, so a large project may have
   to be public from its first push. With GitHub's free plan only a public repository
   can have a website, and the website is public in any case. The website requires a
   single-column paper. For a two-column paper, the Lean job may pass but the site job
   will fail. The original paper and the research repository are never edited. The
   companion repository holds copies. Unfinished proofs go through `informal-to-lean-formalization-runbook` first, and
   a project older than Lean 4.35.0 is upgraded first.
2. Make a new folder outside the research repository.
   - Copy the paper into `paper/` as `paper.tex`, `refs.bib` and `paper.pdf`. The source
     is best one file, as arXiv shows it; join its files before any mark is added
     (`latexpand` drops comments, so it would drop the marks). Compile the PDF from
     exactly this source, and again when the edits of the TeX source are finished. When the
     paper is on arXiv, compare this PDF with the newest one there: a copy with another text
     is the next version ("Versions of the paper").
   - Copy the Lean project into the top of the folder without its `.git` and `.lake`,
     and without its README, `.gitignore` and workflows (a `lean_action_ci.yml` builds
     on every push). Ask the user when its licence is not Apache-2.0. Run
     `git init -b main`.
   - On the user's request, run `init` and show the plan; files are added only with
     `--apply`, after the user approves the list. Give `--paper-title` as plain text
     ("k ≥ 3", no TeX). Give `--arxiv-id` the unversioned identifier when known,
     `pending` while waiting for the first identifier, or `none` for a paper
     without an arXiv entry. The user
     chooses the licence of the copy of the paper, `--paper-license`: the one that it has
     on arXiv, another Creative Commons licence, or `none` when arXiv has only its own
     licence and the authors give no other. An existing file is never overwritten, so a
     project with its own `lakefile.toml` gets by hand what the template's one has:
     `version`, `allowNonModules = true` and the libraries `Challenge` and `Meta`.
3. Prepare the Lean project.
   - Show the user every edit of the copied Lean code before making it: `axiom`
     statements that the library proves, names and docstring fields of another archive (a
     Lax submission has both), `#print` files inside the library.
   - Keep `allowNonModules = true`: with Lake 4.37, every file without a `module` header
     that imports Mathlib repeats a warning for every job, which filled 11 GB of log in
     one trial.
   - A project whose proofs are in more than one library (`Challenge` and `Meta` do not
     count) names each of them in four files: `defaultTargets` in `lakefile.toml`,
     `DEFAULTS` in `scripts/check_inventory.py`, the imports of `Meta/AxiomsAudit.lean`,
     and the modules that `.github/workflows/verify.yml` gives to `Meta/SiteFacts.lean`.
   - Where Lean may run on the user's machine: write `lake-manifest.json` before the
     first build, build with `lake build -q`, and do not keep the full Lake output on
     disk. Check free disk and memory first (`get-available-resources`); call Lean tools
     by the absolute path of the pinned toolchain, not through elan.
   - Where Lean runs only on GitHub, Verify is the first build. Take `lake-manifest.json`
     from the research repository and check that every commit it pins is public. Compare
     the code with the last commit that was built: `lean_code()` in
     `scripts/check_inventory.py` blanks the comments and the strings of a file, so compare
     its results without white space, and the strings (such as those of notations)
     separately.
4. State the main theorems.
   - Wrap the passage of each main theorem in `paper/paper.tex` between
     `% lax begin <Lean name>` and `% lax end`, name the theorem in `comparator.json`, and
     state it in `Challenge.lean` as the template shows: `by sorry` as its proof, and a
     docstring that quotes the LaTeX source of the statement in “…”. The two comments of a
     mark stand on lines of their own, outside display mathematics, verbatim text and
     boxes. The statement declares all its variables itself and contains no `:=`, `=>` or
     `where`; `fun x ↦ …` and `@f V …` do without them.
   - The one `solution_module` of `comparator.json` declares all these theorems itself.
     Where a project proves them in several modules, propose to the user one module that
     states them again and uses these proofs.
   - Copy the project's own definitions behind the statements into `Challenge/`, one file
     for each file of the project that holds some, with the same import lines, except that
     the import of a file of the project becomes the import of its copy: Lean shares its
     internal functions for pattern matching within a file, and other imports change the
     instances it picks. Definitions of a pinned dependency are imported, not copied; name
     the dependency in `CHALLENGE_IMPORTS` of `scripts/check_inventory.py`. When the Lean
     code is final, compare these copies with the project once more.
   - Mark the other results too. Generate `Meta/AxiomsAudit.lean` with
     `python3 scripts/check_axioms.py --write-audit` after reviewing the settings below.
     `scripts/gen_correspondence.py --names` prints the names for the website. Its settings
     hold a note for each statement without a mark (`NOTES`); the published results that a
     Lean statement takes as hypotheses, "None" included for each main result
     (`HYPOTHESES`); what each marked passage outside the numbered statements is about
     (`PASSAGES`); and each theorem of `comparator.json` that is no result of the paper
     (`BEYOND`). The script prints all rows that `scripts/expected_paper_labels.tsv` lacks:
     compare the numbers with the PDF, and add the pages.
   - The user compares each statement in `Challenge.lean` with the paper and approves it,
     with the differences that `CORRESPONDENCE.md` records above its index. When the
     passage, the Lean statement or these differences change, ask again: no check notices a
     statement that changed both in the library and in `Challenge.lean`. The repository does
     not say who compared or approved the statements. An answer in a conversation is not a
     sentence to publish under the user's name; only `review` in `formalization.yaml` speaks
     of a review.
5. In the table of main results, give the comparator theorems first. If the
   original README also lists the other theorems in `EXACT_AXIOMS`, keep them in
   that order and specify which theorems the comparator checks. Only the comparator
   theorems go in `status.main_results` in `formalization.yaml`.
   Fill every place that the template leaves open; `check` lists them. Signs such as ≥ in
   the two BibTeX titles of `README.md` are written in TeX there. The user confirms who made
   the formalization, how the work is cited, the sentence on the use of AI, and
   `automation` and `review` in `formalization.yaml`: a status that claims a check by the
   authors needs one that took place.
6. Run `check` until nothing fails, except `other_files`, which may wait for step 7; then
   run `ready`. A step that did not run is `not_run`, never `pass`. `ready` says how to look
   at each of its items by hand; `verify_results` waits for Verify, and
   `privacy_review_list` for step 9. The TeX filter stops at its first refusal; `check` and
   `preview` call it again with each refused line blanked, so they list every refusal as
   `file:line: reason` (a refusal after the first can be a consequence of an earlier one).
7. Turn the folder into a repository for readers: the whole next section. A finished
   formalization is not a reason to skip it.
8. With the user's consent, agents that did not write the texts compare the comments of
   the Lean files, the documents and the marks with the paper and the Lean statements; a
   second reader checks each finding, and changed passages are read again. No check of
   this lane finds a false sentence. The website takes only results for the same Lean
   files, so a comment changed after Verify makes its results unusable.
9. The files are now final, and lines have moved since step 6: run
   `python3 scripts/gen_correspondence.py`, correct the links to lines, and run `check`
   until nothing fails, `other_files` included. Show the user `README.md`, the list of files
   and what becomes public. Publication starts only on the user's word, and each step needs
   its own approval: the first commit (before it, `git rev-list --all` must print nothing),
   the GitHub repository, the push, the tag of the version, and starting Verify. Where files
   changed after the last build, offer a trial between the commit and the push ("A trial
   before the push").
10. Check both jobs of Verify, download the `site` artifact and look at the pages.
    Check that the home page links to the verification run and that its commit matches.
    Each publication needs its own approval ("Building and publishing the website").

## A repository for readers

A formalization that Lean accepts is not yet a repository to publish. Its folder still
holds what the authors needed while they worked, and the checks find errors, not things
that do not belong there. Until all of the following is done, commit nothing for
publication and do not call the repository ready.

1. **Files.** Only the files of the template, the paper and the Lean libraries stay.
   Plans, logs, notes on upgrades, review records, second documents, tests, and programs
   that the paper does not mention go, after the user has seen the list.
2. **Lean modules.** What neither a main theorem nor a marked statement needs goes, after
   the user has seen the list with its sizes: whole modules, modules that hold only a
   comment, and, in the modules that stay, what is left of an earlier construction and
   sections that hold nothing. The `.olean` and `.ilean` files of the last build show what
   uses what; the text does not, because Lean uses instances and `simp` lemmas without
   naming them. Keep a copy, correct the imports, the files that import whole libraries and
   the comments that speak of removed code, and say that the changed files are not compiled
   until Verify has run. For a theorem that is marked under two names, the user decides.
3. **Comments** in the Lean files, in `paper/`, in the scripts and in the workflow. They
   say nothing on how the work was done (AI tools, models, agents, sessions, reviews,
   rounds, plans), nothing on earlier versions or constructions, no label that the paper
   lacks, and nothing that is a note to ourselves. The header of a file says what this file
   holds, not what another file defines or proves, and a docstring says what its statement
   says. Terms that neither the paper nor the code explains go ("the actual gate", "the
   concrete construction", "receiver aliases"). Each main definition names the number and
   label of what it formalizes, and the spelling is that of the paper. The TeX source has no
   comments but the marks.
4. **Texts.** Use the two documents for different reading needs.
   - Keep `README.md` concise. A researcher new to the paper and Lean should be able
     to find the contribution, the scope of the proofs, verification commands and
     links to details. Give the problem, result and main idea in a few short
     paragraphs before listing files or declarations. Keep a brief example if it
     helps. Explain only the terms needed for this first reading.
   - In or beside the results table, distinguish programs, inputs, assumptions and
     cost models. Keep any qualification that changes what a reader may conclude.
     When a bound has a very large degree, give the degree and its practical meaning.
   - Use `CORRESPONDENCE.md` for specialists comparing statements and proofs. Put
     worked examples, encodings, alternative formulations, proof comparisons and
     detailed operation counts there, or link directly to the paper or code if it
     already explains them. Link to the relevant heading from the README. Keep
     extended explanations outside the generated tables.
   - In both documents omit plans, absent files, work history and details of our tools
     or settings.
   - In explanatory prose, link the name of each result, author, library or tool in a
     consistent style. Link library theorems to their lines at the pinned commit. Keep
     full bibliographic entries in the citation material. For each published result,
     say whether Lean assumes it or where it is proved. For a conditional statement,
     name the hypothesis, say whether it is proved and identify which results depend
     on it. For each omitted clause, explain its role in the paper and what the Lean
     proof uses instead.
   - Explain in the index why a printed statement can have several Lean counterparts.
     Use complete summaries even in narrow tables. Summarize a long conclusion
     with its essential hypotheses and link the full statement. Check for sentences cut
     off before a citation as well as at the end of a cell. Keep ellipses in formulas.
     Edit passage descriptions in `PASSAGES` and optional field descriptions in the
     detailed Markdown rows. Regenerate the index and read both tables again.
   - State which checks cover which results, what a pass establishes and what a reader
     must still compare with the paper. Keep a useful summary table without repeating
     its contents in the places to fill. Check that the README, index and metadata
     agree on the scope of each result and check.
5. **The use of AI** is stated once, in the section of `README.md` for it, and with the
   same sentence in `formalization.yaml`. The user decides which tools and models it names,
   each with the official name that its maker uses: look the name up on the maker's pages.
   Before anything is published, say where the sentence differs from the AI declaration of
   the paper or from what the records of the work show. The declaration in the paper is not
   changed for it. Cleaning never removes the sentence. A commit message has no line on a
   session or an AI tool, and one on a co-author only when the user wants it.
6. **ai-agents-skills is never mentioned.** Its owner does not want it in any
   formalization repository or on the website of one: no name, link, commit, variable,
   file header or credit, not in a commit message either, and no name of this skill or of
   its runtime. The work of others keeps its credit, in `NOTICE.md` and in the headers of
   the adapted files.
7. **Outside readers.** With the user's consent, give independent readers only the
   companion folder and the same questions, without earlier findings. Ask what problem
   the paper solves, how the main idea works, which results Lean proves, and what each
   check establishes. Ask which files or terms were unclear, what helped and which
   details they would skip on a first reading. Request a location and a short quotation
   for each difficulty. Check each point against the paper and Lean. Decide whether
   a short clarification, a direct link or removing repetition solves it. Have readers
   reassess the changed passages. Propose changes to shared wording in the template.
   Keep manuscript suggestions separate.
8. The user reads `README.md` and the list of files.

These commands, run in the repository, make lists to read; an empty list proves nothing.
Read also what follows `\end{document}` in the source.

```bash
# Every file that a push publishes.
git ls-files -co --exclude-standard
# TeX comments other than the marks.
grep -rnIE --include='*.tex' '(^|[^\\])(\\\\)*%|\\begin\{comment\}' paper/ | grep -vE '% lax (begin|end)'
# E-mail addresses, home folders, GitHub tokens and private key files.
private=(-e '[[:alnum:]._%+-]+@[[:alnum:]-]+\.[[:alpha:]]' -e '/home/' -e '/Users/' -e '\\Users\\' \
  -e 'PRIVATE KEY' -e 'gh[oprsu]_' -e 'github_pat_')
git ls-files -co --exclude-standard -z | xargs -0 grep -nE "${private[@]}"
# The same in the PDF, whose text is compressed, and its title, author and dates.
pdftotext paper/paper.pdf - | grep -nE "${private[@]}"
pdfinfo paper/paper.pdf
# Words on how the work was done.
git ls-files -co --exclude-standard -z | xargs -0 grep -nIiE \
  -e '\b(claude|anthropic|opus|sonnet|codex|chatgpt|gpt[0-9]*|openai|gemini|copilot|deepseek|kimi|llms?|ai)\b' \
  -e '\b((sub)?agents?|models?|prompts?|sessions?|rounds?|attempts?|plans?|milestones?|reviews?|reviewed|reviewers?)\b' \
  -e '\b(retained|earlier|previous|legacy|obsolete|unpublished|todo|fixme|will be)\b' \
  -e '\b(actual(ly)?|concrete(ly)?|certified|compatibility|receiver|adapters?|premises?)\b' -e 'ai-agents-skills'
# Labels that Lean comments cite and the paper lacks.
comm -23 <(git ls-files -co --exclude-standard -z '*.lean' | xargs -0 grep -hoE '`[a-z]+:[A-Za-z0-9:_-]+`' | tr -d '`' | sort -u) \
  <(grep -oE '\\label\{[^}]+\}' paper/paper.tex | sed -E 's/.*\{(.*)\}/\1/' | sort -u)
```

A push publishes every file with all its comments: the TeX comments too, since the TeX
filter cleans only the website's copy. Nothing published can be taken back. No command
finds private remarks, unpublished projects or the names of other people: read the
comments of the paper and of the Lean files. Show the user every hit that stays, and the
message and author of the commit.

## Prepare a Zenodo deposit

Use `zenodo-submit` when asked to archive software, data or the article.
The companion shortcut delegates to its offline `from-companion` command.

```bash
"${AAS_RUNTIME_ROOT:-$HOME/.local/share/ai-agents-skills/runtime}/run_skill.sh" \
  skills/paper-companion/run_paper_companion.sh zenodo --repo "$REPO" --out "$PACKAGE"
```

Choose a new directory outside the repository. The default software
export excludes the manuscript. Supply `--evidence FILE` for matching
Verify evidence. Keep unverified or failed status visible. Use `--type
dataset` with explicit `--file` paths or `--type publication-preprint`
for the paper PDF. Review creators, rights, license and related identifiers
for each object separately. Follow the `zenodo-submit` workflow for
approval of a draft upload and separate approval of publication.

## Prepare a Hexagon submission

When asked to submit or revise on Hexagon, use the `hexagon-submit` skill.
Start with a local preview using the following companion command.

```bash
"${AAS_RUNTIME_ROOT:-$HOME/.local/share/ai-agents-skills/runtime}/run_skill.sh" \
  skills/paper-companion/run_paper_companion.sh hexagon --repo "$REPO"
```

It delegates only to `hexagon-submit from-companion`. The reader uses
`CITATION.cff`, `formalization.yaml` and `paper/`. Show all the personal
choices, including every license and both answers for each confirmation,
on every version. Collect the answers with `--ask` or `--answers FILE`.
Add `--out NEW_DIRECTORY` to create a package outside this repository.
Use `--revise-of SOURCE_DRAFT_ID` for an existing Hexagon work. Only attach
Lean sources or verification evidence when requested. The exporter never
submits or edits the companion. Review the resulting package with
`hexagon-submit plan` and follow the separate upload and commit approvals.

## Versions of the paper

While awaiting the first arXiv identifier, use the same overview and citation
fields as for a paper with an identifier. Use `XXXX.XXXXXX` in the link after the
authors, the BibTeX `eprint`, the `preferred-citation` URL in `CITATION.cff` and the
source ID in `formalization.yaml`. Both texts say "version 1 of the paper".
The website omits the pending link. `check` warns and `ready` blocks publication.
Once the identifier is known, replace it in all four places, confirm the
primary class and follow the version and PDF checks below.

A paper can have many versions. The repository holds the newest; arXiv keeps the others.
Versions have the numbers of arXiv: a copy with another text than version N there is
version N+1, also before its submission, and every further change belongs to it until it
is submitted. Marks and comments do not count. A paper that is not on arXiv counts its
versions from 1; one comes into the repository when the user calls it finished and gives
its date. When such a paper goes to arXiv, its numbers begin again with arXiv's version 1
and `paper/CHANGES.md` goes; ask the user first. Each version gets a tag, such as
`arxiv-v2` on the commit that says that arXiv shows it or, for a paper that is not there,
`paper-v2`: it leads to the paper and the Lean code of this version.

From version 2 on, `paper/CHANGES.md` says what changed, with one section for each version,
the newest first, also for those from before the repository was made. A section compares its
version with the one before it and is written once: a later version adds a section above it
and changes nothing in it. The comment in the template's file gives the form. It follows
two known practices: articles of F1000Research carry
["Amendments from Version 3"](https://f1000research.com/articles/11-127) in their version 4,
and [Keep a Changelog](https://keepachangelog.com/en/2.0.0/) asks for an entry for every
version, the latest first. arXiv gives the dates.

Compare the sources and the PDFs of both versions, and give the reason for each change; ask
the user for a reason that the texts do not show. An earlier version must not look wrong
when it is not.

`README.md` and `formalization.yaml` name the version that the repository holds, and `check`
compares them with the sections (`paper_version`). The website shows the number and makes
the page "Changes in the paper" from the file.

When the paper changes again:

1. When the version that the repository holds was submitted to arXiv, do step 9 for it
   first, as soon as arXiv shows it.
2. Replace `paper.tex`, `refs.bib` and the other files of the paper, delete those that the
   source no longer reads, carry over the marks, delete all other comments, and compile
   `paper.pdf` from exactly this source, again after its last edit.
3. Run `scripts/gen_correspondence.py`. It stops where statements, numbers, settings or the
   quotations in `Challenge.lean` no longer agree. Correct
   `scripts/expected_paper_labels.tsv`, the settings and the quotations. A new statement
   gets a mark, or a note in `NOTES` that says why it has none; then `README.md` and
   `formalization.yaml` say that it is not formalized, as in "A repository for readers".
   What they say of a removed statement goes. The script does not notice a page that moved,
   nor, with `COUNTED = False`, a number that changed: compare every row of the list with
   the new PDF.
4. Where a number or a page of the paper changed, look for the old one in the comments of
   the Lean files, `README.md`, `NOTICE.md`, `formalization.yaml`, the settings of
   `scripts/gen_correspondence.py` and the paragraphs above the index of
   `CORRESPONDENCE.md`. No check finds it there, and the old number of one statement can be
   the new number of another.
5. Compare each changed passage between marks, a definition in the running text too, with
   its Lean version again. The user approves a changed main theorem again.
6. Add the section of the version above the others in `paper/CHANGES.md`, in the form that
   the template's comment gives. Until the version is submitted, correct this section with
   every further change. `init --repo R --apply --arxiv-id <identifier or none>` brings
   the file back when it was deleted.
7. In `README.md` and `formalization.yaml`, write "version N of the paper" again, without
   what they said of arXiv, and with the date of the version when the paper is not there;
   from version 2 on, `README.md` also has the template's sentence on `paper/CHANGES.md`.
   Correct what these two and `CITATION.cff` say about the title and the authors of the
   paper and the number of its statements: no check compares this with `paper.tex`. Run
   `check` and read the changed texts as in "A repository for readers". Compare everything
   else that `README.md`, `formalization.yaml`, `CORRESPONDENCE.md` and the settings of
   `scripts/gen_correspondence.py` say about the paper with its new version.
8. With the user's approval for each step: commit, push, start Verify, publish the rebuilt
   website, and tag the commit when the paper is not on arXiv. Each new site comes
   from a run of Verify on the commit to which its pages link.
9. Once arXiv shows the version, compare its PDF with `paper.pdf`, and its licence with the
   texts. Only the stamp on the first page may differ; when more differs, ask the user, and
   correct the copy and its section first. Then `README.md` says in the template's words,
   with the address of the version, that it was submitted to arXiv, and `formalization.yaml`
   says "version N on arXiv"; nothing in `paper/CHANGES.md` changes for it. With the user's
   approval for each step, commit, tag the commit, push both, start Verify and publish the new site.
10. When the paper has appeared in a journal or in proceedings, `README.md` and
    `CITATION.cff` cite it with its year and DOI, in the form that the template gives.

## Ask the user before

- `init --apply`, every commit, and every edit of the copied TeX or Lean code;
- creating a repository, pushing, starting Verify, tagging, changing repository settings,
  and every publication of the website;
- a change of the template;
- installing a tool, and every statement in `Challenge.lean`;
- running Lean on their machine: a build, `lake check` or `lake comparator` takes
  hours and many gigabytes;
- sending unpublished paper text or Lean code to another agent or service.

## Runtime

Use `check`, `ready` and `preview` only with a trusted repository. They execute the
repository's Python scripts. Inspect existing scripts before running them, since
`init` keeps existing files and a template mismatch does not prevent execution.

```bash
bash "${AAS_RUNTIME_ROOT:-$HOME/.local/share/ai-agents-skills/runtime}/run_skill.sh" \
  skills/paper-companion/run_paper_companion.sh check --repo <paper repository>
```

On Windows, the PowerShell entrypoint runs the same offline commands:

```powershell
$runtime = if ($env:AAS_RUNTIME_ROOT) { $env:AAS_RUNTIME_ROOT } else { "$env:LOCALAPPDATA\ai-agents-skills\runtime" }
& "$runtime\run_skill.ps1" "skills/paper-companion/run_paper_companion.ps1" check --repo <paper repository>
```

Commands: `init --repo R [values] [--apply]`, `check --repo R`, `ready --repo R`,
`preview --repo R --results DIR --node-modules NM --out SITE [--reference-pdf PDF]
[--repository-url URL] [--commit SHA] [--work DIR]` and
`interactions --site SITE --browser B`. Output is one JSON object, except that
arguments argparse refuses exit 2 with a message only, and an error no check
foresaw stops a command with a Python traceback and exit 1; exit 0 means nothing
failed (for `ready` and `interactions`, that every item passed, so an item that
did not run also exits 1), 1 otherwise, 2 a usage error. `init` lists the
template values it still needs in `missing_values`.

`check` runs the checks that need no Lean: the files that the template requires and no
others, the text of the template and the places it leaves open, the version of the paper
(`paper_version`) and the main theorems (`main_results`) that `README.md` and
`formalization.yaml` name, the links inside the repository with their lines and headings
(`links`), `allowNonModules`, the Lean release, the names of the libraries in the audit and
in Verify, the TeX filter, whether the website can place the marks (`marks`), the numbered
results that the website shows, and the three scripts of the repository. The scripts need
Python 3.11.

## The Lean checks

They follow TSTJ-Small-Treewidth and live in the companion repository itself; no command
of this lane runs Lean or judges a proof. The workflow Verify runs only when someone
starts it. In order:

- `lake check`, through `leanprover/lean-action`: Lake builds the default targets inside
  a Bubblewrap sandbox, exports the declarations in scope, the project's and the imported
  ones, replays their proofs through the Lean kernel, and rejects any axiom other than
  `propext`, `Classical.choice` and `Quot.sound`. It does not look at `Challenge.lean`;
- `lake comparator --config comparator.json`: the library proves exactly the
  statements in `Challenge.lean`, with the same definitions;
- `lake build Meta.AxiomsAudit`, read by `scripts/check_axioms.py`: the axioms of
  every declaration the paper marks; a theorem of `comparator.json` must use exactly the
  three axioms, and `formalization.yaml` lists them;
- `Meta/SiteFacts.lean`: kind, statement, docstring and source lines of each
  marked declaration, for the website;
- `scripts/check_inventory.py`: the default targets, the audit and the challenge
  reach every Lean file, and the challenge imports nothing from the project;
- `scripts/check_axioms.py --scan`: no `sorry`, `admit`, `axiom` or
  `native_decide` in the source text, except the placeholder proofs. It is a
  quick extra check and can miss unusual forms; the proof is checked by
  `lake check` and `lake comparator`;
- `scripts/gen_correspondence.py --check`: the marks, the statement numbers, the
  quotations in `Challenge.lean` and the index in `CORRESPONDENCE.md` agree. The
  script counts the statements as LaTeX does, from `\newtheorem`, `\declaretheorem`,
  `\newaliascnt`, `\numberwithin`, `\counterwithin`, `\counterwithout` and the headings.
  It does not read the document class or `.sty` files. Where it stops at something that
  it cannot count, where a class declares the environments (LNCS, LIPIcs), or where the
  PDF prints another number, set `COUNTED = False`: the numbers are then those copied
  from the PDF into `scripts/expected_paper_labels.tsv`. `KINDS` names all numbered
  environments of the paper; the script and the website cannot see one that a class
  declares and `KINDS` lacks.

The artifact `verification` holds `verification.json` (commit, run ID and attempt, step
outcomes and a SHA-256 digest of the files), plus `axioms.txt` and `facts.jsonl` when available. `lake check`
and `lake comparator` need Lean 4.35.0 or later, Linux and Bubblewrap. They
trust the Lean release, Lake, Bubblewrap, what the pinned dependencies define,
`lakefile.toml` and `lake-manifest.json`; in Verify, the comparator also trusts the
`.lake` that the steps before it wrote in the same run. `Challenge.lean` stands for the
paper only once the user has compared it with the paper.

### Optional checks for larger formalizations

The default `AUDIT_MODE = "marked"` checks the website names, including `BEYOND`.
In `scripts/check_axioms.py`, `"all_public"` takes their union with every public
theorem and lemma found in the default libraries. The site still receives only the
website names. `EXACT_AXIOMS` lists any additional theorems that need exactly the
three standard axioms. Regenerate the audit after a change and compare the names
with the previous set. An unexplained omission needs review. `STRICT_SCAN = True`
also runs the restricted lexical check on the libraries, the copied definitions and
the audit. The separately checked challenge and the fixed website program are excluded
from this additional scan. Both scans are textual.
The inventory expects conventional module paths. It refuses `srcDir` and `roots`
overrides that change those paths. Keep `#print axioms` only in the audit so a
dependency log cannot contribute a second copy of a result.

For a single-file article that groups propositions in Prop structures, a detailed
index can follow the standard index in `CORRESPONDENCE.md`. Keep its description
of the formal model and any proof guide outside `<!-- field index: begin -->` and
`<!-- field index: end -->`. Inside them put one row per field, in the five-column
format of `scripts/field_index.py`. The inputs of a row are its label, its linked
paper line ranges, the name of the proposition and the description. Review all
changed ranges against the original text, including the names in the docstrings.
In the settings of `scripts/gen_correspondence.py`:

- `FIELD_GROUPS` lists (Lean file, structure, proof theorem) triples. Both declarations
  have a `where` block, one field per line, with a named proposition or proof.
  `FIELD_PREFIX` is the namespace with its trailing dot, omitted from links.
- `FIELD_UNLOCATED` maps each proposition without a paper passage to the label
  of its section. Do not invent a passage to make it appear on the website.
- `FIELD_LABELS` records the kind and printed number of each label from the compiled
  article's cleveref entries, including list items. `FIELD_SHA256` pins the reviewed
  bytes of `paper/paper.tex`. Review both again after any source change.
  The independent four-column list still names only numbered statements.

The Visual view supports `\begin{restated}{label}` followed by a proof for an earlier
statement. It compares the repeated text after removing labels and normalizing
whitespace. Check proof ownership and references on the rendered pages.

## A trial before the push

Where files changed after the last build, or Lean never ran on them, the first run of Verify
is the first that compiles them, and in a public repository everyone sees it. Offer a trial
before the push: on Modal, which costs money, or on Kaggle, which is free but where the sandbox
of `lake check` and `lake comparator` does not start. The points to watch are in the skills
`modal-research-compute` ("Lean projects") and `kaggle-research-compute` ("Internet and native
Lean jobs"). The trial sends the paper and its Lean code to that service: say what is sent, the
expected cost and the highest one, and wait for the user's word.

1. Review first, if possible before the commit. With the user's consent, agents that did not
   make the changes look for places where the run can fail: the Lean files that changed since
   the last build, the workflow, and the limits of GitHub's runner. Send the trial when no known
   failure is left.
2. Run what is committed, not a copy from memory: a clean clone of the commit, the texts of the
   `run:` steps of `verify.yml`, and the files of `lean-action` at its pinned commit. Run the
   texts with `bash -eo pipefail`, as GitHub does, and set the variables that GitHub sets.
   `source_sha256` in the trial's `verification.json` must be that of the committed files; where
   a file had to stay out, such as the PDF on Kaggle, that of the commit without it.
3. Set `LEAN_NUM_THREADS` to the processors of GitHub's runner and compare the memory with its
   own: 4 and 16 GB for a public repository, 2 and 8 GB for a private one. The disk is no
   limit there: a run of December 2026 had 113 GB free after the clean-up step of Verify.
4. `lake check` shows the output of the build only when the build has ended, so a run that is
   stopped leaves no list of errors. After a failure, `lake build` shows the errors, except in
   files that import a failed one. A step that was stopped by a signal, such as a time limit,
   has failed, although the script of `lean-action` may then have written `SUCCESS` as its
   status. A proof that the kernel rejects is reported without the name of its declaration.
5. The trial does not replace Verify, and it does not show whether the sandbox starts on
   GitHub. Trial output cannot serve as verification evidence for publication. The
   GitHub job takes the artifact ID directly from the verification job in the same run.

## Building and publishing the website

Every manual run of Verify starts the **Build site** job once the verification job
has saved its results. It checks out the same commit, downloads the artifact by ID
and compares its recorded commit and run ID with GitHub's. No earlier run supplies
missing results. The job stops if the statements or axiom report are missing. If the
comparator failed but the data are usable, the pages show that failure and Verify
remains failed.

The job installs the locked Node dependencies outside the checkout, runs
`site/build_site.py preview` and tests the result in Chrome with `interactions`.
The `site` artifact contains the checked static pages, including `.nojekyll`.
The Python builder in the template and in each repository uses the same TeX filter
and compiler as the local preview. The npm lock file and the licence of the Python
programs are in `site/` as well. The runtime ships the lock file alone. When
creating the paper repository, `init` derives `site/package.json` from its root
entry. Keep the builder identical across papers.

Download the `site` artifact from the successful run for the commit being published.
Extract it into a new directory outside the checkout. Check its home page, the
linked verification attempt, the Visual view and the Lean cards. Never publish a
failed or incomplete run. The job has read-only repository permissions and does
not deploy. Publish only after the user has approved that publication.

The first time, the user chooses "Deploy from a branch" with `gh-pages` and `/ (root)` as
the source of GitHub Pages. The branch holds only the generated site. The builder stays on `main`. The link
in `README.md` works from the first publication on.

For an optional local check, copy `site/package.json` and `site/package-lock.json` to
a separate directory for the dependencies. After approval to install them there,
run `npm ci --ignore-scripts --no-audit --no-fund` in that directory. Use the
`verification` artifact from the matching run as the input to `preview`.

`preview` builds the site into a new directory SITE: the home page, an About
page, the `/lean/` part, which draws the paper's pages with pdf.js, puts a
region on every passage between `% lax begin <Lean name>` and `% lax end`, and
shows the passage's card beside it, with a page for every Lean declaration the
cards name, and the `/visual/` part. It needs pdfLaTeX with zref, poppler's
`pdftotext`, `pdftoppm` and `pdfinfo`, pandoc, Graphviz (`dot`), Node.js, the
`node_modules` made above and, in DIR, the three files that Verify saved. It refuses
results of a commit whose Lean files, pins or `comparator.json` differ from the work
tree. It:

- runs the repository's three scripts first and stops unless all pass. Each card
  reports these reruns under "Site build". The original Verify outcomes on the
  cards and badges remain unchanged, including failed and skipped checks;
- filters `paper/*.tex` with the lax-formalization TeX filter, unchanged, and
  lists every refusal with its line;
- compiles the filtered paper twice with the bundled LaTeX compiler, once
  with each marker replaced by a zero-size zref position
  (`site/assets/companionpos.sty`), and reports every page whose image at 50 dpi or
  whose words differ (`marks_change_nothing`); it also compiles the author's
  unfiltered paper and compares it with the filtered one
  (`public_matches_author`), and, with `--reference-pdf`, compares the public
  build the same way with the author's PDF built from the same source with the
  same TeX installation (`reference_pdf`); a PDF built elsewhere, such as
  arXiv's, which also stamps page 1, differs at least on page 1;
- groups PDF words by their estimated baselines and fits a rectangle to each
  line of a passage. Only the lines containing the start and end markers are
  cut at those markers. The main text excludes floats and the footnote area.
  A passage marked inside a table or figure covers the whole float. An end
  marker followed by a blank line ends the paragraph. `positions` fails if a
  passage has no words, a rectangle has nonpositive width or height, or
  separate passages in the same source file cover the centre of the same
  word. Nested passages and marks in the same float may share text.
  Markers in display mathematics (`$$ … $$` excepted), verbatim text or a box
  outside a float are refused. Two-column layouts are also refused. `check`
  detects two columns only when `paper.tex` asks for them.
- takes the kind, signature, docstring and source ranges of each marked name from
  Verify. A definition card also shows its source from the matching checkout.
  When several marks overlap a statement, the main link prefers a comparator
  theorem and each declaration links to its own passage. Missing and ambiguous
  names fail the build;
- colours Lean code with Shiki at build time and moves its colours into a
  stylesheet, so the pages need no inline style or script under their
  Content-Security-Policy;
- builds `/visual/` (`site_visual.py`): it reads each numbered result and its
  proof from the filtered TeX (`numbered_results`), in the environments that `\newtheorem`
  or `\declaretheorem` declares there or `KINDS` names, and numbers, pages, sections and
  citation numbers only from LaTeX's `.aux` (and biblatex's `.bbl`) file
  (`visual_numbers`), and the page of the PDF each label is on from its
  hyperref anchor, with poppler's `pdfinfo -dests`: links into the PDF and the
  `/lean/` view use that page, the text shows the printed page number, and a
  result whose label has no anchor gets no page link; it converts each
  statement, proof and title with pandoc
  and the paper's own one-line macro definitions, and each formula with KaTeX into
  MathML, writing styled letters as Unicode mathematical characters; a fragment that
  pandoc or KaTeX cannot convert is shown as its LaTeX source and is listed
  (`visual_conversion`). The statement's page link is omitted for proof fallbacks
  because the proof may appear later. HTML conversion resolves `\labelcref` and
  omits the layout command `\qedhere`. The quoted TeX keeps both commands.
  It draws the results with Graphviz,
  one box per result linking to its page and an arrow from A to B when the
  proof or statement of B refers to A with `\ref`; the drawing says that these
  arrows are not checked and lists them as text (`visual_graph`). It writes a
  map of the results (the drawing, then the results by section), one page per
  result (statement, its TeX source with file, lines and
  sha256, the Lean names marked in the statement with their checks, the proof,
  and the references taken from `\ref`, marked as not checked), and a page
  that says what was checked;
- makes the page "Changes in the paper" from `paper/CHANGES.md`, when there is one
  (`changes`);
- reads every result page back and checks that it shows each converted
  statement and proof byte for byte, and each title as set inline
  (`visual_fragments`);
- reads the written pages back and compares them with the records
  (`pages_match_records`): the badge of every result, on the map and on its
  page, with `verification.json`; every quoted TeX passage and its sha256 with the
  filtered paper; the check results and the statement of every Lean card with
  `verification.json` and the facts of the build. A passage shown as HTML is checked
  through its quoted source;
- compares the site's `THIRD_PARTY_LICENSES.txt`, which the builder supplies, with the
  published files (`third_party`): every third-party file under `assets/` must be listed
  and every listed file published, and the installed pdfjs-dist must be the version that
  the lock file pins;
- checks every link of the written pages (`links`): a relative link must reach
  a file of the site and its fragment an id of that page, no link may start at
  the root of the server (GitHub Pages serves the site under a subpath), and a
  link to the repository's source must name a full commit; other addresses on
  the web are not fetched.

Without JavaScript, the `/lean/` page is a list of cards, each with its page and a link
into the PDF, and a list of the pages, where the links `#p<n>` of the visual view land;
the `/visual/` pages need no JavaScript.

Check the marked text on the rendered pages against the source before publishing.
Try the first and last words of a wrapped sentence, the start of its second
line, the space after the last word and both sides of a page break. Check
pages with figures, footnotes and many declarations. For a shared passage,
open each declaration from the selector and check its link. The main theorem
has priority when the regions coincide. Save screenshots of any mismatch and
repeat the same actions after a fix. Use the expected declaration from the
source when judging the result. A successful build alone cannot establish
that a highlight covers the intended words.

`interactions` serves a built site from a local address under a subpath, as
GitHub Pages serves a project site, and drives a headless Chromium with a
window of 1280 by 900 pixels through the Chrome DevTools Protocol: without
JavaScript the `/lean/` page lists every card with its page; a page of the
paper is drawn and the viewer reports no error; in the two-column view with
its rail of cards, `#m<n>` pins the card of passage n and shows its region,
and `#p<n>` brings page n to the top, or into view when the document ends
before it can. The hover check requires the expected declaration to appear
or to be available in the selector. The checks exercise Details, Close,
reopening a passage and Tab followed by Enter. At 400 pixels each card sits
under its page. The selected card opens at the bottom of the screen with the
passage in view. The checks also verify that requests succeed and regions, Details buttons and
drawings carry the attributes a screen reader uses. The `/visual/` pages
run no script. Each wait is at most 30 seconds (a number the agent chose). A
browser that cannot be started or reached is `not run`, and the browser and
the local server are stopped whatever happens. No screen reader runs, and no
browser other than Chromium.

The sha256 shown for a quoted passage is that of the filtered lines. The TeX
filter keeps line numbers, so the lines match the repository; the sha256
matches only when the repository holds the filtered text.

## When the template changes

Carry its changed text over to the repository of every paper, and run `check` there until
`template_text`, which names the first place where a file differs, and `places_to_fill` find
nothing. Only the fixed text is carried over. What was filled in stays: the places to fill,
the settings of the scripts, the list of labels, `lakefile.toml`, `lean-toolchain`,
`comparator.json`, `Meta/AxiomsAudit.lean`, and the libraries that `verify.yml` gives to
`Meta/SiteFacts.lean`. A place that is new or asks for something else is filled again. No
check finds such a place: compare the old template with the new one.

## Limits

The site has no screenshots and no explanations of the statements, and there is none for a
layout of two columns. The audit fails for a main theorem that needs fewer than the three
standard axioms, as in TSTJ-Small-Treewidth. Most items of `ready` are looked at by hand, so
it cannot report `ready`. Verify has not yet run on GitHub in this form; the workflow of
TSTJ-Small-Treewidth, which it follows, took 76 minutes.

## Credits

- The Lax archive (https://laxarchive.org) by Édouard Bonnet, Jan Dreier and Clemens
  Kuske: the notation of the marks and the design of the paper view. The implementation is
  independent and uses no code, styles, text or other assets of Lax.
- TSTJ-Small-Treewidth by Niranka Banerjee and Duc A. Hoang, Apache-2.0: the form of the
  repository, its documents, the workflow, the three scripts and the challenge.
- math-paper-skills (https://github.com/amelieloher/math-paper-skills), skill
  `visual-paper`, commit fb1899d, Copyright (c) 2026 Scott Armstrong and Amélie Loher,
  CC BY 4.0: the method of the visual paper, restated in our own words and changed: the
  site is built from the paper's own repository, its pages are static, one for each
  statement, and the Lean status comes from the records of Verify. Its design is also
  inspired by https://scottnarmstrong.github.io/hcp-visual-paper/ and
  https://amelieloher.github.io/DF-visual-paper/; nothing of these two sites is copied.
- HighContrastHomogenization (https://github.com/scottnarmstrong/HighContrastHomogenization)
  by Scott Armstrong, Tuomo Kuusi and Amélie Loher, Apache-2.0: the first form of the
  correspondence table, of the axiom audit and of the statements to check.
- LeanAutoformalizationSkills (https://github.com/scottnarmstrong/LeanAutoformalizationSkills):
  the idea of removing preinstalled tools from GitHub's runner to make room for Mathlib.
- Related: leanblueprint (https://github.com/PatrickMassot/leanblueprint), which this lane
  does not use.
