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

# Test hooks; defaults keep normal ssh/python behavior.
SSH="${RGPU_SSH:-ssh}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/ssh_session.sh"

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
    --host) [[ $# -ge 2 ]] || { echo "ERROR: --host needs a value" >&2; exit 1; }; HOST="$2"; shift 2 ;;
    --root) [[ $# -ge 2 ]] || { echo "ERROR: --root needs a value" >&2; exit 1; }; ROOT="$2"; shift 2 ;;
    --name) [[ $# -ge 2 ]] || { echo "ERROR: --name needs a value" >&2; exit 1; }; NAME="$2"; shift 2 ;;
    --project) [[ $# -ge 2 ]] || { echo "ERROR: --project needs a value" >&2; exit 1; }; PROJECT="$2"; shift 2 ;;
    --tail) [[ $# -ge 2 ]] || { echo "ERROR: --tail needs a value" >&2; exit 1; }; TAIL="$2"; shift 2 ;;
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
if ! [[ "$NAME" =~ ^[A-Za-z0-9._-]+$ ]]; then
  echo "ERROR: --name may contain only letters, digits, dot, dash and underscore" >&2
  exit 1
fi
if ! [[ "$TAIL" =~ ^[0-9]+$ ]]; then
  echo "ERROR: --tail must be a number" >&2
  exit 1
fi
GRACE="${RGPU_STOP_GRACE:-2}"
if ! [[ "$GRACE" =~ ^[0-9]+$ ]]; then
  echo "ERROR: RGPU_STOP_GRACE must be a number of seconds" >&2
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
check_host "$HOST"

rgpu_ssh_session_start "$HOST" || exit 1
refresh_server_profile() {
  local profile_project="$PROJECT"
  local profile_script="$SCRIPT_DIR/../scripts/server_profile.py"
  if command -v cygpath >/dev/null 2>&1; then
    profile_project="$(cygpath -w "$PROJECT")"
    profile_script="$(cygpath -w "$SCRIPT_DIR/../scripts/server_profile.py")"
    MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL='*' \
      "$PY" "$profile_script" \
      --project "$profile_project" --host "$HOST" --remote-root "$ROOT" --quiet \
      >/dev/null 2>&1 || true
  else
    "$PY" "$profile_script" \
      --project "$PROJECT" --host "$HOST" --remote-root "$ROOT" --quiet \
      >/dev/null 2>&1 || true
  fi
}
rgpu_cleanup() {
  refresh_server_profile
  rgpu_ssh_session_stop
}
trap 'rgpu_cleanup' EXIT

REMOTE_DIR="$ROOT/$PROJECT_NAME"
REMOTE_SOURCE="$REMOTE_DIR/source"
REMOTE_META="$REMOTE_DIR/.rgpu/jobs/$NAME.json"

META_JSON="$(rgpu_ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" \
  "cat $(printf '%q' "$REMOTE_META")" 2>/dev/null)" || true
if [[ -z "${META_JSON//[[:space:]]/}" ]]; then
  echo "ERROR: no metadata at $HOST:$REMOTE_META" >&2
  exit 1
fi

IFS=$'\x1f' read -r PID LOG_REL GPU STARTED SCRIPT PGID PROCESS_GROUP EXIT_REL < <(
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
    "1" if data.get("process_group") is True else "0",
    data.get("exit_file", ""),
    sep="\x1f",
)
' "$META_JSON" | tr -d '\r'
)

if ! [[ "$PID" =~ ^[0-9]+$ ]]; then
  echo "ERROR: metadata pid is missing or not a number" >&2
  exit 1
fi
if [[ -n "$PGID" ]] && ! [[ "$PGID" =~ ^[0-9]+$ ]]; then
  echo "ERROR: metadata pgid is not a number" >&2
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

EXIT_PATH=""
if [[ -n "$EXIT_REL" ]]; then
  EXIT_PATH="$EXIT_REL"
  [[ "$EXIT_REL" = /* ]] || EXIT_PATH="$REMOTE_DIR/$EXIT_REL"
fi

EXIT_CODE=""
if [[ "$STOP" -eq 1 && -n "$EXIT_PATH" ]]; then
  EXIT_CODE="$(rgpu_ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" \
    "cat $(q "$EXIT_PATH") 2>/dev/null" 2>/dev/null | tr -d '\r')" || true
  if [[ "$EXIT_CODE" =~ ^[0-9]+$ ]] && (( EXIT_CODE <= 255 )); then
    if [[ "$EXIT_CODE" == 0 ]]; then
      echo "status: finished"
    else
      echo "status: failed"
    fi
    echo "exit_code: $EXIT_CODE"
    # A completed job's PID may already have been reused by another process.
    [[ "$STOP" -eq 1 ]] && exit 0
  else
    EXIT_CODE=""
  fi
fi

kill_group() {
  local pgid="$1"
  rgpu_ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" \
    "kill -TERM -$pgid 2>/dev/null || true"
  sleep "$GRACE"
  if rgpu_ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" \
    "kill -0 -$pgid 2>/dev/null"; then
    rgpu_ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" \
      "kill -KILL -$pgid 2>/dev/null || true"
    sleep 1
  fi
  ! rgpu_ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" \
    "kill -0 -$pgid 2>/dev/null"
}

if [[ "$STOP" -eq 1 ]]; then
  if [[ "$PROCESS_GROUP" == "1" ]]; then
    if [[ -z "$PGID" ]]; then
      echo "ERROR: metadata says process_group but has no pgid" >&2
      exit 1
    fi
    if (( PGID <= 1 )); then
      echo "ERROR: refusing to kill process group $PGID" >&2
      exit 1
    fi
  fi

  ARGS="$(rgpu_ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" \
    "ps -p $(q "$PID") -o args= 2>/dev/null || true")" || {
    echo "ERROR: cannot inspect pid $PID on $HOST" >&2
    exit 1
  }
  if [[ -z "${ARGS//[[:space:]]/}" ]]; then
    if [[ "$PROCESS_GROUP" == "1" ]] && \
      rgpu_ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" \
        "kill -0 -$PGID 2>/dev/null"; then
      if [[ "$FORCE" -ne 1 ]]; then
        echo "WARNING: leader $PID is gone but process group $PGID is alive" >&2
        echo "Pass --force to kill the orphaned group" >&2
        exit 1
      fi
      echo "stopping orphaned process group $PGID on $HOST"
      if ! kill_group "$PGID"; then
        echo "WARNING: process group $PGID still has processes" >&2
        exit 1
      fi
      echo "stopped"
      exit 0
    fi
    echo "not running: $NAME (pid $PID)"
    exit 0
  fi

  if [[ -n "$SCRIPT" ]]; then
    SCRIPT_ABS="$SCRIPT"
    [[ "$SCRIPT" == /* ]] || SCRIPT_ABS="$REMOTE_SOURCE/$SCRIPT"
    SCRIPT_BASE="$(basename "$SCRIPT")"
    if [[ "$ARGS" != *"$SCRIPT_ABS"* && "$ARGS" != *"$SCRIPT_BASE"* ]]; then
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

  if [[ "$PROCESS_GROUP" == "1" ]]; then
    ACTUAL_PGID="$(rgpu_ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" \
      "ps -o pgid= -p $(q "$PID") 2>/dev/null | tr -d ' '")" || true
    if [[ -z "$ACTUAL_PGID" ]]; then
      echo "not running: $NAME (pid $PID)"
      exit 0
    fi
    if [[ "$ACTUAL_PGID" != "$PGID" ]]; then
      echo "WARNING: pid $PID is in process group $ACTUAL_PGID, metadata says $PGID" >&2
      if [[ "$FORCE" -ne 1 ]]; then
        echo "Refusing to stop; pass --force to kill the actual group" >&2
        exit 1
      fi
      PGID="$ACTUAL_PGID"
    fi
  fi

  echo "stopping $NAME (pid $PID) on $HOST"
  if [[ "$PROCESS_GROUP" == "1" ]]; then
    if ! kill_group "$PGID"; then
      echo "WARNING: process group $PGID still has processes" >&2
      exit 1
    fi
  else
    rgpu_ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" \
      "pkill -TERM -P $(q "$PID") 2>/dev/null || true; kill -TERM $(q "$PID") 2>/dev/null || true"
    sleep "$GRACE"
    if rgpu_ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" \
      "kill -0 $(q "$PID") 2>/dev/null"; then
      rgpu_ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" \
        "kill -KILL $(q "$PID") 2>/dev/null || true"
      sleep 1
    fi
    if rgpu_ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" \
      "kill -0 $(q "$PID") 2>/dev/null"; then
      echo "WARNING: pid $PID still exists; check children/GPU" >&2
      exit 1
    fi
  fi
  echo "stopped"
  exit 0
fi

STATUS_SCRIPT="$(cat <<'STATUS'
exit_file=$1
log_file=$2
tail_count=$3
pid=$4
logs_only=$5

if [ -n "$exit_file" ] && [ -r "$exit_file" ]; then
  code=$(cat "$exit_file" 2>/dev/null || true)
  case "$code" in
    ''|*[!0-9]*) ;;
    *) printf '__RGPU_EXIT__=%s\n' "$code" ;;
  esac
fi

if [ "$logs_only" != 1 ]; then
  echo '--- process ---'
  ps -p "$pid" -o pid,etime,cmd || echo not-running
  echo '--- GPU ---'
  nvidia-smi --query-gpu=index,memory.free,utilization.gpu --format=csv,noheader,nounits 2>/dev/null || true
fi

echo '--- log tail ---'
tail -n "$tail_count" "$log_file" 2>/dev/null || echo 'log missing'
STATUS
)"

STATUS_ARGS="bash -s -- $(q "$EXIT_PATH") $(q "$LOG_PATH") $(q "$TAIL") $(q "$PID") $(q "$LOGS_ONLY")"
REMOTE_OUTPUT="$(printf '%s\n' "$STATUS_SCRIPT" | rgpu_ssh \
  -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" \
  "$STATUS_ARGS")" || {
  echo "ERROR: status query failed on $HOST" >&2
  exit 1
}
EXIT_CODE="$(printf '%s\n' "$REMOTE_OUTPUT" | sed -n 's/^__RGPU_EXIT__=//p' | head -n 1)"
if [[ "$EXIT_CODE" =~ ^[0-9]+$ ]] && (( EXIT_CODE <= 255 )); then
  if [[ "$EXIT_CODE" == 0 ]]; then
    echo "status: finished"
  else
    echo "status: failed"
  fi
  echo "exit_code: $EXIT_CODE"
fi

echo "job: $NAME"
echo "host: $HOST"
echo "pid: $PID"
echo "gpu: ${GPU:-none}"
echo "started: $STARTED"
if [[ -n "$SCRIPT" ]]; then
  echo "script: $SCRIPT"
fi
printf '%s\n' "$REMOTE_OUTPUT" | sed '/^__RGPU_EXIT__=[0-9][0-9]*$/d'

