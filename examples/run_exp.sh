#!/usr/bin/env bash
set -euo pipefail

# CUDA_VISIBLE_DEVICES is set by the launcher. Do not hardcode a GPU here.
echo "START $(date -Is) GPU=${CUDA_VISIBLE_DEVICES:-none}"
nvidia-smi --query-gpu=index,memory.free --format=csv,noheader,nounits || true

# Activate the project environment.
CONDA_ENV="${CONDA_ENV:-myenv}"
source /opt/conda/etc/profile.d/conda.sh
conda activate "$CONDA_ENV"

python train.py --config configs/exp1.yaml
