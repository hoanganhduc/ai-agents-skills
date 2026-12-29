# Metadata and later delivery

Use `upload_type: software`, a nonempty title/description/version/license and a
nonempty `creators` list with names. Resolve all template placeholders before
packaging. A `CITATION.cff` file is useful for GitHub citation display. Zenodo
uses `.zenodo.json` in preference to CFF when both exist, so compare their title,
version, license and credit. Use a full CFF validator for schema-level checks;
the stdlib helper's scalar/creator consistency checks do not replace that.
The helper accepts the template's JSON-compatible YAML CFF form and refuses
other YAML encodings whose author structure it cannot validate.

Do not assume GitHub release attachments or CI artifacts are automatically
archived. Prefer an explicit reviewed bundle when preserving verification
reports. CI artifacts have retention limits. The default bundle does not contain
`.git`, personal logs, credentials or large machine caches.

Publication is outside this runtime. After local validation, the separate
`zenodo-submit from-artifact --bundle B --out NEW` command can prepare a
deposit package. Review it before any external operation. Authorize the
private draft and upload first, inspect the remote inventory and metadata,
then request separate authorization to publish. These rules also apply to
Sandbox. Keep credentials outside projects and URLs.

For `lax-paper-workflow`, Zenodo remains optional: valid software metadata can be
prepared on day one without a DOI, login or remote draft. Later prepare the exact
public commit recorded for the intended artifact; metadata-only README updates
on main do not move that artifact. The packager exports the complete tracked
tree, so selection and sanitation must precede final verification, not happen by
filtering the resulting ZIP. Review source, receipt, metadata and file inventory
for disclosure before any upload; checksum consistency is not privacy clearance.

File changes normally use a new linked Zenodo version with its own DOI. Editing
title/creator metadata is a different operation and does not create a new version
merely by changing a version string. Record both version DOI (exact artifact) and
concept DOI (series), separately from paper DOI and Lax ID. Do not silently bind
a newly listed journal paper to evidence reviewing only an earlier preprint.

Once GitHub integration is enabled, a new Release can trigger publication.
Checks on a release event are therefore not a pre-publication gate. Verify the
exact tag's commit and obtain the permitted publication scope before creating it.

Current management guides describe limited post-publication correction/deletion
windows while some older API text states stronger immutability. Do not design
rollback around deleting a publication. Recheck the service policy at the time.

Sources: [Zenodo metadata](https://help.zenodo.org/docs/github/describe-software/zenodo-json/),
[GitHub integration](https://help.zenodo.org/docs/github/enable-repository/),
[API](https://inveniordm.docs.cern.ch/reference/rest_api_drafts_records/),
[file management](https://help.zenodo.org/docs/deposit/manage-files/).
