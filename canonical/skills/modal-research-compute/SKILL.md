---
name: modal-research-compute
description: Use when a research or engineering task needs automatic heavy-compute routing through the unified local broker, including Modal-backed remote CPU, high-memory CPU, or GPU execution.
metadata:
  short-description: Route heavy compute through the unified local broker
---

# Modal Research Compute


## Python packages

On Linux, the managed launcher uses `~/.agents_skills_venv` (override with
`AAS_SKILL_VENV`). From the repository, run
`make provision-skill-python ARGS="--apply --real-system"`
and check it with `make verify-skill-python`.
If no venv is configured, the launcher uses system Python; any unavailable
third-party imports fail at startup. A venv that is configured but missing,
or present but refused, stops the launch with exit `127` and a reason.

## Windows Runtime Commands

On native Windows, use the managed Windows runner and the native runtime command target. Set `$runtime` to the installed runtime root. Multi-agent installs usually use `%LOCALAPPDATA%\ai-agents-skills\runtime`. Then run:

```powershell
$runtime = if ($env:AAS_RUNTIME_ROOT) { $env:AAS_RUNTIME_ROOT } else { "$env:LOCALAPPDATA\ai-agents-skills\runtime" }
& "$runtime\run_skill.ps1" "skills/modal-research-compute/run_modal_research_compute.ps1" <args>
```

POSIX examples below use `run_skill.sh` and `.sh` command targets; use the Windows command target above on native Windows.

Use this skill when the task is about:

- exhaustive search
- object enumeration
- counterexample hunting
- large parameter sweeps
- remote execution of generated experiment code
- GPU-suitable document, embedding, reranking, or tensor workloads

This skill is the integration layer for the local `research_compute` broker.

## When to prefer this skill

- the user wants Modal involved automatically
- the local machine is CPU, memory, disk, or GPU constrained for the requested workload
- the workload is long-running enough that remote execution is a better fit

## Unified remote offload

Route through the broker's configured `routing_order`; the recommended order is
`local > Kaggle > Colab > Modal > Hetzner > GitHub Actions`. A valid custom configured order
is honored, with local fixed first and supported remote lanes unique, reordered, or
omitted. GitHub Actions is the last recommended lane and is appropriate only
for proportionate validation of a private repository's own committed experiment
code when earlier adequate lanes are unavailable. Follow the contract in
`references/github-actions-offload.md` (driver signature, per-config SIGALRM,
no Pool on 2-core runners, merge `needs:` + non-vacuous banked-value controls,
loud-fail semantics, staged pushes, merge-back/resume). The broker checks the
GitHub Actions minutes gate before dispatch.

A failed readiness, quota, or budget gate makes that lane unavailable and the
router continues through the configured order. Lane checks are lazy, so a safe
local decision and an earlier accepted remote lane do not contact later providers. Treat the job as blocked only
after the permitted cascade is exhausted, or when an explicit backend override
fails its selected lane's gate.

When remote offload is unavailable (minutes exhausted, broker down,
unverifiable credit) and computation must run locally, follow
`references/local-compute-throttle.md` (one lockfile-guarded single-process
job, idle priority per OS, subprocess-timeout watchdogs, chunked resumable
checkpoints, load/CPU guards) — its rules are cross-platform (Linux, macOS,
Windows).

## Multi-backend parallel fan-out (v2)

For a LARGE divisible batch job — M independent, resumable chunks (a sweep or
enumeration split into shards) — the fan-out scheduler splits the chunks across
SEVERAL lanes at once (some chunks local, some on the free lane, some on a paid
lane), each lane sized to its spare capacity, to minimise makespan while
minimising cost. It is a scheduler on top of the same per-lane probes; small
jobs keep using the single-lane router. Fan-out is opt-in (`[fanout].enabled`)
and triggers only when the job declares at least `[fanout].min_chunks` chunks.

