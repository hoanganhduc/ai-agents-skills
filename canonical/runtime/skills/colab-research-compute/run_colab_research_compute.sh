#!/bin/bash -p
set -euo pipefail

# The managed launcher supplies the descriptor-bound interpreter and wrapper.
# Use the installed broker entrypoint for both source and installed layouts.
if [ -z "${AAS_RUNTIME_COMMAND_PATH:-}" ] || [ -z "${AAS_RUNTIME_PYTHON:-}" ]; then
  printf 'Use the managed run_skill.sh launcher for Colab.\n' >&2
  exit 127
fi
root="$(cd -- "$(dirname -- "$AAS_RUNTIME_COMMAND_PATH")/.." && builtin pwd -P)"
export CODEX_CALLER_CWD="$PWD"
exec "$AAS_RUNTIME_PYTHON" -I -B "$root/modal-research-compute/modal_research_compute.py" "$@"
