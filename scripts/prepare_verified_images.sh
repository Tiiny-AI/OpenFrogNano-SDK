#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/lib/environment.sh"
export PYTHONPATH="$TASKPILOT_ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
args=()
[[ -z "${EVAL_DATASET:-}" ]] || args+=(--data "$EVAL_DATASET")
[[ -z "${SWE_SANDBOX_EVAL_CATALOG:-}" ]] || args+=(--catalog "$SWE_SANDBOX_EVAL_CATALOG")
[[ -z "${VERIFIED_RECIPES:-}" ]] || args+=(--recipes "$VERIFIED_RECIPES")
exec "${PYTHON:-python3}" -m swe_sandbox prepare-verified-images "${args[@]}" "$@"
