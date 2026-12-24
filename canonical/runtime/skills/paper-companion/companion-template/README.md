<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- Fill every "fill:" comment, then delete it, before the first commit. -->
# {{PAPER_TITLE}}

This is the companion repository of the paper *{{PAPER_TITLE}}* by {{AUTHORS}},
[arXiv:{{ARXIV_ID}}](https://arxiv.org/abs/{{ARXIV_ID}}). It holds the LaTeX
source of the paper, a Lean 4 formalization of its main results, the GitHub
Actions that check the Lean code, and the source of the companion website.

<!-- fill: the link to the website, and the badges of verify-lean and comparator -->

A badge shows only whether the latest run of a workflow on the main branch
passed. A red badge can also mean that the runner failed, for example because
it ran out of disk or the sandbox did not start.

## Main results

<!-- fill: one row per main theorem, in the order of companion/correspondence.json -->

| In the paper | Lean name | File |
|---|---|---|

[CORRESPONDENCE.md](CORRESPONDENCE.md) puts each printed statement next to its
Lean statement and records who compared them, and when.

## Scope and faithfulness

<!-- fill: every place where a Lean statement differs from the printed one, such as narrower hypotheses, a different conclusion or a different formulation; write "none" only after the comparison is done -->

## Consistency checks of the definitions

<!-- fill: the lemmas showing that the definitions mean what the paper means and that the hypotheses can be met; if there are none, keep the next paragraph -->

This repository does not yet check that its definitions are non-vacuous. A
definition copied into a Challenge can be vacuous without the comparator
noticing, because the Challenge and the proof use the same definition.

## Checks against frozen statements

<!-- fill: one row per main theorem with a frozen statement -->

| Statement | Main theorem | Proved in |
|---|---|---|

Each `audit/<Theorem>/` is a frozen statement of a main theorem, called the
Challenge. Its root file `AASChallenge.lean` states the theorem and ends in
`sorry`; the other files copy, under the same module names, the declarations
the statement uses from this library and its dependencies, with the same
import lines, so that Lean elaborates them as it does here. The Challenge
imports nothing else outside Mathlib. The comparator accepts the library's
proof only if it proves exactly the frozen statement, with the same
definitions, uses only the permitted axioms, and every kernel bundled with Lean
accepts it.

## How to build and check

<!-- fill: the measured time of each step -->

1. Install the Lean release named in `lean-toolchain`.
2. Before Lake runs, check what it will read: the repository has no
   `lakefile.lean`, which Lake would run, commits nothing under `.lake` and no
   build output, and has no `.lake/package-overrides.json`; `lakefile.toml`, in
   printable ASCII, uses only `[[lean_lib]]` entries with a name and roots,
   `[[require]]` entries with a plain name, an https git address and a full
   commit, `[leanOptions]`, and the keys `name`, `version`, `defaultTargets`,
   `allowNonModules` and descriptive keys, with no `srcDir`, `globs`,
   `buildDir`, `subDir`, extra Lean arguments or executables, and no library
   root under `Init`, `Lean`, `Std`, `Lake`, `Mathlib`, `Cache` or `Batteries`,
   which `lake exe cache get` compiles. In `lake-manifest.json`, `packagesDir`
   is `.lake/packages`, `lakeDir` is `.lake`, and there is no key Lake does not
   write; every entry is a git package with a plain name, an https address that
   is no path of the repository, a full commit, no `subDir`, plain
   `configFile` and `manifestFile` names and no key Lake does not write; and
   each requirement of `lakefile.toml` is its own entry with the same address
   and commit. A plain name, once Lake's `«»` escape is removed, is a letter,
   digit or `_` followed by letters, digits, `_`, `.` or `-`, so not `.` or
   `..`: Lake uses it as a folder name under `.lake/packages`. Then fetch the
   prebuilt Mathlib files: `lake exe cache get`; it must leave the commit
   checked out and its Lean files as they were.
3. Before anything is compiled, scan every `.lean` file of the repository
   outside `.lake` and `.git` with the scan of the
   lean-strict-verification-gate of
   [ai-agents-skills](https://github.com/hoanganhduc/ai-agents-skills), at the
   commit stored in the repository variable `AAS_COMMIT`. The scan refuses what
   runs code, or widens what the proofs rest on, when Lean compiles or checks a
   file: `#eval`, `#exit`, `#check_failure`, `#guard_msgs`, `IO.Process`,
   `run_cmd`, `run_tac`, `elab`, `elab_rules`, `by_elab`, elaborator
   attributes (`command_elab`, `term_elab`, `tactic`), `initialize`,
   `@[extern]` and other foreign declarations, `axiom`, `unsafe`,
   `native_decide`, `decide +native`, `ofReduceBool`, `ofReduceNat`,
   `trustCompiler`, `reduceBool` and `reduceNat`; outside `audit/`, also
   `sorry`, `admit` and `sorryAx`. A file outside `audit/` may import only
   Lean's own modules, the packages `lake-manifest.json` pins and the
   repository's own modules; a Challenge file, only Lean's own modules, Mathlib,
   the packages Mathlib pins and the files of its Challenge. A library root that
   is also a module root of a pinned package is refused, since Lake would look
   that package's modules up in the repository first.
4. Build the library: `lake build -q --iofail`. A good build prints no warning
   and no info message, so no declaration uses `sorry`; `--iofail` makes info
   messages, such as the output of `#eval`, fail the build, which `-q` alone
   would hide. The build also fails when Lake built a module the scan did not
   read.
5. Print the axioms of the main theorems:
   `lake env lean {{LEAN_PACKAGE}}/Meta/AxiomsAudit.lean`. Each main theorem
   should depend on no axiom, or only on some of `propext`, `Classical.choice`
   and `Quot.sound`.
6. Audit the axioms of every theorem and lemma of the library, and of every
   other declaration of the library that the paper marks, with the gate's
   `axiom-audit --strict`, and replay every module of the library in Lean's
   kernel with the gate's `kernel-check --strict`.
7. Judge each main theorem with the gate:
   `challenge-freeze --source-dir audit/<Theorem>`, which builds and exports
   the Challenge in a sandbox, then `comparator --paranoid`.

The paper-companion lane of ai-agents-skills runs steps 2 to 6 with its command
`lean-checks --mathlib-cache` and step 7 with `judge`, as the workflows below
do; it reads the axioms of step 5 from the declarations themselves, walking
them as Lean.CollectAxioms does but gathering a cycle's axioms as one, rather
than from printed output, and a name passes step 6 only when the gate and that
walk agree. Its `check` runs both on the author's machine, where Mathlib's
files are already fetched; there, .lake content counts as the author's own
build, so check a repository received from someone else as a fresh clone of it.

## What GitHub Actions checks

- `verify-lean.yml`, on every push to `main`, on pull requests and by hand:
  installs the pinned Lean release, checked against its sha256, and runs steps 2
  to 6 with `lean-checks`: it checks `lakefile.toml` before Lake runs and only
  then fetches Mathlib's prebuilt files; scans the sources before anything is
  compiled; builds the library and fails on any warning, info message or
  `sorry`, or on a module the scan did not read; checks that every main theorem
  in `companion/correspondence.json` uses only the axioms listed for it; and
  runs the gate's axiom audit and kernel replay. It saves the results,
  with the fingerprint of the Lean content they belong to and the facts of the
  marked Lean names that the site's cards show, as the artifact
  `verify-lean-results`.
- `comparator.yml`, on every push to `main` and by hand, never on pull requests:
  runs step 7 with `judge`: it freezes each Challenge on the runner, where the
  gate builds and exports it in a bubblewrap sandbox, and judges the library's
  proof against it with the gate, with `--paranoid`, in the same sandbox. A
  theorem without a Challenge is reported as "no frozen statement". The gate's
  receipt of each run stays with the results; `verification.json` gives only
  its sha256.
- `site.yml`: by hand only, on `main`. It gathers the latest results of
  `verify-lean` and `comparator` whose Lean content matches this commit,
  including results that failed, from runs started by a push or by hand,
  never from pull requests, into `verification.json`; builds the PDF, the
  Lean view and the visual view with the paper-companion lane of
  ai-agents-skills at the commit in `AAS_COMMIT`; and writes a summary that
  lists failures first. It publishes to GitHub Pages only when the run is
  started with "publish" ticked; give the `github-pages` environment a required
  reviewer so that publishing also waits for the author's approval.

The results that `verify-lean` and `comparator` save are artifacts, which GitHub
deletes after the repository's retention period (90 days unless the repository
sets fewer). Run `site.yml` before then, or keep the results elsewhere.

## Limits of the Lean checks

- The checks trust the Lean kernel, Mathlib and the other packages
  `lake-manifest.json` pins (Lake runs their configuration, a `lakefile.lean`
  included, and compiles them; they are not scanned), the pinned Lean release,
  bubblewrap, the gate at the pinned commit of ai-agents-skills, and the machine
  that ran them (a GitHub runner, or the author's machine). A change to the
  pinned packages is a change of what the checks trust; review it as code.
- The main theorems may use the axioms `propext`, `Classical.choice` and
  `Quot.sound`.
- No machine checks that a Lean statement means the same as the printed one.
  [CORRESPONDENCE.md](CORRESPONDENCE.md) records who compared them, and when.
- The comparator compares statements symbol by symbol, and it checks only the
  main theorems that have a Challenge.
- The axiom audit names declarations one by one, so it cannot check a private
  declaration; `verification.json` lists what it could not check individually.
- A definition can be vacuous; see "Consistency checks of the definitions".
- The sha256 of each Challenge is stored in this repository, so it only catches
  accidental edits. The author keeps the Challenges correct.
- A result produced on the author's machine is the author's report. Logs on
  GitHub expire.

## Imported formalizations

<!-- fill: for each imported Lean project, its repository, pinned commit, licence and the files used; or "none" -->

## Repository layout

- `paper/`: LaTeX source of the paper. Passages that match a Lean declaration
  are wrapped in `% lax begin <Lean name>` and `% lax end`.
- `{{LEAN_PACKAGE}}/`: the Lean library; `{{LEAN_PACKAGE}}/Meta/AxiomsAudit.lean`
  prints the axioms of the main theorems.
- `audit/`: one frozen statement (Challenge) per main theorem, outside the
  Lake project; the comparator gate builds each in a workspace of its own.
- `companion/correspondence.json`: for each main theorem, its label in the
  paper, its Lean name, its Challenge and sha256, its permitted axioms and the
  state of the comparison with the paper.
- `.github/workflows/`: the three workflows above.

## Website build tools

The site is built by `site.yml` with pdfLaTeX, biber, pandoc, poppler and
Graphviz from Ubuntu, and with pdf.js, Shiki and KaTeX at the versions that
`tools/paper-companion/package-lock.json` of ai-agents-skills pins at the
commit in `AAS_COMMIT`. Lean code is coloured and formulas are written when the
site is built; of these libraries, only pdf.js is published with the pages.

## Citation and licence

- Citation: [CITATION.cff](CITATION.cff).
- Licence: the code is under the Apache License 2.0 ([LICENSE](LICENSE)); the
  paper text in `paper/` is under {{PAPER_LICENSE}} ([paper/LICENSE](paper/LICENSE)).

## Credits

**Paper and Lean view.** The view of the paper beside its Lean statements, and
the passage markers `% lax begin <name>` and `% lax end`, follow the design of
the Lax archive, https://laxarchive.org (Édouard Bonnet, Jan Dreier, Clemens
Kuske). This site is an independent implementation, is not part of Lax, and
uses no code, styles, interface text, fonts or other assets of Lax.

**Visual paper.** The visual paper follows the visual-paper method in
math-paper-skills, https://github.com/amelieloher/math-paper-skills, skill
`visual-paper`, commit fb1899d. Copyright (c) 2026 Scott Armstrong and Amélie
Loher. Licensed under the Creative Commons Attribution 4.0 International
License, https://creativecommons.org/licenses/by/4.0/. We restated the method in
our own words and changed it: the site is built from the paper's own
repository, prepared locally and published after the author's review; there is
no arXiv watcher and no automatic deployment; audit verdicts use the
claim-ledger values of ai-agents-skills (`imprecise` is recorded as `partial`);
each explanation sentence shows its citations and its check on the page; pages
are static, one per statement, with static graph pictures; Lean status comes
from this repository's own verification records; figures are made with our own
tools; planted-error trials run only with the author's consent for each trial,
and rates and sample sizes are the author's choice; pages are checked in
Chromium only, not in WebKit; site prose follows the author's writing rules.
The design is also inspired by two visual companions:
https://scottnarmstrong.github.io/hcp-visual-paper/, to Armstrong, Kuusi and
Loher, *Homogenization at a polynomial scale in high contrast*, and
https://amelieloher.github.io/DF-visual-paper/, to Loher, Mooney and Mouhot,
*Döblin–Fourier cancellation and kinetic Aleksandrov estimates*. We found no
licence that grants reuse of those sites' own code, styles, text or images, and
this site uses none of them.

**Lean checks and README.** The README layout, the correspondence table, the
axiom-audit module and the frozen Challenge statements that the comparator
checks the library against are modelled on HighContrastHomogenization,
https://github.com/scottnarmstrong/HighContrastHomogenization (Armstrong, Kuusi,
Loher; Apache-2.0). Files adapted from it keep its licence notice and state what
was changed. The comparator checks run Lean's `lake comparator` through the
lean-strict-verification-gate of ai-agents-skills. Removing preinstalled tools to
make room for Mathlib on a GitHub runner is inspired by
LeanAutoformalizationSkills,
https://github.com/scottnarmstrong/LeanAutoformalizationSkills.

**Third-party software.** The website publishes pdf.js (Apache-2.0) with its
licence text; [THIRD_PARTY_LICENSES.txt](THIRD_PARTY_LICENSES.txt) lists every
third-party file published with the website. When `AAS_COMMIT` changes, set the
pdfjs-dist version in that file to the one `tools/paper-companion/package-lock.json`
of ai-agents-skills pins at that commit; the site workflow's `third_party` check
fails until they match.

**Related tools.** Dependency graphs of formalization projects are familiar
from leanblueprint, https://github.com/PatrickMassot/leanblueprint; this site
does not use it.