Each job carries a `policy.speed_cost_weight` in `[0, 1]` (0 cheapest / free
lanes only, 1 fastest / recruit paid lanes, 0.5 blend). Every hard rail still
binds — per-lane budget caps, the €3/day auto-approve envelope, the GitHub
Actions 60% minutes cap, Kaggle's weekly GPU-hour quota, and local's
self-preservation load-cap are enforced as per-lane chunk ceilings the knob can
never breach. See `compute-offload-routing.md` for the full contract. Plan a
fan-out (no dispatch) with `run fanout-plan job.json`; a failed lane's
unfinished chunks are reassigned to a healthy lane so no resumable work is lost.
Completed chunks still consume cumulative lane rails during reassignment, and a
successful retry replaces an earlier failed/vacuous duplicate during merge.

## Core workflow

Work through `compute-offload-sizing-gate` first: measure the workload, read the
declared lane capacity, and only then size the manifest. The planner sizes the
job against `modal_backend.FUNCTION_CAPACITY` — the same table `modal_app.py`
builds its `@app.function(...)` decorators from — but it can only enforce the
numbers you supply, so an unmeasured peak RSS defeats the check.

1. If local resources matter, run `get-available-resources`.
2. Build a broker manifest JSON for the task. The resource block must be the
   top-level **`constraints`** key; any other top-level key is rejected
   (`unknown_manifest_key`).
3. Run broker `plan` (or `fanout-plan` for a large divisible job). Confirm the
   plan echoes a non-empty `constraints` block equal to what was submitted, and
   read Modal's trail reason: `modal_capacity_exceeded:ram_gb …` means the job
   does not fit, and `cores_oversubscribed=…` means it fits but will run at a
   fraction of the estimated throughput.
4. Use `run plan` as the decision boundary. Execute a selected Kaggle or Hetzner lane
   through its corresponding lane skill; `run submit job.json` dispatches only Modal/GitHub Actions.
   Execute an accepted local plan under the broker's reported worker limits.
5. Use the selected lane's `wait` and `fetch` commands to retrieve results and logs.

## Runtime commands

Linux (use the owner-controlled installed runtime for the current agent):

```bash
# Any owner-controlled installed runtime is accepted; execute directly so #!/bin/bash -p applies.
launcher="${AAS_RUNTIME_ROOT:-$HOME/.local/share/ai-agents-skills/runtime}/run_skill.sh"
run() { "$launcher" skills/modal-research-compute/run_modal_research_compute.sh "$@"; }
```

```bash
run bootstrap                          # one-time: generate config if absent, authenticate gh, check deps, doctor
run doctor                             # routing warning + Modal and optional GitHub Actions readiness
run plan        /path/to/job.json
run fanout-plan /path/to/job.json      # v2: split a large divisible job across lanes (no dispatch)
run submit /path/to/job.json
run wait   <job_id>
run fetch  <job_id> --dest /path/to/output
```

On targets that install a local skill wrapper, that wrapper should forward to
the same runtime command target.

```bash
skills/modal-research-compute/run_modal_research_compute.sh doctor
```

Windows:

```powershell
$runtime = if ($env:AAS_RUNTIME_ROOT) { $env:AAS_RUNTIME_ROOT } else { "$env:LOCALAPPDATA\ai-agents-skills\runtime" }
& "$runtime\run_skill.ps1" `
  "skills/modal-research-compute/run_modal_research_compute.ps1" `
  doctor
```

## Lean projects

Points to watch, from Lean 4 projects with Mathlib that ran on Modal in December 2026.

- **The job.** The program is Python text in `payload.python_source` (in base64:
  `payload.python_source_b64`), and the broker calls its function `main`. Set
  `"policy": {"backend": "modal"}`; otherwise the broker prefers the local machine and Kaggle.
  `memory_mb` from 32768 on selects `run_highmem_job`. A commit that is not pushed travels in
  the program, for example as a `git bundle` in base64.
