---
name: zenodo-submit
description: Prepare and deposit public software, datasets or papers on Zenodo from explicit files, paper-companion or zenodo-artifact. Separate approval of draft uploads and publication, DOI reservation, versioning and metadata edits.
---

# Zenodo submissions

Prepare local packages, stage private drafts and publish open Zenodo
records. Support both new versions and metadata corrections. Keep the two
authorizations separate even on Sandbox. A request to prepare a package
grants neither authorization.

## Show these decisions for every submission and version

Use the user's language. Present the proposed values, alternatives and
unanswered items together. Keep the order of authors and distinguish
software creators from article authors. Never grant rights for the user.

| Decision | Options and checks |
|---|---|
| Destination | Sandbox by default, production only on explicit request |
| Operation | New record, new version of the latest published record, or metadata correction |
| Type | `software`, `dataset`, `publication-preprint`, `publication-article` |
| DOI | `auto` on publication, `reserve` before preparing final files, or `existing` for a DOI already identifying this exact object |
| Credit | Personal or organizational creators, ORCIDs, affiliations, contributors and roles |
| Description | Title, description, publication date, version, subjects and related identifiers |
| Access and license | Public metadata and public files only. Show relevant license matches and offer another search in the Zenodo catalogue. |
| Authority | Yes or no for permission to distribute all files under the selected license |
| Contents | Review files and ZIP members, checksums, evidence status and any pending semantic review |

A paper DOI normally belongs in a software record's related identifiers.
Keep version and concept DOIs separate. Check for an existing deposit or
automatic GitHub release integration to avoid duplicating a record.

## Launch and authentication

Use the managed launcher with absolute paths. `doctor` and `choices` are
offline. `doctor --probe` checks authenticated read access only.
`licenses` searches the public catalogue without a token.

```bash
zenodo_deposit() {
  "${AAS_RUNTIME_ROOT:-$HOME/.local/share/ai-agents-skills/runtime}/run_skill.sh" \
    skills/zenodo-submit/run_zenodo_submit.sh "$@"
}
zenodo_deposit doctor
zenodo_deposit choices
zenodo_deposit licenses --query cc-by-4.0
```

```powershell
$runtime = if ($env:AAS_RUNTIME_ROOT) { $env:AAS_RUNTIME_ROOT } else { "$env:LOCALAPPDATA\ai-agents-skills\runtime" }
& "$runtime\run_skill.ps1" "skills/zenodo-submit/run_zenodo_submit.ps1" doctor
```

