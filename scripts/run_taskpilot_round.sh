#!/usr/bin/env bash
set -euo pipefail

usage() {
  echo 'Usage: scripts/run_taskpilot_round.sh NAME GENERATION_CONFIG RUN_CONFIG [--prepare-only --selection-seed N]'
}

if [[ ${1:-} == --help ]]; then usage; exit 0; fi
if [[ $# -lt 3 || ! $1 =~ ^[a-zA-Z0-9][a-zA-Z0-9._-]*$ ]]; then usage >&2; exit 2; fi
name=$1
generation_config=$2
run_config=$3
shift 3

source "$(dirname -- "${BASH_SOURCE[0]}")/environment.sh"
export PYTHONPATH="$TASKPILOT_ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
output="$SDK_RUNS_DIR/taskpilot/$name"
printf 'TaskPilot run directory: %s\n' "$output" >&2
exec "${PYTHON:-python3}" -m taskpilot run-taskpilot-round "$generation_config" "$run_config" "$output" "$@"