- **A short job first.** Send a job to `run_cpu_job` that does everything up to the first
  compilation: tools, checkout, Lean, the Mathlib cache, one small Lean file and Bubblewrap.
  It takes about four minutes and finds what would otherwise stop the main job.
- **Bubblewrap**, which `lake check` and `lake comparator` need.
  - Create `/run/user` first. Without it `lake check` stops with "Can't create file
    /run/user: Read-only file system".
  - Containers on Modal always run as root (https://modal.com/docs/guide/existing-images),
    without the right to create namespaces directly. `bwrap` asks for a user namespace by
    itself only when it is not started by root, so `bwrap --ro-bind / / true`, the test that
    `leanprover/lean-action` v1.8.0 makes before `lake check`, is refused: "Creating new
    namespace failed: Operation not permitted". It works with `--unshare-user`, for example
    through a script named `bwrap`, earlier in `PATH`, that adds this option. Lake's own call
    has `--unshare-all` and is not affected.
  - GitHub's runner differs: a job there runs as an ordinary user on a virtual machine. On
    Ubuntu 24.04 it needs `sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0`
    before the check; on Ubuntu 26.04, now `ubuntu-latest`, the sandbox starts without it. A
    run on Modal shows neither.
- **Tools.** The image has no `git`, `curl`, `sudo` or `bwrap`; `apt-get` installs them. Leave
  out the `sysctl` line of a GitHub workflow.
- **Threads.** `nproc` shows 18 in `run_cpu_job` and 20 in `run_highmem_job`, not the reserved
  4 and 16, and Lake starts as many jobs. Set `LEAN_NUM_THREADS`: the reserved cores, or 4 when
  the run is to show what GitHub's runner needs. With Lean 4.35 and 4.36 it does not reach the
  sandbox of `lake check` and `lake comparator`.
- **Memory.** `/proc/meminfo` shows the host. Sum `Anonymous` in `/proc/<pid>/smaps` over the
  processes: `VmRSS` counts the shared pages of the `.olean` files once for each process, and
  its sum reached 111 GB on a function with 64 GB reserved. With Lean 4.37 the highest value of
  `lake check` came near its end, when `lake` still holds the export and `leanchecker` replays
  it. The `/tmp` inside the sandbox is in memory too and is not part of this sum; the export
  file lies outside it, on the disk of the container.
- **Time and cost** on `run_highmem_job`, at the list price of December 2026.
  - Lean 4.37.0, 929 modules to compile (211 of the project, the others from two dependencies
    without a cache), 4 threads: 3 minutes for the Mathlib cache, 31 for `lake check` with at
    most 11.8 GB, 2 for `lake comparator`; 37 minutes in all, about 0.8 USD.
  - Lean 4.35.0, 806 modules, no limit on the threads: 18 minutes for `lake build`, 66 for
    `lake check`; 87 minutes in all, about 1.8 USD.
  - Where Lean may not run on the user's machine, these figures stand in for the measurement
    that `compute-offload-sizing-gate` asks for.
  - Most jobs start within seconds, but two waited 8 and 26 minutes.
  - The broker compares its cost cap with an estimate before the start and passes no time limit
    to Modal. A job ends at the limit of the function (6 hours, about 7.6 USD) or at one in the
    program itself: set one, with some minutes left for packing the results.
- **Results.** Only what `main` returns comes back, with what Python itself prints; if `main`
  raises, only the text of the exception does, so catch it and return it. The output of other
  programs goes only to Modal's log and the disk of the container is lost, unless the job
  collects them. Return the logs compressed. Write one line for each finished step to
  `sys.__stderr__`: it goes to Modal's log, which the Starter plan keeps for one day (the broker
  has no command for it; `modal app logs <app> --function-call <call id>`).
- **Waiting.** Use `submit` and then `wait`: `submit --wait` records no call id, so a lost
  connection loses the result. When `wait --timeout` runs out, the broker reports `failed` with
  an empty `detail` although the job goes on: call `wait` again, do not submit again.