Use separate personal access tokens on
[Sandbox](https://sandbox.zenodo.org/account/settings/applications/)
and [production](https://zenodo.org/account/settings/applications/).
Draft writes need `deposit:write` and publication needs `deposit:actions`.
The owner creates private, single-key files outside all projects. On
POSIX use mode `0600` and these defaults under `~/.config/ai-agents-skills/`.
Alternative pointers must be absolute. Use explicit pointers with protected
ACLs on Windows.

| Selection | File | Key | Pointer |
|---|---|---|---|
| Default | `zenodo-sandbox.env` | `ZENODO_SANDBOX_TOKEN` | `AAS_ZENODO_SANDBOX_SECRETS_FILE` |
| Leading `--production` | `zenodo.env` | `ZENODO_TOKEN` | `AAS_ZENODO_SECRETS_FILE` |

Put `--production` before the verb for **every** production command.
Never put tokens in chat, arguments, URLs, source files, packages or
receipts. Use only synthetic material for Sandbox tests.

## Prepare locally

Choose one source and a new directory outside the source. These commands
work offline. The package contains `zenodo-submit.json`, `metadata.json`,
`SHA256SUMS` and `files/`. Zenodo receives metadata and only the contents
of `files/`. The client limits a deposit to 100 files and 50 GB total.
Allow space for the prepared copy and another private snapshot during upload.
Review source comments, private data and license coverage manually. File
and credential checks cannot prove that all material is safe to disclose.

```bash
zenodo_deposit prepare --manifest "$MANIFEST" --out "$PACKAGE"
zenodo_deposit from-companion --repo "$REPO" --out "$PACKAGE"
zenodo_deposit from-artifact --bundle "$BUNDLE" --out "$PACKAGE"
```

A standalone JSON manifest can describe a PDF, source archive, dataset
or research outputs. Each listed file is relative to the manifest. Use
unique base names. This example leaves distribution rights unconfirmed.

```json
{
  "files": ["results.csv"],
  "metadata": {
    "upload_type": "dataset",
    "title": "Synthetic example",
    "description": "Small reproducibility example",
    "publication_date": "2026-01-01",
    "version": "1.0",
    "creators": [{"name": "Example, Researcher"}],
    "license": "cc-by-4.0"
  },
  "doi": {"mode": "auto"},
  "rights_confirmed": false
}
```

Use `upload_type` of `publication` with `publication_type` of `preprint`
or `article`, or supply InvenioRDM `resource_type` with an `id`. For a
person use family and given names, or `Family, Given`. For a group use
`{"type":"organizational","name":"Example Group"}`. Software needs a
version. `--ask` displays proposals and collects changes interactively.
Alternatively pass `--answers FILE` or `--answers -` for a JSON object with
the selected `metadata` fields, `doi` and `rights_confirmed`. For `existing`
include the bare DOI in `doi.identifier`. Prepare again in a new directory
to resolve `needs_answers`. Do not retain consent from a different package.

- `from-companion` reads `CITATION.cff` and `formalization.yaml`. The
  default software package includes Lean libraries, Lake inputs,
  license files and reproduction notes. It excludes the manuscript.
  Use `--type publication-preprint` or `--type publication-article` for
  the PDF and confirm its own license. Use `--type dataset` and repeat
  `--file RELATIVE_PATH` for data. Explicit additional files are public.
  YAML needs PyYAML. Software export needs Python 3.11+ and a clean Git
  revision when a repository is present. For a standalone snapshot,
  supply the version and expect unverified status.
- Optional `--evidence FILE` accepts the matching companion Verify workflow's
  `verification.json`. Inspect the trusted workflow run and commit. The
  result describes the supplied evidence for the original tree. This
  exporter neither runs Lean nor proves correspondence. Report missing,
  failed and unverified evidence accurately.
- `from-artifact` reuses the strict offline `zenodo-artifact` validator
  before and after copying. It preserves all files in that bundle,
  including its own metadata and checksum list. Review every member of
  the complete exported source tree.

## Obtain upload approval

```bash
zenodo_deposit choices "$PACKAGE"
zenodo_deposit plan "$PACKAGE"
```

Present the destination, action, DOI choice, metadata, evidence, file
inventory, total bytes and `plan_sha256`. Use the intended credential
before planning the real action. The credential identity is bound to the
hash. Only after explicit approval of that exact draft operation run

```bash
zenodo_deposit stage "$PACKAGE" --plan-sha256 "$PLAN" --confirm-upload
```

`reserve` stops at `doi_reserved` before file uploads. Use the returned
DOI in the final material, prepare a new package still in `reserve` mode,
and add `--draft-id "$DRAFT"` to both `plan` and `stage`. Review the new
hash and obtain fresh upload approval. Publication registers the DOI.

### Versions and metadata corrections

Read the intended published record by ID. The following commands plan
only. A file change needs a full new package for the latest record and
a new Zenodo DOI. Zenodo [does not version externally issued DOIs](https://support.zenodo.org/help/en-gb/1-upload-deposit/251-why-can-t-i-create-a-new-version-of-my-record).

```bash
zenodo_deposit new-version "$RECORD" --package "$PACKAGE"
zenodo_deposit edit-metadata "$RECORD" --metadata "$CHANGES"
```

Use an object such as `{"title":"Corrected title"}` for a correction.
Check the old and new values. The client preserves files, DOI, version,
visibility and licenses. Add `--plan-sha256 "$PLAN" --confirm-upload`
to the chosen command only after approval. Continue any reservation with
the same `new-version` command and `--draft-id`. Never replace an unrelated
draft or open a separate new record as a fallback.

## Obtain independent publication approval

```bash
zenodo_deposit status "$DRAFT"
zenodo_deposit verify "$DRAFT"
```

Show the actual remote metadata, DOI, access, files, sizes, checksums,
revision, draft URL and `review_sha256`. Explain that publication is
public and cannot safely be assumed reversible. Wait for a separate
explicit decision covering this snapshot. Only then run

```bash
zenodo_deposit publish "$DRAFT" --review-sha256 "$REVIEW" --confirm-publish
zenodo_deposit status "$DRAFT"
zenodo_deposit receipt "$DRAFT"
```

The client compares the remote draft again and passes a strong ETag
where available. Avoid concurrent edits. HTTP 202 can leave a
`publish_pending` receipt. Use `status` to reconcile. Report publication
only when the public record, DOI and files match. Return the URL,
version DOI, concept DOI when available and local receipt identifier.

Private receipts are kept under `~/.local/share/ai-agents-skills/zenodo-submit/`
by environment and credential. `receipt` also accepts the plan hash.
After an interruption inspect the receipt and account before a new
authorized attempt. Resume with the identical package and hash. An
ambiguous creation or transfer can require manual inspection. Never
blindly repeat a write, delete a draft or assume a timeout means failure.

See the [Zenodo API distinction](https://support.zenodo.org/help/en-gb/31-api/209-what-is-the-difference-between-the-legacy-api-and-the-rest-api),
[InvenioRDM REST API](https://inveniordm.docs.cern.ch/reference/rest_api_drafts_records/),
[upload guide](https://help.zenodo.org/docs/deposit/create-new-upload/),
[file limits](https://help.zenodo.org/docs/deposit/manage-files/) and
[versions](https://help.zenodo.org/docs/deposit/manage-versions/).
