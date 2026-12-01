#!/bin/bash
# Run `worker review-backlog` against the same database and token registry as
# the running mimir.service. Both come from the live API process's argv
# (--data-dir, --token-file in /proc/<MainPID>/cmdline, NUL-separated, so
# paths with spaces survive intact), so the tool can never land on the stale
# ~/.hermes/mimir/data fallback (1.10 A1). Arguments pass straight through:
#   scripts/review_backlog.sh list --reason-code duplicate_gate
#   scripts/review_backlog.sh apply --token-file <reviewer.token> --ids a,b --action reject --reason "..."
set -euo pipefail

MIMIR_HOME="${MIMIR_HOME:-$HOME/.hermes/mimir}"
UNIT="${MIMIR_API_UNIT:-mimir.service}"
RELEASE="$MIMIR_HOME/releases/current"
PY="$MIMIR_HOME/venvs/current/bin/python3"

pid="$(systemctl show "$UNIT" -p MainPID --value)"
if [[ -z "$pid" || "$pid" == "0" || ! -r "/proc/$pid/cmdline" ]]; then
  echo "review_backlog.sh: $UNIT is not running (MainPID=${pid:-none}); refusing to guess the data-dir" >&2
  exit 2
fi
mapfile -d '' -t argv <"/proc/$pid/cmdline"

data_dir="" registry=""
for ((i = 0; i < ${#argv[@]} - 1; i++)); do
  case "${argv[i]}" in
    --data-dir) data_dir="${argv[i + 1]}" ;;
    --token-file) registry="${argv[i + 1]}" ;;
  esac
done
if [[ -z "$data_dir" ]]; then
  echo "review_backlog.sh: no --data-dir in the $UNIT process argv; refusing to guess" >&2
  exit 2
fi

# The service's registry always wins: a dev shell's MIMIR_V8_TOKEN_FILE must
# not pair the production database with another registry.
unset MIMIR_V8_TOKEN_FILE
if [[ -n "$registry" ]]; then
  export MIMIR_V8_TOKEN_FILE="$registry"
fi
export MIMIR_HOME MIMIR_DATA_DIR="$data_dir" PYTHONPATH="$RELEASE"
cd "$RELEASE"
exec "$PY" -m mimir_v8.worker review-backlog "$@"
