#!/usr/bin/env bash
set -euo pipefail
if [[ ${1:-} != [012] || $# -gt 2 || ( $# -eq 2 && $2 != --check ) ]]; then
  echo 'Usage: scripts/run_rl_round.sh {0|1|2} [--check]' >&2
  exit 2
fi
round=$1
source "$(dirname -- "${BASH_SOURCE[0]}")/environment.sh"
export PYTHONPATH="$RL_ROOT:$TASKPILOT_ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
export PYTHON="${PYTHON:-python3}"
export AGENT_PATH="$RL_ROOT/examples/python/agents/hermes_swe_rebench.py"
export OUT_DIR="${OUT_DIR:-$SDK_ROOT/runs/round$round}"
export SWE_ROLLOUT_ARTIFACT_ROOT="${SWE_ROLLOUT_ARTIFACT_ROOT:-$OUT_DIR/rollouts}"
if [[ "$round" == 0 ]]; then export MODEL_PATH="${MODEL_PATH:-Qwen/Qwen3.5-4B}"; fi
"${PYTHON:-python3}" "$SDK_ROOT/scripts/check_rl.py" "$round"
if [[ ${2:-} == --check ]]; then exit 0; fi
mkdir -p "$SWE_ROLLOUT_ARTIFACT_ROOT"
exec "$RL_ROOT/examples/openfrognano/run_round${round}.sh"
