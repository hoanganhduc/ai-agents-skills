---
name: hexagon-submit
description: Prepare, validate and submit mathematical works to Hexagon Math through its official API, with resumable TeX or ZIP uploads, preview and explicit approval before submission.
---

# Submit a work to Hexagon Math

Use the managed `hexagon-submit` client for a **new** Hexagon deposit. It
can stage a private draft, request a private preview, submit it for
screening, and check its status. The account owner must make all authorship,
license, rights, correctness and citation declarations. Never treat a paper,
a ZIP, a draft ID, or approval of a preview as permission to submit.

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
  without claiming publication. Revisions, withdrawal, cancellation, draft
  deletion and credential management are outside this client.
