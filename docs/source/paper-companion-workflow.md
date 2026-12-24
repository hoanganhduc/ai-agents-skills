# Paper companion workflow

Use this job to build the companion repository and website of one paper with
the `paper-companion` skill. The original paper and research repository are
read-only; the companion repository holds copies. This is an agent runbook,
not an automatic publisher: each step marked *approval* waits for the user.
Use the runtime `companion-template/`; do not keep a second copy of it here.

## Job brief

| Field | Decision |
|---|---|
| Paper | Title, arXiv identifier and version, and where the LaTeX source comes from |
| Lean project | Repository and commit; Lean release; Mathlib commit; other pinned dependencies |
| Companion repository | Local path; intended GitHub name; who owns it |
| Main theorems | Label in the paper, Lean name, file; which ones get a Challenge |
| Licences | Lean code Apache-2.0; paper text as the author chooses |
| Resources | Free disk and memory before each Lean build; limits of a comparator run, chosen by the user after a measured run |

## Steps

1. *Approval:* `init --repo R` with the template values; show the plan, then
   `init --apply`.
2. Copy the paper source into `paper/`; run `check`. List every edit the TeX
   filter needs. *Approval:* the list of TeX edits.
3. Prepare the Lean project: `allowNonModules = true` in `lakefile.toml`, which
   keeps to the grammar `lean-checks` reads (no `lakefile.lean`, `srcDir`,
   `globs` or executables), `lake-manifest.json` written before the first
   build, `lake build -q --iofail`.
4. For each main theorem: markers in `paper/`, a Challenge directory
   `audit/<Theorem>/` (`AASChallenge.lean` and the copied modules under their
   own names), an entry in `companion/correspondence.json`.
   *Approval:* each Challenge and its sha256. The user compares each Lean
   statement with the paper and sets its status.
5. Run `check --lean-bin BIN --out DIR`, with the trusted store and the
   comparator limits for `judge` and `--node-modules` for `preview`, so that it
   runs every step of the workflows on this machine; then `ready`. Record every
   `not_run` with its reason.
6. *Approval for each:* push the AAS commit the workflows use; the privacy
   list; the first commit; creating the GitHub repository and setting its
   variables; the push; Pages; each publication.

## Record

| Step | Result | Approved by and when |
|---|---|---|
| init | | |
| TeX edits | | |
| Challenges and sha256 | | |
| Comparisons with the paper | | |
| check / ready | | |
| Publication steps | | |
