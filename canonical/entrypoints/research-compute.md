# Research Compute Entrypoint

Route heavy-compute planning through the unified `research_compute` broker exposed
by `modal-research-compute`. Its recommended order is
`local > Kaggle > Colab > Modal > Hetzner > GitHub Actions`; a valid custom order may
reorder or omit remote lanes but keeps local first, and explicit backend overrides
are honored. Run local resource checks and a small
sample before offload when practical. Each remote lane must pass its own
readiness and safety gate before dispatch.

Use `run plan` as the decision boundary. Execute a selected Kaggle or Hetzner
lane through its corresponding lane skill; `run submit job.json` dispatches only
Modal/GitHub Actions. Execute an accepted local plan under the broker's reported
worker limits.

For a portable directory or ZIP, use the `colab-research-compute` launcher
and `plan --bundle PATH`. The pinned form adds `--backend colab`. Follow
that skill for separate approval of the account, inputs, runtime, network
and compute-unit exposure before `submit --bundle`. Colab is disabled by
default and handles one CPU or GPU unit per attempt.
