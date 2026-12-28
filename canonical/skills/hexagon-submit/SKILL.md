---
name: hexagon-submit
description: Prepare new submissions, revisions and corrections on Hexagon Math from paper-companion, TeX or ZIP sources. Show all declaration choices and obtain explicit approval before upload and final submission.
---

# Submit a work to Hexagon Math

Use the managed `hexagon-submit` client to prepare a new deposit, a revision
of a published work or a correction requested by Hexagon. It can read a
paper-companion folder, stage a private draft, request a preview, submit it
for screening and check status. The account owner must make all authorship,
license, rights, correctness and citation declarations. Never treat a paper,
a ZIP, a draft ID, or approval of a preview as permission to submit.

## Show the choices every time

For **each** submission and revision, show all alternatives in the user's
language before asking for approval. Use the host's choice controls where
available. Present each confirmation as a separate yes/no decision. Show
current selections and suggestions, including the paper's stated license,
without carrying consent forward from another version. Do not equate the
automation used for Lean with how the manuscript was written.

| Decision | Options to show |
|---|---|
| Text origin, `authorshipMode` | `human` primarily human-written, `mixed` human and AI, `no-human-author-claimed` primarily AI-generated. All contributors are people. |
| Human checking and understanding, `humanUnderstanding` | `all`, `some` (describe the checked parts and gaps in `provenance`), `none` |
| Distribution license | `HEX 1.0`, `HEX NOAI 1.0`, `CC BY 4.0`, `CC BY-SA 4.0`, `CC BY-NC-ND 4.0`, `CC0 1.0` |
| Submitter | All paper contributors in order, including available ORCIDs. The index starts at zero. |
| Reasonable belief in correctness | Yes / No |
| Reasonable belief in community interest | Yes / No |
| Good-faith citation check | Yes / No |
| Distribution rights and authority for all contributors | Yes / No |

`choices` shows all options offline. `choices PACKAGE` also reads the
current answers, including incomplete ones. `--ask` offers a numbered
terminal menu. It never writes the answers back to an existing package.
`plan` also returns the choices. Every enabled write still needs its own
explicit authorization for the exact operation, package and version.

## What to collect

Ask for the submission directory, main TeX file, any supporting files,
metadata and the intended action. Preserve the contributor order, ORCID
identity, text origin, human understanding, provenance and AI/tool disclosure
as supplied by the contributor. Draft a candidate locally if requested.
Do not infer confirmations from a manuscript or set them on the user's behalf.

Place `hexagon.json` in the package directory. The following example is a
**template**. False confirmations intentionally prevent upload until the
contributor provides answers. The server validates contributor objects and
binds the selected contributor to the authenticated identity.

```json
{
  "source": "paper.tex",
  "assets": ["refs.bib", "figures/example.pdf"],
  "metadata": {
    "title": "Title supplied by the contributor",
    "abstract": "Abstract supplied by the contributor",
    "subject": "math.CO",
    "mscCodes": ["05C15"],
    "authorshipMode": "mixed",
    "authors": [{"name": "Contributor name", "orcid": "Contributor ORCID"}],
    "submittingContributorIndex": 0,
    "sponsorName": "Submitting contributor",
    "humanUnderstanding": "some",
    "provenance": "Identify what was checked, by whom, and the remaining gaps.",
    "correctnessConfirmed": false,
    "communityInterestConfirmed": false,
    "citationsConfirmed": false,
    "rightsConfirmed": false,
    "license": "CC BY 4.0"
  }
}
```

- A TeX package lists each supporting path explicitly. For a ZIP set
  `"source": "paper.zip"` and `"main": "paper/main.tex"`, using the exact
  member path. Omit `assets`. Every ZIP member will be sent. Review them all.
  Keep credentials, private notes and unrelated files outside the package.
