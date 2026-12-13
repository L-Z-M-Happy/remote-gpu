# Examples for the agent

These are patterns, not requirements. Adapt them to the project. `rgpu` does not
activate environments, select GPUs, define output layouts or know whether the
project is deep learning.

## Environment activation

Conda:

```bash
source /path/to/miniconda3/etc/profile.d/conda.sh
conda activate <env>
```

uv:

```bash
cd <project-root>/source
uv sync
source .venv/bin/activate
```

venv:

```bash
source <project-root>/source/.venv/bin/activate
```

The persistent shell keeps the activation between `rgpu run` calls. For a job,
put the activation in the command or in the `--script`.

## GPU selection

Inspect free memory:

```bash
nvidia-smi --query-gpu=index,memory.total,memory.free,utilization.gpu \
  --format=csv,noheader,nounits
```

Pick a card and pin it:

```powershell
rgpu job --name exp1 --gpu 0 -- "python train.py --config configs/exp1.yaml"
```

or inside a script:

```bash
export CUDA_VISIBLE_DEVICES=0
```

`--gpu` only sets `CUDA_VISIBLE_DEVICES`; it does not choose the card for you.
For AMD/CPU or other runtimes, omit `--gpu` and set the vendor variables in the
script.

## Job script template

Write this locally under the project (for example `source/run_exp.sh`), push it,
and launch it with `--script`:

```bash
#!/usr/bin/env bash
set -euo pipefail

# rgpu starts the wrapper in source/
source /path/to/miniconda3/etc/profile.d/conda.sh
conda activate <env>
export CUDA_VISIBLE_DEVICES=0

mkdir -p ../outputs/exp1
python train.py \
  --data ../data/<dataset> \
  --out ../outputs/exp1 \
  --config configs/exp1.yaml
```

```powershell
rgpu job --name exp1 --script run_exp.sh
```

The job log is `logs/exp1.log`; `runs/` is not required.

## Dataset download

```powershell
rgpu job --name data-<name> -- `
  "export HF_HOME=$PWD/../data/.hf && \
   python -m pip install -U huggingface_hub && \
   hf download <repo> --local-dir ../data/<name>"
```

Or an existing project tool:

```powershell
rgpu job --name data-<name> -- "git clone <url> ../data/<name>"
```

## Checkpoints and resume

There is no required checkpoint layout. A common pattern:

```text
outputs/exp1/
├── latest.pt
├── best.pt
└── metrics.json
```

Load the latest unconditionally on startup if the project supports resume.
Save to the project, not `/tmp`.

## Verify a PyTorch checkpoint

`rgpu verify <path>` only checks size and sha256. For a real load test, run it
as a project-specific command:

```powershell
rgpu run "source /path/to/conda.sh && conda activate <env> && \
  python -c \"import torch; obj=torch.load('outputs/exp1/best.pt', map_location='cpu'); print(type(obj).__name__)\""
```

For multi-GB files, a load test needs enough RAM; otherwise use size + sha256.

## Slurm / sbatch

`rgpu job` is a direct-SSH tmux runner; do not use it to run training on a
Slurm login node. Submit through Slurm instead:

```powershell
rgpu run "cd source && sbatch train.sbatch"
rgpu run "squeue -u $USER"
rgpu run "tail -n 100 slurm-<jobid>.out"
```

Keep the `.sbatch` file in the project; let the agent read the cluster's
partitions/quotas first.

## Multi-GPU / torchrun

```powershell
rgpu job --name exp1 --gpu 0,1,2,3 -- `
  "torchrun --nproc_per_node=4 train.py --config configs/exp1.yaml"
```

Or set `CUDA_VISIBLE_DEVICES` and the launcher arguments inside the job script.

## Logs

- `logs/<name>.log` is the job's stdout/stderr plus `__RGP_EXIT__ <code>`.
- `rgpu logs <name> --tail 100`.
- `rgpu logs <name> --follow --timeout 120`.
- Pull it with `rgpu pull logs/<name>.log`.
