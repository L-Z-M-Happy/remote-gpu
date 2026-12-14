#!/usr/bin/env bash
set -euo pipefail

# Python-only example. Choose the interpreter for this project explicitly and
# pass the project's actual entry point and arguments to this script.
PYTHON="${PYTHON:?set PYTHON to the interpreter chosen for this project}"
if [[ $# -eq 0 ]]; then
  echo "usage: run_exp.sh <python-script> [arguments...]" >&2
  exit 2
fi

exec "$PYTHON" "$@"
