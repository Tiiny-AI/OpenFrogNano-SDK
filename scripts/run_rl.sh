#!/usr/bin/env bash
set -euo pipefail
usage() {
  echo 'Usage: scripts/run_rl.sh {0|1|2} [--check]'
}

if [[ ${1:-} == --help ]]; then usage; exit 0; fi
if [[ ${1:-} != [012] || $# -gt 2 || ( $# -eq 2 && $2 != --check ) ]]; then
  usage >&2
  exit 2
fi
round=$1
source "$(dirname -- "${BASH_SOURCE[0]}")/lib/environment.sh"
export PYTHONPATH="$RL_ROOT:$TASKPILOT_ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
export PYTHON="${PYTHON:-python3}"
export AGENT_PATH="$RL_ROOT/examples/python/agents/hermes_swe_rebench.py"
if [[ "$round" == 0 ]]; then export MODEL_PATH="${MODEL_PATH:-Qwen/Qwen3.5-4B}"; fi
"${PYTHON:-python3}" "$SDK_ROOT/scripts/lib/check_rl.py" "$round"
if [[ ${2:-} == --check ]]; then exit 0; fi
if [[ -z "${OUT_DIR:-}" ]]; then
  mkdir -p -- "$SDK_RUNS_DIR/rl"
  OUT_DIR="$SDK_RUNS_DIR/rl/round$round-$(date -u +%Y%m%dT%H%M%SZ)-$$"
  mkdir -- "$OUT_DIR"
elif [[ "$OUT_DIR" != /* ]]; then
  OUT_DIR="$PWD/$OUT_DIR"
fi
export OUT_DIR
export SWE_ROLLOUT_ARTIFACT_ROOT="${SWE_ROLLOUT_ARTIFACT_ROOT:-$OUT_DIR/rollouts}"
mkdir -p -- "$OUT_DIR" "$SWE_ROLLOUT_ARTIFACT_ROOT"
printf 'RL run directory: %s\n' "$OUT_DIR" >&2
exec "$RL_ROOT/examples/openfrognano/run_round${round}.sh"
