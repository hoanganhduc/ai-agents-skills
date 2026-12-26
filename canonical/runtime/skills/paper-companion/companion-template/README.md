<!-- fill: each place marked in this way, and change nothing else: this text is the same in every repository. Text in quotation marks is copied word for word. -->
# {{PAPER_TITLE}}

<!-- fill: "**[Companion website]({{WEBSITE}}):** the pages of the paper with the Lean statement next to each formalized passage, and a page for each numbered statement."; or nothing without a website, as for a paper with a two-column layout or a private repository on GitHub's free plan -->

## 1. Overview and pinned paper

This Lean project formalizes results from *{{PAPER_TITLE}}* by {{AUTHORS}} ([arXiv:{{ARXIV_ID}}](https://arxiv.org/abs/{{ARXIV_ID}})). A copy of the paper is in [paper/](paper/). Its source, [paper.tex](paper/paper.tex)<!-- fill: "and [refs.bib](paper/refs.bib)"; or nothing when paper.tex contains the bibliography -->, is <!-- fill: "version N of the paper", for a paper that is not on arXiv with its date, such as "version 2 of the paper (3 May 2027)"; or, once arXiv shows this version, "the version submitted to arXiv as [version N](https://arxiv.org/abs/{{ARXIV_ID}}vN), except for changes that the PDF does not show" -->, and [paper.pdf](paper/paper.pdf) is compiled from it. <!-- fill: from version 2 on, "[CHANGES.md](paper/CHANGES.md) lists the changes in each version."; otherwise nothing --> All paper references use this copy. Statement numbers and page numbers are those printed in [paper.pdf](paper/paper.pdf). <!-- fill: when the paper counts claims afresh in each proof, "A claim is named after the statement in whose proof it appears; for example, Claim 1 of Lemma 5 is the claim printed as Claim 1 in the proof of Lemma 5.", with one of its claims; otherwise nothing --> Line numbers refer to [paper.tex](paper/paper.tex), where the comments `% lax begin <Lean name>` and `% lax end` enclose each passage that the Lean code formalizes. The [statement index](CORRESPONDENCE.md) quotes each statement from it.

<!-- fill: what the project contains besides the results of the paper, such as the hardness of the source problem of a reduction, or where that hardness is proved; or nothing --> [{{MAIN_FILE}}]({{MAIN_FILE}}) contains the main results.

The Lean formalization is by <!-- fill: its authors -->. It uses [Mathlib]<!-- fill: the other libraries that lakefile.toml requires, in this form; or nothing -->. The project includes files and passages adapted from <!-- fill: how many, such as "another project" or "three other projects" -->, listed with their authors in [NOTICE.md](NOTICE.md).

## 2. Main results

| Declaration in `{{MAIN_MODULE}}` | Result | External premise |
| --- | --- | --- |
<!-- fill: one row for each theorem of comparator.json, in its order: | [`name`](file#Lline) | the result, in one sentence | the published result that the Lean statement takes as a hypothesis, in a few words, or "None" | -->
<!-- fill: when the paper builds on a published result that the Lean statement does not assume, the row says so, such as "None. The hardness of NCL is proved in Lean, see [Section 3](#3-external-premises-and-their-provenance)." or "None. The proof does not use the hardness of NCL, see [Section 3](#3-external-premises-and-their-provenance)." -->

<!-- fill: what the definitions in these statements mean, with links, such as what complete for a class of instances means -->

## 3. External premises and their provenance

<!-- fill: one of these openings.
When a Lean statement takes a published result as a hypothesis: "The following premises appear as arguments in the Lean statements. The source references identify their provenance. The proofs in this project start from the stated premises. That the published results hold in exactly these forms is not proved in Lean." When the paper builds on further published results, their items follow after this sentence: "The paper also takes the following results from published work. The proofs in this project do not assume these results."
When none does, but the paper builds on published results: "No premise appears as an argument in the Lean statements of the main results. The paper takes the following results from published work. The source references identify their provenance. The proofs in this project do not assume these results."
When there is neither: "No premise appears as an argument in the Lean statements of the main results, and the paper takes no premise from published work." -->

<!-- fill: one item for each of these published results, in this form: "- **Name.** " what the result says. "The source of this premise is" (or "of this result is") the authors, [the title](its link), the place in it. For a premise, a link to its Lean formulation. For a result that is not assumed, where Lean proves it, or what the proof uses instead, with a link to the line. -->

## 4. Correspondence and scope

[CORRESPONDENCE.md](CORRESPONDENCE.md) maps <!-- fill: such as "all 40" or "44 of the 46" --> numbered statements to Lean<!-- fill: such as ", including Remark 8"; or nothing -->. <!-- fill: "It also covers" the marked passages outside these statements, such as "It also covers the pathwidth footnote in Section 6 of the paper."; or nothing --> <!-- fill: what is not formalized, in short sentences that a reader understands without another file: which statement, clause or open problem, what it says, what the paper uses it for, and what the Lean proofs of the main results use instead, such as "Proposition 2 is not formalized. It states that Problem X is NP-complete, and the proof of Theorem 1 in the paper starts from it. The Lean proof starts from the NP-completeness of Problem Y in Mathlib instead."; or nothing -->

<!-- fill: the representation choices: each place where Lean uses another formulation, is more general or is narrower than the paper, with a link, and which equivalences are not proved in Lean -->

## 5. Faithfulness and trust checks

The [generator](scripts/gen_correspondence.py) reads the numbered statements and the marks from [paper/paper.tex](paper/paper.tex) and the declarations from the Lean files. It stops if a mark names no declaration of the project, if a numbered statement has neither a mark nor a note, or if the quotation of a main result in [Challenge.lean](Challenge.lean) differs from the paper. The other comments of the challenge files are not checked. The <!-- fill: with COUNTED = True in the generator, "numbers and labels"; with COUNTED = False, "labels" --> must also agree with [an independent list](scripts/expected_paper_labels.tsv), which guards against silent removals. The <!-- fill: with COUNTED = True, "page numbers"; with COUNTED = False, "statement numbers and page numbers" --> come from this list. The index records representation choices for readers comparing the paper with Lean. Checking the numbers and quotations does not establish semantic equivalence.

[The audit](Meta/AxiomsAudit.lean) prints the dependencies of the main results and of all other declarations that the paper marks. Its list must agree with the marks. Each main result must use exactly `propext`, `Classical.choice` and `Quot.sound`. The other declarations may use any subset. An explicit premise is part of the type and does not appear in this list of axioms.

[Challenge.lean](Challenge.lean) states the main results without proofs<!-- fill: ", and the files in [Challenge/](Challenge/) repeat every definition of this project behind these statements. They import"; or, when the statements use no definition of this project, ". It imports" --> only [Mathlib]<!-- fill: the other libraries of CHALLENGE_IMPORTS in scripts/check_inventory.py, in this form; or nothing -->, so the claims can be read there without the rest of the project. `lake comparator` checks that `{{MAIN_MODULE}}` proves the same statements, that the definitions on both sides agree, that the proofs use only the three axioms above, and that the Lean kernel accepts them. The [configuration](comparator.json) lists the theorems and the permitted axioms. Whether the definitions express the notions of the paper is again left to the reader.

The inventory check follows imports from the default targets, the two modules in [Meta/](Meta/) and `Challenge.lean`. It also checks the libraries of the [Lake configuration](lakefile.toml) and that the challenge and the project do not import each other. The source scan rejects `sorry`, `sorryAx`, `admit`, `axiom` declarations and `native_decide` outside comments and strings. The only exceptions are the placeholder proofs in `Challenge.lean`. The scan reads only the source text and can miss unusual forms, such as code inside an interpolated string (`s!"…{…}…"`). On the compiled default targets, `lake check` replays the public declarations and everything they use through the kernel and rejects every use of an axiom other than the three above.

## 6. Build instructions

The build needs Linux with Bash, Git, `nice` and `ionice`, [elan](https://github.com/leanprover/elan), Python 3.11 or later and network access for the first download. The scripts use only the Python standard library.

The [toolchain](lean-toolchain) selects Lean {{LEAN_VERSION}}. The [manifest](lake-manifest.json) pins [Mathlib] at [`{{MATHLIB_REV}}`](https://github.com/leanprover-community/mathlib4/tree/{{MATHLIB_REV}}) and fixes its dependencies. <!-- fill: "It also pins" the other libraries of lakefile.toml "at" their commits, in the same form; or nothing --> The following commands run from the project root. Here `lake exe cache get` downloads the prebuilt [Mathlib] files. Without it, `lake build` compiles [Mathlib] from source, which is very slow.

```bash
set -eo pipefail
lake exe cache get
nice -n 19 ionice -c3 lake build
nice -n 19 ionice -c3 lake build Meta.AxiomsAudit 2>&1 | \
  python3 scripts/check_axioms.py
python3 scripts/check_inventory.py
python3 scripts/check_axioms.py --scan
python3 scripts/gen_correspondence.py --check
```

Two further checks require a working [Bubblewrap](https://github.com/containers/bubblewrap) sandbox. The first replays the default targets through the kernel, and the second compares `{{MAIN_MODULE}}` with `Challenge.lean`:

```bash
nice -n 19 ionice -c3 lake check
nice -n 19 ionice -c3 lake comparator --config comparator.json
```

To regenerate the index after a change of the marks, run `python3 scripts/gen_correspondence.py` without `--check`.

## 7. Layout

| Path | Contents |
| --- | --- |
| [paper/](paper/) | The paper: source and compiled PDF |
<!-- fill: one row for each Lean library: | [Name.lean](Name.lean), [Name/](Name/) | what it contains | -->
| [Challenge.lean](Challenge.lean)<!-- fill: ", [Challenge/](Challenge/)"; or nothing without this folder --> | The main results as statements without proofs<!-- fill: ", and the definitions behind them"; or nothing without this folder --> |
| [Meta/](Meta/), [scripts/](scripts/) | Axiom audit, inventory, source scan and correspondence checks, and the program that prints the data for a companion website |
| [site/](site/) | Website builder, browser checks and locked JavaScript dependencies |
| [CORRESPONDENCE.md](CORRESPONDENCE.md) | Statement index: each paper statement with its Lean declarations |
| [lakefile.toml](lakefile.toml), [lake-manifest.json](lake-manifest.json), [lean-toolchain](lean-toolchain), [comparator.json](comparator.json) | Build, dependency and comparator configuration |
| [LICENSE](LICENSE), [NOTICE.md](NOTICE.md), [licenses/](licenses/) | Licence, third-party components and their licence texts |
| [CITATION.cff](CITATION.cff), [formalization.yaml](formalization.yaml) | Citation and project metadata |

The default targets of the [Lake configuration](lakefile.toml) import every module except those in [Meta/](Meta/) and the challenge. <!-- fill: which files import only part of a folder; or nothing -->

## 8. CI

[Verify](.github/workflows/verify.yml) runs only when someone starts it, for example from the Actions tab. It uses read-only repository permissions and the [Mathlib] cache. It first removes unused preinstalled software from the runner to free disk space, installs Bubblewrap and lifts the runner's restriction on unprivileged user namespaces, which Bubblewrap needs. It then runs `lake check`, `lake comparator` and the separate axiom audit, saves the statement and docstring of each marked declaration for a companion website, and runs the inventory and source checks and the correspondence check. The comparator, the audit and the saving run only if `lake check` succeeds, and the other three checks run even if it fails. The `verification` artifact contains `verification.json` and, when available, the printed axioms and the saved statements. `verification.json` records the commit, the workflow run and attempt, the outcome of each step from the checkout to the correspondence check, the status of `lake check`, and a SHA-256 digest of the files in the working directory at the end of the run, without `.git`, `.lake`, caches and logs. The digest is `null` if the checkout fails.

The **Build site** job uses the `verification` artifact from that run and checks out the same commit. It builds the Visual and Lean views with [the website builder](site/build_site.py) and tests the pages in Chrome. The home page links to the run that produced the results. A failed check can appear on the site if the data needed to build it are available. If the Lean statements or axiom report are missing, the build stops. After the browser checks pass, the website is available for download as the `site` artifact. Publication on GitHub Pages is a separate step.

<!-- fill: only when the project proves results beyond the statements of the paper, one section about them: "## 9. " and their name; the numbers of the sections below then rise by one. Otherwise nothing. Those in comparator.json also belong in BEYOND in scripts/gen_correspondence.py. -->

## 9. AI-use disclosure

<!-- fill: "The Lean formalization was written mainly with" the tool, "using the model" or "using the models" their names; or "No AI tool was used to write the Lean formalization." The user says which tools and models are named, and each has the official name that its maker uses. -->

## 10. Citation

To cite the paper:

```bibtex
@<!-- fill: "misc"; or, for a paper that has appeared, "article" or "inproceedings" -->{<!-- fill: a key, such as AuthorAuthor2026 -->,
  author        = {<!-- fill: the authors, joined by "and" -->},
  title         = {{{{PAPER_TITLE}}}},
  <!-- fill: for a paper that has appeared, its further fields, such as journal and doi, each with a comma after it; otherwise nothing -->
  year          = {<!-- fill: the year of version 1 or, for a paper that has appeared, of its publication -->},
  eprint        = {{{ARXIV_ID}}},
  archivePrefix = {arXiv},
  primaryClass  = {<!-- fill: the primary class on arXiv, such as cs.DS -->}
}
```

To cite the Lean formalization:

```bibtex
@misc{<!-- fill: the same key, ending in Lean -->,
  author       = {<!-- fill: the authors of the formalization, joined by "and" -->},
  title        = {{Lean formalization of {{PAPER_TITLE}}}},
  year         = {<!-- fill: the year -->},
  howpublished = {\url{https://github.com/{{REPOSITORY}}}}
}
```

[CITATION.cff](CITATION.cff) gives the same citations in machine-readable form. [formalization.yaml](formalization.yaml) describes the project in the [formalization.yaml v0.4 format](https://github.com/mathlib-initiative/formalization.yaml).

## 11. Licence

The project uses the [Apache License 2.0](LICENSE). The copy of the paper in [paper/](paper/) <!-- fill: "uses {{PAPER_LICENSE_LINK}}, the licence of the paper on arXiv"; or, when arXiv does not have it under this licence, "uses {{PAPER_LICENSE_LINK}}"; or, when its authors give no public licence, "has no public licence, and all rights stay with its authors" -->. The Python programs in [site/](site/) use [GPL-3.0-or-later](site/COPYING). [NOTICE.md](NOTICE.md) lists the third-party components and their licence texts.

<!-- fill: one line in the form of the next one for each other library that the text names; or nothing -->
[Mathlib]: https://github.com/leanprover-community/mathlib4
