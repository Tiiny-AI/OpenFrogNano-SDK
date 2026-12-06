#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/lib/environment.sh"
: "${HERMES_HOME:?Set HERMES_HOME to the service config directory}"
[[ -f "$HERMES_HOME/config.yaml" ]] || { echo "Missing $HERMES_HOME/config.yaml (see components/OpenFrogNano-Hermes/configs/rollout.yaml)" >&2; exit 2; }
export PYTHONPATH="$HERMES_ROOT:$TASKPILOT_ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
exec "${PYTHON:-python3}" -m trajectory_server serve --host "${HERMES_HOST:-127.0.0.1}" --port "${HERMES_PORT:-8765}" "$@"
