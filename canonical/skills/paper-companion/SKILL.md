---
name: paper-companion
description: Build a companion repository for a mathematics paper from an ordinary Lean project - the paper, its Lean code, GitHub Actions that check the Lean, and a GitHub Pages site with a paper-and-Lean view and a visual paper. Use when the user asks for a companion repository or website of a paper; Lax submissions use lax-formalization instead.
---

# Paper companion

One repository per paper holds the LaTeX source in `paper/`, an ordinary Lean
4 project, three GitHub Actions workflows and the source of a two-part website:
`/lean/`, the paper beside its Lean statements (inspired by the Lax archive,
https://laxarchive.org, and credited as such), and `/visual/`, a
statement-by-statement version of the paper (no explanations yet). This lane is
separate from `lax-formalization`: it never
edits a file of that lane, and it calls that lane's TeX filter unchanged.

## Steps

1. Agree with the user which paper, which Lean project and which main theorems.
   The original paper and the research repository are never edited; the
   companion repository holds copies.
2. On the user's request, run `init` on the paper repository. Show the plan;
   files are added only with `--apply` after the user approves the list. An
   existing file is never overwritten. When `paper/` holds the paper, `init`
   also writes the records of the visual paper, `companion/visual/items.json`,
   `steps.json` and `macros.json`: each numbered result of the filtered paper,
   its proof, the sha256 of their source lines, and the paper's one-line macro
   definitions, which form the one macro table of the site.
3. Prepare the Lean project. In `lakefile.toml`, keep `allowNonModules = true`:
   with Lake 4.37, every file without a `module` header that imports Mathlib
   repeats a warning for every job, which filled 11 GB of log in one trial.
   Keep `lakefile.toml` within the grammar `lean-checks` reads (see Runtime),
   and `lake-manifest.json` as Lake writes it for pinned https git packages; a
   `lakefile.lean` is refused, since Lake runs it.
   Write `lake-manifest.json` before the first build, build with
   `lake build -q --iofail` (`-q` alone hides info messages such as `#eval` output),
   and do not keep the full Lake output on disk. Check free disk and memory
   first (`get-available-resources`); call Lean tools by the absolute path of
   the pinned toolchain, not through elan.
4. For each main theorem: wrap its passage in `paper/` between
   `% lax begin <Lean name>` and `% lax end`; write its Challenge directory
   `audit/<Theorem>/`: `AASChallenge.lean`, which states the theorem and ends
   in `sorry`, and copies of the modules its definitions come from, under
   their own names and with their own import lines (a private name includes
   its module's name, and other imports change the instances Lean picks);
   record its path, the gate's files digest and the proving module in
   `companion/correspondence.json`. The user
   approves each Challenge and its sha256, and compares each Lean statement
   with the paper; only the user sets the comparison status to `accepted`.
5. Run `check` until nothing fails, then `ready`; with `--lean-bin` it also
   runs the steps of the workflows on this machine. A step that did not run is
   `not_run`, never `pass`. The TeX filter stops at its first refusal; `check`
   and `preview` call it again with each refused line blanked, so they list
   every refusal as `file:line: reason` (a refusal after the first can be a
   consequence of an earlier one). When the paper changes, `check` names every result
   whose source lines changed; after the user reviews the change, remove the
   changed record files and run `init --apply` to write them again.
6. Publication, each step only after the user approves it: push the AAS commit
   that the workflows use; review the TeX edits and the privacy list; make the
   first commit; create the GitHub repository and set the variables
   `AAS_COMMIT`, `COMPARATOR_TIMEOUT`, `COMPARATOR_MEMORY` and
   `COMPARATOR_MIN_FREE_DISK` (the user chooses the limits after a measured
   run); push; configure Pages and publish. When `AAS_COMMIT` changes, set the
   pdfjs-dist version in `THIRD_PARTY_LICENSES.txt` to the one
   `tools/paper-companion/package-lock.json` pins at that commit; preview's
   `third_party` check fails until they match.

## Ask the user before

- `init --apply`, every commit, and every edit of the copied TeX;
- creating a repository, pushing, changing repository settings or variables,
  enabling Pages and every publication;
- installing a tool, and every Challenge, sha256 or comparison status;
- sending unpublished paper text or Lean code to another agent or service.

## Runtime

```bash
bash "${AAS_RUNTIME_ROOT:-$HOME/.local/share/ai-agents-skills/runtime}/run_skill.sh" \
  skills/paper-companion/run_paper_companion.sh check --repo <paper repository>
```

On Windows, the PowerShell entrypoint runs the same offline commands:

```powershell
$runtime = if ($env:AAS_RUNTIME_ROOT) { $env:AAS_RUNTIME_ROOT } else { "$env:LOCALAPPDATA\ai-agents-skills\runtime" }
& "$runtime\run_skill.ps1" "skills/paper-companion/run_paper_companion.ps1" check --repo <paper repository>
```

Commands: `init --repo R [values] [--apply]`, `check --repo R [--lean-bin BIN
--out DIR [--store S --comparator-timeout T --comparator-memory M
--comparator-min-free-disk D [--comparator-lean-threads N]] [--node-modules NM
[--browser B]]]`, `interactions --site DIR --browser B`,
`lean-checks --repo R
--lean-bin BIN --out DIR [--mathlib-cache]`, `judge --repo R --out DIR [--store S] [--input DIR]
[--timeout T --memory-limit M --min-free-disk D] [--lean-threads N]`,
`ready --repo R`, `preview --repo R --out DIR (--lean-bin BIN | --facts FILE) [--reference-pdf PDF]
--node-modules NM [--verification FILE] [--repository-url URL] [--commit SHA]
[--work DIR]`, `fingerprint --repo R`, `facts --repo R --lean-bin BIN --out FILE`,
`verification --repo R [--verify-lean DIR] [--comparator DIR] --out FILE`, and
`assemble-input --repo R --store S --out DIR --module M [--fetch]`, which
writes the solution directory the comparator gate reads: the import closure of
the modules M over the paper and the sources of each dependency the trusted
store does not hold, at the commit `lake-manifest.json` pins (from
`.lake/packages`, which is trusted as Lake's own clone, or fetched with git
over https). Output is one JSON object, except that arguments argparse refuses
exit 2 with a message only, and an error no check foresaw stops a command with a
Python traceback and exit 1; exit 0 means nothing failed (for `ready`, that
every item passed; for `lean-checks`, `judge`, `facts` and `interactions`, that
every check passed, so a check that did not run also exits 1 and fails the
workflows), 1 otherwise, 2 a usage error. `init` lists the template values it
still needs in `missing_values`. Outside the workflows, `.lake` content and the
checkouts in `.lake/packages` count as the author's own build: check a
repository received from someone else as a fresh clone of it.

`lean-checks` runs the Lean checks of the `verify-lean` workflow, in the
design's order, into the new directory DIR. Before any Lake command, it checks
what Lake reads first, so that nothing of the repository that Lake compiles or
runs escapes the scan. `lakefile.toml` must keep to a narrow grammar, in
printable ASCII: `[[lean_lib]]` entries with a name and roots, `[[require]]`
entries with an https git address pinned to a commit, `[leanOptions]`, and the
keys `name`, `version`, `defaultTargets`, `allowNonModules` and descriptive
keys, each line at column 0 with double-quoted strings and one-line arrays. Any
other key or form (`srcDir`, `globs`, `buildDir`, extra Lean or link arguments,
`[[lean_exe]]`, a path dependency, `subDir`) is a finding, and so is a library
root of Lean or of what `lake exe cache get` compiles (`Init`, `Lean`, `Std`,
`Lake`, `Mathlib`, `Cache`, `Batteries`). So are a `lakefile.lean` anywhere
outside `.lake` and `.git` (names compared without case), committed `.lake`
content and build outputs, a `.lake/package-overrides.json`, and a
`lake-manifest.json` that could take a package from elsewhere than its pinned
https address: every entry must be a git package with an https address that is
not a path of the repository, a full commit, no `subDir`, plain file names for
`configFile` and `manifestFile` and no keys Lake does not write, and each
requirement of `lakefile.toml` must be its own entry with the same address and
commit, since Lake takes every package from its manifest entry and only warns
when that differs; every package name, in either file, must be plain: once
Lake's `«»` escape is removed, a letter, digit or `_` followed by letters,
digits, `_`, `.` or `-`, so not `.` or `..`, since Lake uses it as a folder
name under `.lake/packages` without confining it. With `--mathlib-cache`, which also needs
the top of a git checkout with a commit, only a repository that passed all of
this runs `lake exe cache get`, and that step fails when it changed the commit
checked out or its Lean files. The packages the manifest pins are trusted, not scanned:
Lake runs their configuration, a `lakefile.lean` included, and compiles them.
Then come the scan of the lean-strict-verification-gate before anything is
compiled, over every `.lean` file of the repository outside `.lake` and `.git`
(the files of the Challenge directories in `audit/` as `stub`, all others, the
library and its `Meta/AxiomsAudit.lean` included, as `final_candidate`; notes
beside the Challenge directories are left alone; the imports each file may
name come from a rule, not from the file: Lean's roots, the roots of the
packages `lake-manifest.json` pins and the repository's own modules, and for a
Challenge Lean's roots, Mathlib, the packages Mathlib pins and its own files;
a library root that is also a module root of a pinned package is a finding,
since Lake would look that package's modules up in the repository first);
`lake build -q --iofail`, which also fails when Lake built a module the scan
did not read; the facts of the marked names, and of the declarations of marked
modules; the axioms of each main theorem, read by
`site/companion_axioms.lean` from the declarations themselves, in one walk
for all names as `Lean.CollectAxioms` walks them but gathering a cycle's
axioms as one (Tarjan's algorithm), so that no constant keeps a partial result
and each body is read once, after importing the library without running its
initializers: never from printed output, which a
library's macros or a `#print "..."` line can imitate, nor from the axioms
Lean stores for each declaration of a built module, which `#print axioms`
reads;
the gate's `axiom-audit --strict` on every theorem and lemma of the built
library modules and every other marked declaration of the library, in batches
of at most the gate's 500 declarations, where a name passes only when the
axioms that walk finds for it are among the gate's sanctioned ones;
and `kernel-check --strict`, with the pinned toolchain's `leanchecker`, on every
built library module, one module per run so that each has the gate's whole
time budget (a replay first loads the module's imports; fifty modules of the
first paper, about 12 seconds each, needed more than the default budget of one
run). A declaration the audit cannot name (private,
in an unbuilt module, or on a line it cannot read) is recorded as `not checked
individually`, and so is a marked module that holds one; when the audit or the
replay does not pass for the library, every name has the library's result; a
step that could not run is `not run` with its reason. `judge`
freezes each main theorem's Challenge on this machine with the gate's
`challenge-freeze --source-dir` and judges it with `comparator --paranoid`,
waiting first until the 1-minute load is at most the number of cores minus one
and the memory limit is available (checked up to 10 times, 30 seconds apart:
numbers the agent chose in the first GitHub trial); a theorem it did not judge
is `not run` with the reason and "no receipt"; so is a theorem whose
`allowed_axioms` is empty, since without `--permitted-axiom` the gate's
`challenge-freeze` permits its three standard axioms. `--memory-limit` takes
the gate's forms: `off`, or a whole number followed by K, M or G.
`check --lean-bin` runs `lean-checks`, then `assemble-input` and `judge` when
given the store and the three limits and `companion/correspondence.json` has
no problem, then `verification`, then `preview` when given `--node-modules` and
`lean-checks` saved the Lean facts (as in the site workflow, the site reads the
library only after its scan and build passed), each into DIR, and
`interactions` on the built site when given `--browser`.
`interactions` serves a built site from a local address under a subpath, as
GitHub Pages serves a project site, and drives a headless Chromium with a
window of 1280 by 900 pixels through the Chrome DevTools Protocol: without
JavaScript the `/lean/` page lists every card with its page; a page of the
paper is drawn and the viewer reports no error; in the two-column view with
its rail of cards, `#m<n>` pins the card of passage n and shows its region,
and `#p<n>` brings page n to the top, or into view when the document ends
before it can; the pointer over a region lights its
card; Details pins and unpins a card; Tab reaches a region, which lights its
card, and Enter pins it; at 400 pixels each card sits under the page of its
passage; every request of the pages is answered; regions, Details buttons and
drawings carry the attributes a screen reader uses; and the `/visual/` pages
run no script. Each wait is at most 30 seconds (a number the agent chose). A
browser that cannot be started or reached is `not run`, and the browser and
the local server are stopped whatever happens. No screen reader runs, and no
browser other than Chromium.

Check results belong to Lean content, not to a commit. `fingerprint` hashes the
tracked `.lean` files and `lakefile.toml`, `lean-toolchain` and
`lake-manifest.json` (in a repository without commits, the same files on disk),
and the name, allowed axioms and Challenge of each main theorem in
`companion/correspondence.json`, so a commit that changes only the paper, the
README or a review status keeps the results of the Lean it did not change.
`facts` reads the marked Lean names from the built library
(`site/companion_info.lean`) into a file tied to that fingerprint, so that a
later `preview --facts` needs no Lean toolchain; like `preview --lean-bin`, it
first runs the scan of `lean-checks` and reads nothing when the scan fails,
since reading facts loads the library. `verification` gathers
the files saved by the `verify-lean` and `comparator` workflows into
`verification.json`: it uses only results of the current fingerprint, keeps a
bounded summary of each comparator result, and records a check without a result
as `missing`. `preview` refuses facts or a verification record of other Lean
content.

`preview` builds the site into a new directory DIR: the home page, an About
page, the `/lean/` part, which draws the paper's pages with pdf.js, puts a
region on every passage between `% lax begin <Lean name>` and `% lax end`, and
shows the passage's card beside it, with a page for every Lean declaration the
cards name, and the `/visual/` part. It needs pdfLaTeX with zref, poppler's
`pdftotext`, `pdftoppm` and `pdfinfo`, pandoc, Graphviz (`dot`), Node.js, the libraries of
`tools/paper-companion/package-lock.json` installed with
`npm ci --ignore-scripts` (NM is their `node_modules`), and the paper's library
built with the toolchain whose `bin` is BIN. It:

- filters `paper/*.tex` with the lax-formalization TeX filter, unchanged, and
  lists every refusal with its line;
- compiles the filtered paper twice with the annotated-review compile, once
  with each marker replaced by a zero-size zref position
  (`site/companionpos.sty`), and reports every page whose image at 50 dpi or
  whose words differ (`marks_change_nothing`); it also compiles the author's
  unfiltered paper and compares it with the filtered one
  (`public_matches_author`), and, with `--reference-pdf`, compares the public
  build the same way with the author's PDF built from the same source with the
  same TeX installation (`reference_pdf`); a PDF built elsewhere, such as
  arXiv's, which also stamps page 1, differs at least on page 1;
- fits each passage's region to the words between its two positions, as the
  paper view of the Lax archive places passages; the parts of a word above and
  below its baseline (0.8 and 0.25 of the font size), the 2 pt margin around a
  region and two matching tolerances are numbers the agent chose
  (`site_lean.py`), and the author checks the regions on the page; a passage
  that fits no words of the page fails `positions` and is named; an end marker followed by a
  blank line ends the paragraph, a passage marked inside a table or figure
  covers the whole float, and markers in display mathematics, verbatim text,
  two-column layouts or a box outside a float are refused;
- reads each marked name from the built library with
  `site/companion_info.lean` (`lake env lean --run`): kind, statement,
  docstring and source lines; a module name lists its declarations, and has a
  page of its own that links to each of them; a name
  that is both a module and a declaration fails, like a name not found; a
  declaration of a pinned dependency on GitHub links to that repository at the
  commit `lake-manifest.json` pins;
- colours Lean code with Shiki at build time and moves its colours into a
  stylesheet, so the pages need no inline style or script under their
  Content-Security-Policy;
- builds `/visual/` (`site_visual.py`): it reads each numbered result and its
  proof from the filtered TeX and fails when they differ from
  `companion/visual/` (`visual_records`); it reads numbers, pages, sections and
  citation numbers only from LaTeX's `.aux` (and biblatex's `.bbl`) file
  (`visual_numbers`), and the page of the PDF each label is on from its
  hyperref anchor, with poppler's `pdfinfo -dests`: links into the PDF and the
  `/lean/` view use that page, the text shows the printed page number, and a
  result whose label has no anchor gets no page link; it converts each
  statement, proof and title with pandoc
  and the stored macro table, and each formula with KaTeX into MathML, writing
  styled letters as Unicode mathematical characters; a fragment that pandoc or
  KaTeX cannot convert is shown as its LaTeX source with a link to the printed
  page and is listed (`visual_conversion`). It draws the results with Graphviz,
  one box per result linking to its page and an arrow from A to B when the
  proof or statement of B refers to A with `\ref`; the drawing says that these
  arrows are not checked and lists them as text (`visual_graph`). It writes a
  map of the results (the drawing, then the results by section), one page per
  result (statement, its TeX source with file, lines and
  sha256, the Lean names marked in the statement with their checks, the proof,
  and the references taken from `\ref`, marked as not checked), and a page
  that says what was checked.
- reads every result page back and checks that it shows each converted
  statement and proof byte for byte, and each title as set inline
  (`visual_fragments`);
- reads the written pages back and compares them with the records on disk
  (`pages_match_records`): the badge of every result, on the map and on its
  page, with `verification.json` and `correspondence.json`; every quoted TeX
  passage with the filtered paper and the sha256 in `companion/visual/`; the
  check results and the statement of every Lean card with `verification.json`
  and the facts of the build. A passage shown as HTML is checked through its
  quoted source.
- compares `THIRD_PARTY_LICENSES.txt` with the published files
  (`third_party`): every third-party file under `assets/` must be listed and
  every listed file published, and the pdfjs-dist version it gives must be the
  installed one and the one the lock file pins;
- checks every link of the written pages (`links`): a relative link must reach
  a file of the site and its fragment an id of that page, no link may start at
  the root of the server (GitHub Pages serves the site under a subpath), and a
  link to the repository's source must name a full commit; other addresses on
  the web are not fetched.

Without `--verification`, the cards of the main theorems say that the checks
did not run, and the visual labels say `Lean, partial`.

The template's `site` workflow runs by hand on `main`: it finds the latest runs
of `verify-lean` and `comparator` whose saved fingerprint matches the commit,
runs `verification` and `preview --facts`, writes a summary with failures first,
and publishes to GitHub Pages only when started with "publish" ticked, in a job
that has no checkout and only the Pages permissions. Without JavaScript, the
`/lean/` page is a list of cards, each with its page and a link into the PDF,
and a list of the pages, where the links `#p<n>` of the visual view land;
the `/visual/` pages need no JavaScript.

The sha256 shown for a quoted passage is that of the filtered lines. The TeX
filter keeps line numbers, so the lines match the repository; the sha256
matches only when the repository holds the filtered text.

This version takes no screenshots, and the visual paper has no explanations
yet; `ready` runs no Lean step, and its other items are not implemented, so it
cannot report `ready`. The repository template, the three workflows and
the JSON schemas (`schemas/`) are in their first version.

## Credits

The template's README carries the credit block for the Lax archive (paper and
Lean view), math-paper-skills (visual paper method, CC BY 4.0),
HighContrastHomogenization (README and Challenge layout, Apache-2.0) and
LeanAutoformalizationSkills (freeing disk on GitHub runners). Keep it whole.
