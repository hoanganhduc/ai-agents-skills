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
2. Fetch the prebuilt Mathlib files: `lake exe cache get`.
3. Build the library: `lake build -q`. A good build prints no warning and no
   `declaration uses 'sorry'`.
4. Print the axioms of the main theorems:
   `lake env lean {{LEAN_PACKAGE}}/Meta/AxiomsAudit.lean`. Each main theorem
   should depend on no axiom, or only on some of `propext`, `Classical.choice`
   and `Quot.sound`.
5. Judge each main theorem with the lean-strict-verification-gate of
   [ai-agents-skills](https://github.com/hoanganhduc/ai-agents-skills), at the
   commit stored in the repository variable `AAS_COMMIT`:
   `challenge-freeze --source-dir audit/<Theorem>`, which builds and exports
   the Challenge in a sandbox, then `comparator --paranoid`.
   `.github/workflows/comparator.yml` shows the exact commands.

## What GitHub Actions checks

- `verify-lean.yml`, on every push to `main`, on pull requests and by hand:
  installs the pinned Lean release, checked against its sha256; builds the
  library and fails on any warning, info message or `sorry`; checks that every
  main theorem in `companion/correspondence.json` appears exactly once in the
  output of `AxiomsAudit.lean` and uses only the axioms listed for it.
- `comparator.yml`, on every push to `main` and by hand, never on pull requests:
  freezes each Challenge on the runner, where the gate builds and exports it in
  a bubblewrap sandbox, and judges the library's proof against it with the
  gate, with `--paranoid`, in the same sandbox. A theorem without a Challenge is
  reported as "no frozen statement".
- `site.yml`: by hand only. This version of the template does not build the
  website yet; the workflow stops with an error.

## Limits of the Lean checks

- The checks trust the Lean kernel, Mathlib, the pinned Lean release,
  bubblewrap, the gate at the pinned commit of ai-agents-skills, and the machine
  that ran them (a GitHub runner, or the author's machine).
- The main theorems may use the axioms `propext`, `Classical.choice` and
  `Quot.sound`.
- No machine checks that a Lean statement means the same as the printed one.
  [CORRESPONDENCE.md](CORRESPONDENCE.md) records who compared them, and when.
- The comparator compares statements symbol by symbol, and it checks only the
  main theorems that have a Challenge.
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

## How this repository was made

<!-- fill: who wrote the Lean code and how (for example, AI agents supervised by the author), who reviewed the statements, and the models and tools used -->

## Website build tools

This version of the template builds no website.

## Citation, licence and contact

- Citation: [CITATION.cff](CITATION.cff).
- Licence: the code is under the Apache License 2.0 ([LICENSE](LICENSE)); the
  paper text in `paper/` is under {{PAPER_LICENSE}} ([paper/LICENSE](paper/LICENSE)).
- Contact: <!-- fill -->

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

**Third-party software.** This version of the website ships no third-party
file; when it does, each is listed with its version and licence text in
[THIRD_PARTY_LICENSES.txt](THIRD_PARTY_LICENSES.txt).

**Related tools.** Dependency graphs of formalization projects are familiar
from leanblueprint, https://github.com/PatrickMassot/leanblueprint; this site
does not use it.