- `authorshipMode` describes text origin (`human`, `mixed` or
  `no-human-author-claimed`). `humanUnderstanding` is `all`, `some` or
  `none`. The value `some` requires `provenance`. Use `aiSystems` for
  computational tools. Optional fields include `arxivId`, `comments`,
  `formalizations`, `crossListSubjects` and `tags`. Check the current
  [OpenAPI contract](https://hexagonmath.org/api/v1/openapi.json),
  [subjects](https://hexagonmath.org/api/v1/subjects) and
  [MSC catalogue](https://hexagonmath.org/api/v1/msc) when preparing metadata.
- Local checks cover required fields, explicit confirmations, paths, input
  sizes, and common credential patterns. They cannot validate rights,
  authorship, mathematical claims, exact server normalization or every secret.
  Files under `anc/` are supplements. Hexagon does not verify Lean proofs.

## Authentication and launch

Use the account's `submissions:write` credential issued by Hexagon after
ORCID sign-in. Use a dedicated credential for the intended identity. Never
use a browser cookie, ORCID password, generic API key or token on argv.
The owner places `HEXAGON_SUBMISSION_TOKEN=…` in a private file outside any
project, `~/.config/ai-agents-skills/hexagon.env` on Linux (mode `0600`).
The optional `AAS_HEXAGON_SECRETS_FILE` points to another private file.
Use this pointer on Windows. The installer does not create credentials.

Set `AAS_RUNTIME_ROOT` to the installed runtime for the current agent.
For example, the shared Linux installation normally uses
`$HOME/.local/share/ai-agents-skills/runtime`. Use the guarded launcher.

```bash
hexagon_deposit() {
  "$AAS_RUNTIME_ROOT/run_skill.sh" \
    skills/hexagon-submit/run_hexagon_submit.sh "$@"
}
hexagon_deposit doctor
hexagon_deposit plan /path/to/package
```

For native Windows, use the same arguments with the PowerShell launcher.

```powershell
& "$runtime\run_skill.ps1" "skills/hexagon-submit/run_hexagon_submit.ps1" doctor
```

`doctor` and `plan` work offline. The plan includes the full metadata,
each transmitted path, hashes, entry point and a credential fingerprint.
Keep this output private. If the credential or input changes, plan again.
Compare the author declarations against the human's answers and present the
file list and plan SHA-256 for approval. Explain that final submission
reserves a permanent identifier, uses the account's allowance and can
lead to public distribution under the chosen license. Review the
[deposit terms](https://hexagonmath.org/about).

## Prepare directly from paper-companion

Use `from-companion` or the equivalent `paper-companion hexagon` command
on a local checkout. Reading YAML and CFF requires PyYAML in the runtime's
Python. The first call previews the package in memory. `--out` creates
`hexagon.json` and `paper.zip` in a new directory outside the checkout.
The parent directory must already exist. These commands do not call the
Hexagon API, run repository scripts, compile TeX or change the source tree.

```bash
hexagon_deposit from-companion --repo "$REPO"
hexagon_deposit from-companion --repo "$REPO" --ask --out "$PACKAGE"
hexagon_deposit choices "$PACKAGE"
hexagon_deposit plan "$PACKAGE"
```

For an agent-assisted run, use `--answers FILE` or `--answers -` instead
of `--ask`. Supply a JSON object of the human's chosen metadata fields and
any corrections, without an outer `metadata` key. Keep it outside the
repository. An empty answer leaves the question open. A private package
with unset declarations cannot be uploaded. After filling in missing
fields, run `plan` again. Changing an input invalidates the previous hash.

The reader prefers `preferred-citation` in `CITATION.cff`, uses the
formalized paper and `classification` in `formalization.yaml`, and extracts
the abstract and keywords from TeX. It treats the software authors, license
and automation separately. It omits placeholder arXiv IDs. Review the
abstract for TeX macros. Page and figure counts, license and automation
notes are local suggestions only. Review the exact ZIP member list and all
source comments. The reader follows ordinary literal TeX dependencies.
Prepare an explicit package for nonstandard macros or a different layout.
It excludes the compiled paper PDF, site and repository history.

Only on request, add `--include-lean` for the project libraries, toolchain,
Lake files and code license in `anc/lean/` (Python 3.11+). The Challenge
and Meta libraries are omitted. `--evidence FILE` adds selected fields from
a companion verification report as `anc/verification.json`. Inspect the
source hash, commit and results separately. These files are made public
with the work and the export does not authenticate a proof.

## Choose the authorized action

For a private upload only, use `stage`. The returned `draftId` identifies
the private draft. Use `check` to request the advisory static precheck.
Request `preview` only with authorization to use one of the daily previews.

```bash
hexagon_deposit stage "$PACKAGE" --plan-sha256 "$HASH" --confirm-upload
hexagon_deposit check "$DRAFT"
hexagon_deposit preview "$DRAFT" --confirm-preview
hexagon_deposit preview-status "$DRAFT"
hexagon_deposit status "$DRAFT"
```

When the user separately confirms final submission of that exact staged
plan, including `rightsConfirmed=true`, use the matching plan and draft.

```bash
hexagon_deposit commit "$PACKAGE" --plan-sha256 "$HASH" \
  --draft-id "$DRAFT" --confirm-submit
```

For one explicit instruction authorizing **both** upload and final
submission of the reviewed package, `submit` runs those steps together.
It does not request a preview. Do not run both flows for the same work.

```bash
hexagon_deposit submit "$PACKAGE" --plan-sha256 "$HASH" \
  --confirm-upload --confirm-submit
```

## Revise an existing work

Obtain the private **source draft ID** from the original receipt. Use the
same Hexagon credential that owns that draft. A public Hexagon identifier,
DOI or arXiv ID cannot substitute for it. Inspect `status` first. The API
allows the latest published version and eligible `changes_requested` or
`compilation_hold` submissions. Do not pause a submission or remove files
automatically. Keep the existing public version available throughout.

```bash
hexagon_deposit status "$PARENT"
hexagon_deposit from-companion --repo "$REPO" --revise-of "$PARENT" \
  --answers "$ANSWERS" --out "$PACKAGE"
hexagon_deposit plan "$PACKAGE"
hexagon_deposit revise "$PACKAGE" --plan-sha256 "$HASH" \
  --confirm-revise --confirm-upload
```

The export stores `reviseOf` and, if known, `expectedArxivId` locally.
For an existing package without `reviseOf`, pass `--revise-of "$PARENT"`
consistently to `plan`, `revise`, `receipt` and `commit`. The parent is
part of the approved hash. A revision cannot change the work's arXiv ID.
Supply new public `comments` for this version if appropriate.

After approval, `revise` opens or resumes the private revision, checks for
conflicting edits, applies approved metadata and stages the sources. It
does not commit or fall back to a new deposit. Verify the returned child
`draftId` with `check` and `status`. Preview only with permission. For a
separately approved final submission use `commit` with the **child** ID and
the reviewed hash. A new public version number is assigned upon publication.

If the owner needs to remove a conflicting upload, only their browser
session can remove it from an editable private draft. Inspect the draft
before resuming. For an ambiguous response while opening a revision, check
the Hexagon account before any further action. Never open another work as
a workaround.

## Reconciliation

- The private local receipt is under
  `~/.local/share/ai-agents-skills/hexagon-submit/`. Read it with
  `hexagon_deposit receipt "$PACKAGE"`. Preserve it across restarts.
  Use the same credential, files and hash to resume an interrupted stage.
  Hexagon documents a 24-hour draft window and idempotent numbered parts.
- A `commit_pending` receipt means acceptance may already have occurred.
  Query `status` and check the account. Never automatically repeat a final
  request after an ambiguous response. For HTTP 429 keep the same draft,
  report the wait and check its status before a later authorized retry.
  If a draft has conclusively expired without a submission, a new attempt
  label (`"attempt": "second"` at package level) creates a new plan for review.
- The beta API does not specify every private response field. An unidentified
  upload, missing digest, changed metadata or uncertain entry point stops
  the automatic commit. Inspect the account before taking further action.
  Keep the draft unchanged between approval and commit. The client supplies
  a strong ETag when returned, but the API does not guarantee atomic checks.
- HTTP 202 acknowledges the queue. Report the identifier and current status
  without claiming publication. Withdrawal, cancellation, pausing a submission,
  file deletion and credential management are outside this client.
