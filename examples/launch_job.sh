#!/usr/bin/env bash
# Launch a project script on a remote GPU with nohup.
#
# Usage:
#   ./launch_job.sh --name <job> --script <runner> --log <chosen-log-path>
#   ./launch_job.sh --host <alias> --root <remote-root> --project <local-root> \
#     --name <job> --script <runner> --log <chosen-log-path> --gpu <index>
#
# The script:
#   - reads .rgpu/config.json when --host/--root are omitted;
#   - picks the GPU with the most free memory by default;
#   - exports --python as PYTHON for the experiment script;
#   - starts setsid nohup on the remote host (falls back to nohup);
#   - writes .rgpu/jobs/<name>.json with pid, pgid, process_group,
#     script, log, gpu and started_at.
set -uo pipefail

# Test hooks; defaults keep normal ssh/python behavior.
SSH="${RGPU_SSH:-ssh}"

HOST=""
ROOT=""
NAME=""
SCRIPT=""
LOG_REL=""
GPU_MODE="auto"
PROJECT="."
PYTHON_PATH=""
CONDA_ENV=""

usage() {
  echo "usage: $0 --name NAME --script SCRIPT [--host ALIAS] [--root PATH]" >&2
  echo "       --log PROJECT_SELECTED_PATH [--gpu auto|none|INDEX]" >&2
  echo "       [--python /absolute/python] [--project DIR]" >&2
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --host) [[ $# -ge 2 ]] || { echo "ERROR: --host needs a value" >&2; exit 1; }; HOST="$2"; shift 2 ;;
    --root) [[ $# -ge 2 ]] || { echo "ERROR: --root needs a value" >&2; exit 1; }; ROOT="$2"; shift 2 ;;
    --name) [[ $# -ge 2 ]] || { echo "ERROR: --name needs a value" >&2; exit 1; }; NAME="$2"; shift 2 ;;
    --script) [[ $# -ge 2 ]] || { echo "ERROR: --script needs a value" >&2; exit 1; }; SCRIPT="$2"; shift 2 ;;
    --log) [[ $# -ge 2 ]] || { echo "ERROR: --log needs a value" >&2; exit 1; }; LOG_REL="$2"; shift 2 ;;
    --gpu) [[ $# -ge 2 ]] || { echo "ERROR: --gpu needs a value" >&2; exit 1; }; GPU_MODE="$2"; shift 2 ;;
    --python) [[ $# -ge 2 ]] || { echo "ERROR: --python needs a value" >&2; exit 1; }; PYTHON_PATH="$2"; shift 2 ;;
    --project) [[ $# -ge 2 ]] || { echo "ERROR: --project needs a value" >&2; exit 1; }; PROJECT="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) usage; exit 1 ;;
  esac
done

check_host() {
  if [[ -z "$1" || "$1" == -* || "$1" =~ [[:space:]] ]]; then
    echo "ERROR: invalid host: $1" >&2
    exit 1
  fi
}

if [[ -z "$NAME" || -z "$SCRIPT" ]]; then
  usage
  exit 1
fi
if [[ -z "$LOG_REL" ]]; then
  echo "ERROR: --log is required; choose a project-specific path under logs/" >&2
  usage
  exit 1
fi
if ! [[ "$NAME" =~ ^[A-Za-z0-9._-]+$ ]]; then
  echo "ERROR: --name may contain only letters, digits, dot, dash and underscore" >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/ssh_session.sh"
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
if [[ -z "$PYTHON_PATH" ]]; then
  PYTHON_PATH="$(config_value python)"
fi
CONDA_ENV="$(config_value conda_env)"
if [[ -n "$PYTHON_PATH" && "$PYTHON_PATH" != /* ]]; then
  echo "ERROR: --python must be an absolute remote path" >&2
  exit 1
fi

REMOTE_DIR="$ROOT/$PROJECT_NAME"
REMOTE_SOURCE="$REMOTE_DIR/source"
REMOTE_META="$REMOTE_DIR/.rgpu/jobs/$NAME.json"
EXIT_REL=".rgpu/jobs/$NAME.exit"
EXIT_PATH="$REMOTE_DIR/$EXIT_REL"

if [[ "$LOG_REL" = /* ]]; then
  LOG_PATH="$LOG_REL"
else
  LOG_PATH="$REMOTE_DIR/$LOG_REL"
fi
if [[ "$SCRIPT" = /* ]]; then
  SCRIPT_PATH="$SCRIPT"
else
  SCRIPT_PATH="$REMOTE_SOURCE/$SCRIPT"
fi

q() {
  printf '%q' "$1"
}

rgpu_ssh_session_start "$HOST" || exit 1
trap 'rgpu_ssh_session_stop' EXIT

# Sequential duplicate check; this is not a concurrency lock.
EXISTING="$(rgpu_ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" \
  "cat $(q "$REMOTE_META") 2>/dev/null || true" 2>/dev/null)" || true
if [[ -n "${EXISTING//[[:space:]]/}" ]]; then
  IFS=$'\x1f' read -r OLD_PID OLD_PGID OLD_GROUP < <(
    printf '%s' "$EXISTING" | "$PY" -c '
import json
import sys
try:
    data = json.load(sys.stdin)
except Exception:
    data = {}
print(
    data.get("pid", ""),
    data.get("pgid", ""),
    "1" if data.get("process_group") is True else "0",
    sep="\x1f",
)
' 2>/dev/null | tr -d '\r' || true
  )
  OLD_ALIVE=0
  if [[ "$OLD_PID" =~ ^[0-9]+$ ]] && \
    rgpu_ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" \
      "kill -0 $(q "$OLD_PID") 2>/dev/null"; then
    OLD_ALIVE=1
  elif [[ "$OLD_GROUP" == "1" ]] && [[ "$OLD_PGID" =~ ^[0-9]+$ ]] && \
    rgpu_ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" \
      "kill -0 -$OLD_PGID 2>/dev/null"; then
    OLD_ALIVE=1
  fi
  if [[ "$OLD_ALIVE" -eq 1 ]]; then
    echo "ERROR: job $NAME is still running (pid ${OLD_PID:-?}, pgid ${OLD_PGID:-?})" >&2
    echo "       stop it first, or use a different --name" >&2
    exit 1
  fi
fi

case "$GPU_MODE" in
  auto)
    GPU="$(bash "$SCRIPT_DIR/pick_gpu.sh" --host "$HOST" --project "$PROJECT")" || exit $?
    [[ "$GPU" == "none" ]] && GPU=""
    ;;
  none)
    GPU=""
    ;;
  *)
    if [[ "$GPU_MODE" =~ ^[0-9]+(,[0-9]+)*$ ]]; then
      GPU="$GPU_MODE"
    else
      echo "ERROR: --gpu must be auto, none, or an index/list like 0 or 0,1" >&2
      exit 1
    fi
    ;;
esac

JOB_WRAPPER="$(cat <<'JOB'
trap 'code=$?; printf "%s\n" "$code" > "$2.tmp" && mv -- "$2.tmp" "$2"' EXIT
trap 'exit 143' TERM
bash "$1"
JOB
)"

REMOTE_SCRIPT="$(cat <<EOF
cd $(q "$REMOTE_SOURCE") || exit 1
if [ ! -f $(q "$SCRIPT_PATH") ]; then
  echo "script not found: $(q "$SCRIPT_PATH")"
  exit 1
fi
mkdir -p $(q "$(dirname "$LOG_PATH")") $(q "$REMOTE_DIR/.rgpu/jobs") || exit 1
rm -f -- $(q "$EXIT_PATH") $(q "$EXIT_PATH.tmp") || exit 1
${GPU:+export CUDA_VISIBLE_DEVICES=$(q "$GPU")}
${PYTHON_PATH:+export PYTHON=$(q "$PYTHON_PATH")}
if command -v setsid >/dev/null 2>&1; then
  setsid nohup bash -c $(q "$JOB_WRAPPER") rgpu-job $(q "$SCRIPT_PATH") $(q "$EXIT_PATH") > $(q "$LOG_PATH") 2>&1 < /dev/null &
  setsid_used=1
else
  nohup bash -c $(q "$JOB_WRAPPER") rgpu-job $(q "$SCRIPT_PATH") $(q "$EXIT_PATH") > $(q "$LOG_PATH") 2>&1 < /dev/null &
  setsid_used=0
fi
pid=\$!
sleep 0.2
pgid=\$(ps -o pgid= -p "\$pid" 2>/dev/null | tr -d ' ')
printf 'PID=%s\\n' "\$pid"
printf 'PGID=%s\\n' "\${pgid:-\$pid}"
if [ "\$setsid_used" = 1 ] && [ "\$pgid" = "\$pid" ]; then
  printf 'SETSID=1\\n'
else
  printf 'SETSID=0\\n'
fi
EOF
)"

OUT="$(printf '%s\n' "$REMOTE_SCRIPT" | rgpu_ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" "bash -s" 2>&1)"
PID="$(printf '%s\n' "$OUT" | sed -n 's/^PID=//p' | tail -n1 | tr -d '\r')"
PGID="$(printf '%s\n' "$OUT" | sed -n 's/^PGID=//p' | tail -n1 | tr -d '\r')"
SETSID="$(printf '%s\n' "$OUT" | sed -n 's/^SETSID=//p' | tail -n1 | tr -d '\r')"
if ! [[ "$PID" =~ ^[0-9]+$ ]]; then
  echo "ERROR: launch failed:" >&2
  echo "$OUT" >&2
  exit 1
fi
[[ "$PGID" =~ ^[0-9]+$ ]] || PGID="$PID"
[[ "$SETSID" == "1" ]] || SETSID=0

# A valid job may finish before metadata is written. The remote launch command
# already returned a PID, and the script existence check above caught setup
# failures; do not turn a legitimate quick job (or an immediate job failure)
# into a false launch failure. Use job_status.sh and the recorded log to inspect
# its result after metadata is written.

STARTED="$(date -Is)"
META="$(MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL='*' "$PY" - "$NAME" "$PID" "$LOG_REL" "$GPU" "$STARTED" "$SCRIPT" "$PGID" "$SETSID" "$EXIT_REL" "$PYTHON_PATH" "$CONDA_ENV" <<'PY'
import json
import sys
print(json.dumps({
    "job": sys.argv[1],
    "pid": int(sys.argv[2]),
    "log": sys.argv[3],
    "gpu": sys.argv[4] or None,
    "started_at": sys.argv[5],
    "script": sys.argv[6],
    "pgid": int(sys.argv[7]),
    "process_group": sys.argv[8] == "1",
    "exit_file": sys.argv[9],
    "python": sys.argv[10] or None,
    "conda_env": sys.argv[11] or None,
}, ensure_ascii=False, separators=(",", ":")))
PY
)"

if ! printf '%s\n' "$META" | rgpu_ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" \
  "mkdir -p $(q "$REMOTE_DIR/.rgpu/jobs") && \
   cat > $(q "$REMOTE_META.tmp") && mv $(q "$REMOTE_META.tmp") $(q "$REMOTE_META")"; then
  echo "ERROR: job started but metadata could not be written" >&2
  echo "  host:   $HOST" >&2
  echo "  pid:    $PID" >&2
  echo "  log:    $LOG_PATH" >&2
  echo "  gpu:    ${GPU:-none}" >&2
  echo "  script: $SCRIPT_PATH" >&2
  echo "  write this JSON by hand:" >&2
  echo "  $META" >&2
  exit 1
fi

refresh_server_profile() {
  local profile_project="$PROJECT"
  local profile_script="$SCRIPT_DIR/../scripts/server_profile.py"
  if command -v cygpath >/dev/null 2>&1; then
    profile_project="$(cygpath -w "$PROJECT")"
    profile_script="$(cygpath -w "$SCRIPT_DIR/../scripts/server_profile.py")"
    MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL='*' \
      "$PY" "$profile_script" \
      --project "$profile_project" --host "$HOST" --remote-root "$ROOT" --quiet
  else
    "$PY" "$profile_script" \
      --project "$PROJECT" --host "$HOST" --remote-root "$ROOT" --quiet
  fi
}
if ! refresh_server_profile; then
  echo "warning: server profile was not updated" >&2
fi

echo "job: $NAME"
echo "host: $HOST"
echo "pid: $PID"
echo "gpu: ${GPU:-none}"
echo "python: ${PYTHON_PATH:-from script}"
echo "log: $LOG_REL"

