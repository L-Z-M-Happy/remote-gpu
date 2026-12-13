#!/usr/bin/env bash
set -uo pipefail

# CUDA_VISIBLE_DEVICES is set by the launcher. Do not hardcode a GPU here.
echo "START $(date -Is) GPU=${CUDA_VISIBLE_DEVICES:-none}"
nvidia-smi --query-gpu=index,memory.free --format=csv,noheader,nounits

# Activate the project environment.
source /opt/conda/etc/profile.d/conda.sh
conda activate <env>

python train.py --config configs/exp1.yaml
