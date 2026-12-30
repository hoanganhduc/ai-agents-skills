---
name: colab-research-compute
description: Run a portable job on personal Colab through the Linux broker. Use standing approval for eligible ARL CPU jobs and separate approval for manual or GPU jobs.
metadata:
  short-description: Run a portable research bundle on personal Google Colab
---

# Google Colab research compute

Use this skill for a prepackaged single CPU or GPU job on a personal Colab
account. The controller runs on Ubuntu. The user's laptop and the chat can
disconnect after submission. The controller must remain online. A Colab
runtime can disappear at any time.

## Controller setup

The shell examples use the shared Linux installation by default.
Set `AAS_RUNTIME_ROOT` if this agent uses a different managed runtime.

```bash
colab_compute() {
  "${AAS_RUNTIME_ROOT:-$HOME/.local/share/ai-agents-skills/runtime}/run_skill.sh" \
    skills/colab-research-compute/run_colab_research_compute.sh "$@"
}
colab_compute colab-doctor
```

On native Windows, use the managed runner for the offline check.

```powershell
& "$runtime\run_skill.ps1" "skills/colab-research-compute/run_colab_research_compute.ps1" colab-doctor
```

1. Keep Colab disabled until the account owner has selected a Google Cloud
   quota project without billing, enabled `colaboratory.googleapis.com` and
   created a desktop OAuth client. Follow Google's
   [Colab API setup](https://developers.google.com/colab/api) and
   [installed application OAuth flow](https://developers.google.com/identity/protocols/oauth2/native-app).
   Keep the downloaded JSON in `~/.config/ai-agents-skills/colab/client.json`.
   Use mode `0700` on its directory and `0600` on both JSON files. Keep
   credentials out of the bundle, chat, shared workspaces and repository.
2. Run `colab_compute colab-login` on the controller. Open the printed
   Google URL in the account owner's browser. For a remote controller,
   forward local loopback port 8765 to the same loopback port on the
   controller for this login. The callback validates state and uses PKCE.
   `oauth.json` holds the refresh token. Reauthorize if it is revoked.
3. Run `colab_compute colab-doctor --probe` to check the account, tier and
   eligible runtime specs. This contacts Google without allocating a VM.
   Check the project and account fingerprint. A free subscription does
   not establish the balance or cost of a new runtime.
4. For an explicitly authorized smoke, set `enabled = true` in the
   `[colab]` section of the controller's existing `research-compute.toml`.
   Keep the previous routing order until the smoke passes. Inspect
   `colab_compute colab-service`, then use `colab_compute colab-service --install`
   only with permission to enable and start the systemd user unit. Check
   that the host keeps user services running after logout. No service is
   installed by the skill installer. The supervisor uses the same workspace
   and state root as the launcher. Inspect `colab_compute colab-doctor`
   again. An offline check alone cannot establish Google readiness.
5. First submit a small reviewed CPU bundle pinned to Colab, verify its
   artifacts and release, then separately qualify GPU if eligible. Only then
   opt into automatic selection by adding `"colab"` after `"kaggle"` in the
   top-level `routing_order`. Existing explicit orders are preserved.
   Job selection never grants permission to spend or upload.

## Account balance and sizing

Use `colab-login --usage` to additionally request the Google email scope
required for the Colab CLI's authenticated usage read. This stores a refresh
token privately and does not store the email. Then run the following
read-only checks on the controller, even before enabling automatic routing.

```bash
colab_compute colab-usage
colab_compute colab-doctor --probe
colab_compute colab-estimate --bundle /path/to/job.zip
```

The REST API lists eligible runtime specs. It does not report available
instances or fixed maximum memory. The separate [Google Colab CLI usage
endpoint](https://github.com/googlecolab/google-colab-cli/blob/main/docs/04_automation_and_utility.md)
reports the account balance, total CU/hour and active assignment count.
It may be unavailable even when the REST API works. A missing reading is
unknown. Zero idle CU/hour says nothing about a new machine's rate.

For sizing, supply `cores`, `memory_mb`, `ephemeral_disk_mb`, `gpu` and
`timeout_sec`. Use `estimated_runtime_sec` from a timed sample when available.
The estimate otherwise prefers a measured duration of the identical bundle,
then declared `core_hours` divided by parallelism (optimistic), then the
wall limit. Include dependency downloads and setup time. Compare the
request with the last observed hardware. The runtime checks again before
upload. Only a previous single-assignment observation for the same account,
project, tier and runtime shape supplies a rate. View its timestamp.
The forecast also allows for the current aggregate rate of other sessions.
No estimate authorizes dispatch.

The job status includes CPU seconds, the largest child process RSS in KiB
and the change in free disk space. These measurements do not measure total
concurrent peak RAM or peak disk use. The hardware probe also reports
total and free VRAM per GPU when nvidia-smi provides both values.

The job status records usage before, during and after the assignment when
available. Account balance changes can be delayed or reflect concurrent
usage, new credits, or expirations. Report them separately from the estimate
based on elapsed time. The broker stores private measurements beside the
controller's OAuth configuration. Read them only for the authenticated
account. On completion the broker releases the session and runtime.
A ZIP left on the controller does not retain a Colab assignment.

## Portable job

Use the same flat manifest as the Kaggle CPU skill. Supply a directory or a
ZIP whose root has exactly the declared files. Inspect the complete input
and code before approving any upload. Credential screening is heuristic.
The broker rejects links, traversal and oversized archives. The
`colab-estimate` command accepts up to 2,048 input files, including
`manifest.json` and `run.sh`. The same limit applies to `plan` and `submit`
with `--backend colab`. Automatic routing and Kaggle keep the 256-file
limit. A manifest cannot raise it. All portable bundles are limited to
16 MiB uncompressed. For example, a small CPU test can use this
`manifest.json`.

```json
{
  "job_id": "colab-smoke-01",
  "upload_files": ["manifest.json", "run.sh"],
  "output_files": ["out/sample.bin"],
  "cores": 1,
  "memory_mb": 256,
  "ephemeral_disk_mb": 32,
  "timeout_sec": 900,
  "gpu": false,
  "total_units": 1,
  "enable_internet": false
}
```

A matching `run.sh` writes the mandatory checkpoint and result, plus
the declared binary artifact.

```bash
set -eu
python3 - <<'PYTHON'
import hashlib, json, os
from pathlib import Path
out = Path(os.environ["OUT"])
digest = hashlib.sha256(Path("manifest.json").read_bytes()).hexdigest()
row = {"status": "PASS", "manifest_sha256": digest}
(out / "unit-0000.json").write_text(json.dumps(dict(row, unit=0)), encoding="utf-8")
(out / "result.json").write_text(json.dumps(dict(row, units=1, verified=True)), encoding="utf-8")
(out / "sample.bin").write_bytes(bytes(range(256)))
PYTHON
```

The controller runs `bash run.sh` with `CHUNK_IDX=0`, `NUM_CHUNKS=1`,
`CORES` and an absolute `OUT`. Declare exact extra paths directly under
`out/`. There is no wildcard fetch, SSH into Colab, Drive mount, fan-out
or keepalive. Treat code and data as accessible to a network-capable VM.
Never route secrets, `allow_remote=false` or `require_network_isolation=true`
to Colab. A missing or false `enable_internet` requires an explicit network
exception for Colab. A hard isolation requirement cannot be waived here.

## Standing approval for ARL

For each approved loop, record the user's compute choices in the operator
pin (`compute_policy.json` or structured standing orders) and current plan.
When both allow `colab`, use the owner's standing approval for eligible CPU
work **without asking for each job**. A candidate's proposed list alone
grants nothing. Respect narrower limits and denials. Keep the existing
approval of the initial loop plan.

On hosts with this opt-in, ARL init and force-loop bootstrap include Colab alongside
local and Kaggle for a new general or formal loop with no existing policy.
It preserves existing loop restrictions. On other hosts the original
default applies. The broker still checks the active driver and the
selected plan at submission and before provisioning.

On Ubuntu, `colab-doctor` reports `arl_default` and the configured limits.
The operator can enable standing consent by placing a private file at
`~/.config/ai-agents-skills/colab/arl-default.json`, mode `0600`. Bind it
to the account fingerprint, project, subscription tier and absolute state
root from the approved controller. The configuration has this shape.

```json
{
  "schema": "colab-arl.v1",
  "enabled": true,
  "owner": "<account fingerprint>",
  "project": "<quota project>",
  "tier": "SUBSCRIPTION_TIER_PRO_PLUS",
  "state_root": "<absolute broker state directory>",
  "network": true,
  "compute_units": true,
  "max_job_seconds": 3600,
  "max_seconds_24h": 21600
}
```

The controller admits one Standard CPU job at a time for an active ARL
driver registered in the default host registry. Set `allow_remote` to
true, `data_locality` to `public` and `timeout_sec` to at most 3600 in
the flat bundle manifest. Inspect every input before submission. Never
change a data classification or a network restriction to make a job fit.
The owner's policy accepts a network-capable VM and possible CU usage.
Hard network isolation is incompatible. The broker checks account usage,
the observed rate for the exact shape and the projected balance at the
full timeout. Missing measurements block automatic execution. The rolling
time budget includes failed attempts and teardown. CU usage is an estimate.

On the controller host, run the plan, inspect the inventory and use
both returned hashes. Use absolute paths and a ZIP inside the project.

```bash
colab_compute plan --backend colab --bundle "$ZIP" --arl-run "$LOOP_DIR"
colab_compute submit --backend colab --bundle "$ZIP" --arl-run "$LOOP_DIR" \
  --bundle-sha256 "$BUNDLE_SHA256" --plan-sha256 "$PLAN_SHA256"
```

A brokered primary uses the host proxy. The proxy supplies the authorized
loop identity and backend.

```bash
python3 "$AAS_ARL_COMPUTE_PROXY" colab plan --bundle "$ZIP"
python3 "$AAS_ARL_COMPUTE_PROXY" colab submit --bundle "$ZIP" \
  --bundle-sha256 "$BUNDLE_SHA256" --plan-sha256 "$PLAN_SHA256"
python3 "$AAS_ARL_COMPUTE_PROXY" colab wait "$JOB_ID"
python3 "$AAS_ARL_COMPUTE_PROXY" colab fetch "$JOB_ID"
```

Use `status` or `cancel` with the job ID as needed. A proxy wait returns
after 60 seconds. Continue waiting on the same ID. The proxy fetches into
`results/JOB_ID` in the project working directory. Check results before
recording them as `colab`. Standing approval sends no separate Zulip
notification. Missing permission, a paused loop or an exhausted budget
stops automatic dispatch. Never turn a refusal into a manual confirmation.
The operator can revoke the default by setting `enabled` to false in the
private policy. Leave the controller running for outstanding cleanup.

## Manual review and submission

Use absolute paths with the installed launcher. Omit `--backend colab` for
automatic planning. The default order is local, Kaggle, Colab, Modal,
Hetzner and GitHub Actions. A custom order or an explicit job allowlist
still applies. A bundle selecting another backend needs that backend's own
execution workflow. No automatic transfer or paid fallback occurs.

```bash
colab_compute plan --bundle /path/to/job.zip --backend colab
```

Show the user the job ID, included files, output names, digest, account
fingerprint, project, tier, CPU or GPU specification, wall limit, network
exception, **unknown compute-unit usage**, and Zulip setting. For a manual submission obtain
explicit per-job consent for upload, execution, possible consumption of
compute units, dedicated runtime release and configured notification.
Use both hashes from this exact plan. Never automatically grant the flags.

```bash
colab_compute submit --bundle /path/to/job.zip --backend colab \
  --bundle-sha256 "$BUNDLE_SHA256" --plan-sha256 "$PLAN_SHA256" \
  --confirm --allow-network --allow-compute-units
colab_compute status colab-smoke-01
colab_compute wait colab-smoke-01 --timeout 120
colab_compute fetch colab-smoke-01 --dest /path/to/downloads
```

A wait timeout leaves the job running. `cancel JOB_ID` requests cancellation
and release. `resume JOB_ID` retries reconciliation of the same attempt.
Never use a fresh submission to retry an ambiguous create or execution.
Check `reconciliation_required` and `cleanup_pending` on the controller.
On a resource identity conflict, check the Google account manually before
further action. The service will not delete a conflicting runtime.
Once the disputed runtime is gone, use `resume JOB_ID` with the original
account to verify its absence and unblock the queue. A new attempt after
terminal failure requires a new job ID and new review.

### Diagnosing a setup failure

The `uploading` phase starts as soon as the controller owns the runtime.
Check `status JOB_ID` for `reason` and, when available, `failed_operation`.

| Failed operation | What the controller was doing |
|---|---|
| `create_session` | Opening the session. The hardware probe and bundle transfer had not started. |
| `hardware_probe` | Checking the VM before sending the bundle. This probe uses `execute_code`. |
| `upload_bundle` | Transferring the ZIP. Some bytes may have arrived. |

`PROVIDER_ERROR` alone does not identify a cause or establish that a retry
is safe. Older controllers may omit the operation. Do not infer a transfer
or a solver result from the phase name. Check the original attempt for
pending reconciliation or cleanup. For a terminal session-creation failure,
confirm release of the dedicated VM before planning a replacement. Review
its new digest, remaining time and possible CU usage. Obtain fresh per-job
consent for a manual replacement. A zero balance change may reflect delayed
accounting.

The broker stores the approved ZIP, plan, events and any checkpoint under
`jobs/JOB_ID` in the private broker state root. `fetch` materializes
`results/JOB_ID` under the destination after verification and release.
The evidence includes `manifest.json`, `status.json`, `execution.json`,
`verification.json`, stdout and stderr, the checkpoint, the result and
declared outputs. Verification checks identity, byte counts, SHA-256,
structure and any supported expected values. Check scientific correctness
independently. Notifications use only the managed Zulip channel. They carry
status and a local result location, never output content or credentials.
A delivery failure is recorded separately from execution.

The integration uses Google's [Colab MCP tools](https://developers.google.com/colab/api/reference/mcp)
and [execution retry contract](https://developers.google.com/colab/api/reference/mcp/tools_list/execute_code).
Follow the [Colab usage rules and runtime limits](https://research.google.com/colaboratory/faq.html).
