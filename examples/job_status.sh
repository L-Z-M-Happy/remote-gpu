#!/usr/bin/env bash
# Show status/logs for a job, or stop it.
#
# Usage:
#   ./job_status.sh --name exp1
#   ./job_status.sh --name exp1 --logs-only
#   ./job_status.sh --name exp1 --stop
#
# Reads .rgpu/jobs/<name>.json on the remote host.
set -uo pipefail

HOST=""
ROOT=""
NAME=""
PROJECT="."
TAIL=100
STOP=0
LOGS_ONLY=0
FORCE=0

usage() {
  echo "usage: $0 --name NAME [--host ALIAS] [--root PATH] [--project DIR]" >&2
  echo "       [--tail N] [--logs-only] [--stop] [--force]" >&2
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --host) HOST="${2:-}"; shift 2 ;;
    --root) ROOT="${2:-}"; shift 2 ;;
    --name) NAME="${2:-}"; shift 2 ;;
    --project) PROJECT="${2:-}"; shift 2 ;;
    --tail) TAIL="${2:-100}"; shift 2 ;;
    --stop) STOP=1; shift ;;
    --logs-only) LOGS_ONLY=1; shift ;;
    --force) FORCE=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) usage; exit 1 ;;
  esac
done

if [[ -z "$NAME" ]]; then
  usage
  exit 1
fi
if ! [[ "$TAIL" =~ ^[0-9]+$ ]]; then
  echo "ERROR: --tail must be a number" >&2
  exit 1
fi

PY=""
if command -v python3 >/dev/null 2>&1 && python3 -c 'import sys' >/dev/null 2>&1; then
  PY=python3
elif command -v python >/dev/null 2>&1; then
  PY=python
else
  echo "ERROR: python is required" >&2
  exit 1
fi

PROJECT="$(cd "$PROJECT" && pwd)" || exit 1
PROJECT_NAME="$(basename "$PROJECT")"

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

[[ -n "$HOST" ]] || HOST="$(config_value host)"
[[ -n "$ROOT" ]] || ROOT="$(config_value remote_root)"
if [[ -z "$HOST" || -z "$ROOT" ]]; then
  echo "ERROR: host/remote_root missing; pass --host/--root or write .rgpu/config.json" >&2
  exit 1
fi

REMOTE_DIR="$ROOT/$PROJECT_NAME"
REMOTE_META="$REMOTE_DIR/.rgpu/jobs/$NAME.json"

META_JSON="$(ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" \
  "cat $(printf '%q' "$REMOTE_META")" 2>/dev/null)" || true
if [[ -z "${META_JSON//[[:space:]]/}" ]]; then
  echo "ERROR: no metadata at $HOST:$REMOTE_META" >&2
  exit 1
fi

IFS=$'\x1f' read -r PID LOG_REL GPU STARTED SCRIPT PGID PROCESS_GROUP < <(
  "$PY" -c '
import json
import sys
try:
    data = json.loads(sys.argv[1])
except Exception:
    data = {}
print(
    data.get("pid", ""),
    data.get("log", ""),
    data.get("gpu") or "",
    data.get("started_at", ""),
    data.get("script", ""),
    data.get("pgid", ""),
    "1" if data.get("process_group") else "0",
    sep="\x1f",
)
' "$META_JSON"
)

if [[ -z "$PID" ]]; then
  echo "ERROR: metadata has no pid" >&2
  exit 1
fi
if [[ "$LOG_REL" = /* ]]; then
  LOG_PATH="$LOG_REL"
else
  LOG_PATH="$REMOTE_DIR/$LOG_REL"
fi

q() {
  printf '%q' "$1"
}

if [[ "$STOP" -eq 1 ]]; then
  [[ "$PGID" =~ ^[0-9]+$ ]] || PGID="$PID"
  ARGS="$(ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" \
    "ps -p $(q "$PID") -o args= 2>/dev/null || true")" || {
    echo "ERROR: cannot inspect pid $PID on $HOST" >&2
    exit 1
  }
  if [[ -z "${ARGS//[[:space:]]/}" ]]; then
    echo "not running: $NAME (pid $PID)"
    exit 0
  fi
  if [[ -n "$SCRIPT" ]]; then
    SCRIPT_BASE="$(basename "$SCRIPT")"
    if [[ "$ARGS" != *"$SCRIPT_BASE"* ]]; then
      echo "WARNING: pid $PID does not look like job $NAME ($SCRIPT)" >&2
      echo "  ps: $ARGS" >&2
      if [[ "$FORCE" -ne 1 ]]; then
        echo "Refusing to stop; pass --force to stop pid $PID anyway" >&2
        exit 1
      fi
    fi
  elif [[ "$FORCE" -ne 1 ]]; then
    echo "WARNING: metadata has no script; pass --force to stop pid $PID" >&2
    echo "  ps: $ARGS" >&2
    exit 1
  fi

  echo "stopping $NAME (pid $PID) on $HOST"
  if [[ "$PROCESS_GROUP" == "1" ]] && (( PGID > 1 )); then
    ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" \
      "kill -TERM -$PGID 2>/dev/null || true"
    sleep 2
    if ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" \
      "kill -0 -$PGID 2>/dev/null"; then
      ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" \
        "kill -KILL -$PGID 2>/dev/null || true"
    fi
  else
    ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" \
      "pkill -TERM -P $(q "$PID") 2>/dev/null || true; kill -TERM $(q "$PID") 2>/dev/null || true"
    sleep 2
    if ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" \
      "kill -0 $(q "$PID") 2>/dev/null"; then
      ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" \
        "kill -KILL $(q "$PID") 2>/dev/null || true"
    fi
  fi

  if ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" \
    "kill -0 $(q "$PID") 2>/dev/null"; then
    echo "WARNING: pid $PID still exists; check children/GPU" >&2
    exit 1
  fi
  echo "stopped"
  exit 0
fi

echo "job: $NAME"
echo "host: $HOST"
echo "pid: $PID"
echo "gpu: ${GPU:-none}"
echo "started: $STARTED"
if [[ -n "$SCRIPT" ]]; then
  echo "script: $SCRIPT"
fi

if [[ "$LOGS_ONLY" -eq 0 ]]; then
  ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" \
    "ps -p $(q "$PID") -o pid,etime,cmd || echo not-running"
  ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" \
    "nvidia-smi --query-gpu=index,memory.free,utilization.gpu --format=csv,noheader,nounits 2>/dev/null || true"
fi

echo "--- log tail ---"
ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" \
  "tail -n $TAIL $(q "$LOG_PATH") 2>/dev/null || echo 'log missing'"

