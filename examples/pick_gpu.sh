#!/usr/bin/env bash
# Print the GPU index with the most free memory.
#
# Usage:
#   ./pick_gpu.sh --host <alias>
#   ./pick_gpu.sh --host <alias> --min-free <megabytes>
#
# Prints one index, or "none" when nvidia-smi is unavailable.
set -uo pipefail

# Test hooks; defaults keep normal ssh/python behavior.
SSH="${RGPU_SSH:-ssh}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/ssh_session.sh"
rgpu_ssh_configure

HOST=""
MIN_FREE=0
PROJECT="."

usage() {
  echo "usage: $0 [--host ALIAS] [--project DIR] [--min-free MB]" >&2
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --host) [[ $# -ge 2 ]] || { echo "ERROR: --host needs a value" >&2; exit 1; }; HOST="$2"; shift 2 ;;
    --project) [[ $# -ge 2 ]] || { echo "ERROR: --project needs a value" >&2; exit 1; }; PROJECT="$2"; shift 2 ;;
    --min-free) [[ $# -ge 2 ]] || { echo "ERROR: --min-free needs a value" >&2; exit 1; }; MIN_FREE="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) usage; exit 1 ;;
  esac
done

if ! [[ "$MIN_FREE" =~ ^[0-9]+$ ]]; then
  echo "ERROR: --min-free must be a decimal number of MB" >&2
  exit 1
fi

check_host() {
  if [[ -z "$1" || "$1" == -* || "$1" =~ [[:space:]] ]]; then
    echo "ERROR: invalid host: $1" >&2
    exit 1
  fi
}

PY="${RGPU_PYTHON:-}"
if [[ -z "$PY" ]]; then
  if command -v python3 >/dev/null 2>&1 && python3 -c 'import sys' >/dev/null 2>&1; then
    PY=python3
  elif command -v python >/dev/null 2>&1; then
    PY=python
  else
    echo "ERROR: python is required" >&2
    exit 1
  fi
fi

config_value() {
  "$PY" - "$PROJECT/.rgpu/config.json" "$1" <<'PY'
import json
import sys
try:
    with open(sys.argv[1], encoding="utf-8") as handle:
        data = json.load(handle)
except Exception:
    data = {}
print(data.get(sys.argv[2], ""))
PY
}

if [[ -z "$HOST" ]]; then
  HOST="$(config_value host)"
fi
if [[ -z "$HOST" ]]; then
  echo "ERROR: no host; pass --host or write .rgpu/config.json" >&2
  exit 1
fi
check_host "$HOST"

OUT="$(
  rgpu_ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" \
    'command -v nvidia-smi >/dev/null 2>&1 && \
     nvidia-smi --query-gpu=index,memory.free --format=csv,noheader,nounits || true' \
    2>&1
)"
RC=$?
if [[ "$RC" -ne 0 ]]; then
  echo "ERROR: ssh failed: $OUT" >&2
  exit 1
fi
if [[ -z "${OUT//[[:space:]]/}" ]]; then
  echo "none"
  exit 0
fi

BEST="$(
  printf '%s\n' "$OUT" | awk -F, '
    NF >= 2 {
      gsub(/[[:space:]]/, "", $1)
      gsub(/[[:space:]]/, "", $2)
      if ($1 ~ /^[0-9]+$/ && $2 ~ /^[0-9]+$/) {
        if (best == "" || $2 + 0 > best) {
          best = $2 + 0
          idx = $1
        }
      }
    }
    END {
      if (idx == "") exit 1
      print idx "," best
    }
  '
)" || true

if [[ -z "$BEST" ]]; then
  echo "none"
  exit 0
fi

INDEX="${BEST%%,*}"
FREE="${BEST##*,}"

if (( 10#$MIN_FREE > 0 )) && (( 10#$FREE < 10#$MIN_FREE )); then
  echo "ERROR: max free ${FREE}MB is below --min-free ${MIN_FREE}MB" >&2
  exit 2
fi

echo "$INDEX"

