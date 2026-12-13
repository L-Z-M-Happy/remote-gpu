#!/usr/bin/env bash
set -euo pipefail

# CUDA_VISIBLE_DEVICES is set by the launcher. Do not hardcode a GPU here.
echo "START $(date -Is) GPU=${CUDA_VISIBLE_DEVICES:-none}"
nvidia-smi --query-gpu=index,memory.free --format=csv,noheader,nounits || true

# Fill this in after asking which environment to use (SKILL.md section 4).
# Examples:
#   PYTHON="$HOME/miniconda3/envs/<env>/bin/python"
#   PYTHON="<project>/.venv/bin/python"
PYTHON="${PYTHON:?set PYTHON to the chosen interpreter}"

"$PYTHON" train.py --config configs/exp1.yaml
