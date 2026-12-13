#!/usr/bin/env bash
# Launch a project script on a remote GPU with nohup.
#
# Usage:
#   ./launch_job.sh --name exp1 --script run_exp.sh
#   ./launch_job.sh --host gpu2 --root /data/work --name exp1 \
#     --script run_exp.sh --log logs/exp1/train.log --gpu 3
#
# The script:
#   - reads .rgpu/config.json when --host/--root are omitted;
#   - picks the GPU with the most free memory by default;
#   - starts nohup on the remote host;
#   - writes .rgpu/jobs/<name>.json with pid, log, gpu and started_at.
set -uo pipefail

HOST=""
ROOT=""
NAME=""
SCRIPT=""
LOG_REL=""
GPU_MODE="auto"
PROJECT="."

usage() {
  echo "usage: $0 --name NAME --script SCRIPT [--host ALIAS] [--root PATH]" >&2
  echo "       [--log logs/NAME/train.log] [--gpu auto|none|INDEX] [--project DIR]" >&2
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --host) HOST="${2:-}"; shift 2 ;;
    --root) ROOT="${2:-}"; shift 2 ;;
    --name) NAME="${2:-}"; shift 2 ;;
    --script) SCRIPT="${2:-}"; shift 2 ;;
    --log) LOG_REL="${2:-}"; shift 2 ;;
    --gpu) GPU_MODE="${2:-auto}"; shift 2 ;;
    --project) PROJECT="${2:-}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) usage; exit 1 ;;
  esac
done

if [[ -z "$NAME" || -z "$SCRIPT" ]]; then
  usage
  exit 1
fi
if ! [[ "$NAME" =~ ^[A-Za-z0-9._-]+$ ]]; then
  echo "ERROR: --name may contain only letters, digits, dot, dash and underscore" >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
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
REMOTE_SOURCE="$REMOTE_DIR/source"
[[ -n "$LOG_REL" ]] || LOG_REL="logs/$NAME/train.log"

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

REMOTE_SCRIPT="$(cat <<EOF
cd $(q "$REMOTE_SOURCE") || exit 1
if [ ! -f $(q "$SCRIPT_PATH") ]; then
  echo "script not found: $(q "$SCRIPT_PATH")"
  exit 1
fi
mkdir -p $(q "$(dirname "$LOG_PATH")") || exit 1
${GPU:+export CUDA_VISIBLE_DEVICES=$(q "$GPU")}
if command -v setsid >/dev/null 2>&1; then
  setsid nohup bash $(q "$SCRIPT_PATH") > $(q "$LOG_PATH") 2>&1 < /dev/null &
  setsid_used=1
else
  nohup bash $(q "$SCRIPT_PATH") > $(q "$LOG_PATH") 2>&1 < /dev/null &
  setsid_used=0
fi
pid=\$!
sleep 0.2
pgid=\$(ps -o pgid= -p "\$pid" 2>/dev/null | tr -d ' ')
printf 'PID=%s\\n' "\$pid"
printf 'PGID=%s\\n' "\${pgid:-\$pid}"
printf 'SETSID=%s\\n' "\$setsid_used"
EOF
)"

OUT="$(printf '%s\n' "$REMOTE_SCRIPT" | ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" "bash -s" 2>&1)"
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

sleep 1
if ! ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" \
  "kill -0 $(q "$PID") 2>/dev/null"; then
  echo "ERROR: job is not running after 1s (pid $PID)" >&2
  ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" \
    "tail -n 40 $(q "$LOG_PATH") 2>/dev/null || true" >&2
  exit 1
fi

STARTED="$(date -Is)"
META="$("$PY" - "$NAME" "$PID" "$LOG_REL" "$GPU" "$STARTED" "$SCRIPT" "$PGID" "$SETSID" <<'PY'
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
}, ensure_ascii=False))
PY
)"

REMOTE_META="$REMOTE_DIR/.rgpu/jobs/$NAME.json"
if ! printf '%s\n' "$META" | ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$HOST" \
  "mkdir -p $(q "$REMOTE_DIR/.rgpu/jobs") && cat > $(q "$REMOTE_META")"; then
  echo "ERROR: job started (pid $PID) but metadata could not be written" >&2
  exit 1
fi

echo "job: $NAME"
echo "host: $HOST"
echo "pid: $PID"
echo "gpu: ${GPU:-none}"
echo "log: $LOG_REL"

