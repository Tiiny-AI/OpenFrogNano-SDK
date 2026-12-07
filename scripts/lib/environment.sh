# Shared checkout and optional deployment settings for the SDK commands.
SDK_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)"
if [[ -n "${SDK_CONFIG:-}" ]]; then
  set -a
  source "$SDK_CONFIG"
  set +a
fi
RL_ROOT="$SDK_ROOT/components/OpenFrogNano-RL"
TASKPILOT_ROOT="$SDK_ROOT/components/OpenFrogNano-TaskPilot"
HERMES_ROOT="$SDK_ROOT/components/OpenFrogNano-Hermes"
export PYTHONPATH="$SDK_ROOT/packages/swe-grader/src:$SDK_ROOT/packages/swe-sandbox/src:$SDK_ROOT/packages/swe-harness${PYTHONPATH:+:$PYTHONPATH}"
SDK_RUNS_DIR="${SDK_RUNS_DIR:-$SDK_ROOT/runs}"
if [[ "$SDK_RUNS_DIR" != /* ]]; then SDK_RUNS_DIR="$SDK_ROOT/$SDK_RUNS_DIR"; fi
