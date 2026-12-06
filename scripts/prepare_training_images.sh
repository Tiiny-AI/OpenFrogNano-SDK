#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/lib/environment.sh"
export PYTHONPATH="$TASKPILOT_ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
args=()
[[ -z "${TRAIN_DATASET:-}" ]] || args+=(--data "$TRAIN_DATASET")
[[ -z "${SWE_SANDBOX_TRAIN_CATALOG:-}" ]] || args+=(--catalog "$SWE_SANDBOX_TRAIN_CATALOG")
[[ -z "${TRAIN_RECIPES:-}" ]] || args+=(--recipes "$TRAIN_RECIPES")
exec "${PYTHON:-python3}" -m swe_sandbox prepare-training-images "${args[@]}" "$@"