## Operational notes

- The broker is the decision boundary. Do not call Modal directly from the normal Codex flow when the broker can handle the task.
- The managed broker wrapper consumes `AAS_COMPUTE_SECRETS_FILE` from the
  launcher environment. That protected file accepts exactly `HCLOUD_TOKEN`,
  `HCLOUD_SSH_KEYS`, `KAGGLE_API_TOKEN`, and `KAGGLE_CONFIG_DIR`; the strict
  managed loader validates the shared authority without printing values, then
  removes all four cross-lane keys and the pointer from the Modal child. Modal
  keeps only its native profile/config or `MODAL_TOKEN_ID` and
  `MODAL_TOKEN_SECRET` authority. Do not put a pointer or credential assignment
  in a job manifest or loop env.
- CPU-heavy combinatorial workloads should default to remote CPU or high-memory CPU, not GPU.
- GPU use should be explicit in the manifest or clearly justified by the workload.
- `doctor` and `plan` work without a deployed Modal app. Modal-backed submission and `deploy` need a Modal-authenticated host; GitHub Actions wait/fetch use an attempt-unique dispatch id plus the recorded exact GHA run id and `gh`, not Modal credentials. Unverifiable GHA timing stays reserved, while verified billed-equivalent usage remains accrued through the UTC billing cycle. Kaggle and Hetzner plans hand off to their lane drivers.
- Linux hosts become Modal-ready after `make provision-skill-python ARGS="--apply --real-system"` installs `modal` (`workspace/research_compute/requirements-modal.txt`) into the admitted skill venv, then `<skill-venv>/bin/modal token set` or `modal token new`. The managed launcher runs the interpreter isolated and pins the child `PATH` to `<skill-venv>/bin:/usr/bin:/bin`, so a `pip install --user` copy is neither importable nor on `PATH`.
- Windows hosts should install `modal` into the selected Python environment and ensure `modal.exe` is on `PATH` so broker deploy can find it.
- Broker state persists under the runtime memories tree, while fetched outputs materialize under the caller workspace by default.
- One-time per machine, run `bootstrap`: it generates `research-compute.toml` from the example if absent (never overwriting an existing one), authenticates `gh`, checks deps, and runs `doctor`. Use this to set up a host that does not have the full system installer.
- GitHub Actions ToS compliance: the broker's `gha` lane runs only inside a private research repo, executes that repo's own committed experiment code (parameters are data, never executed), is budget-gated, and is the last recommended automatic backend after local, Kaggle, Colab, Modal, and Hetzner — never a general compute pool. Configure it under `[gha]` in `research-compute.toml`.

## Recommended templates

When this skill is involved, consider these workflow templates (install via
the `workflow-templates` artifact profile, or `--with-deps` to pull backing skills):

- `compute-offload-sizing-gate` -- Pre-dispatch worksheet: measure the workload, read the declared lane capacity, write the manifest in the correct dialect, assert the plan, and verify the realized allocation.
- `autonomous-research-loop-runbook` -- Bounded autonomous research-loop runbook with four stop conditions, single-path solving, mandatory cross-agent verification, fresh-agent backtracking, and five-lane broker-routed heavy-compute offload with per-lane safety gates.
- `engineering-delivery-loop-runbook` -- Bounded build-and-deliver loop runbook: single-path implementation with seen-to-fail proof, cross-agent diff verification, behavior-preserving cleanup, and five-lane broker-routed heavy-compute offload with per-lane safety gates.

For a portable directory or ZIP, use the `colab-research-compute` launcher
and `plan --bundle PATH`. The pinned form adds `--backend colab`. Follow
that skill for separate approval of the account, inputs, runtime, network
and compute-unit exposure before `submit --bundle`. Colab is disabled by
default and handles one CPU or GPU unit per attempt.
