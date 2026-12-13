# Examples for the agent

These are patterns, not requirements. Adapt them to the project. `rgpu` does not
activate environments, choose GPUs, define output layouts or know whether the
project is deep learning.

## Environment activation

There is no persistent shell. Use `env_setup` for repeated activation:

```json
{
  "env_setup": "source /path/to/miniconda3/etc/profile.d/conda.sh && conda activate <env>"
}
```

or per command:

```powershell
rgpu run --env-setup "source /path/to/miniconda3/etc/profile.d/conda.sh && conda activate <env>" `
  "python -c 'import torch; print(torch.__version__)'"
```

Conda, uv, venv and docker are all fine; put the activation where the project
expects it. A job script is often the cleanest place:

```bash
#!/usr/bin/env bash
set -euo pipefail
source /path/to/miniconda3/etc/profile.d/conda.sh
conda activate <env>
export CUDA_VISIBLE_DEVICES=0
python train.py --config configs/exp1.yaml
```

```powershell
rgpu job --name exp1 --script run.sh
```

## GPU selection

Inspect free memory:

```bash
nvidia-smi --query-gpu=index,memory.total,memory.free,utilization.gpu \
  --format=csv,noheader,nounits
```

Pick a card and pin it:

```powershell
rgpu job --name exp1 --scheduler tmux --gpu 0 -- "python train.py"
```

`--gpu` only sets `CUDA_VISIBLE_DEVICES` for tmux. For Slurm it adds
`--gres=gpu:<count>`; for Kubernetes it sets `nvidia.com/gpu`. Omit it for AMD,
CPU or a runtime that manages devices itself.

## Job script template

Write this locally under the project (for example `run_exp.sh`), push it, and
launch it:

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
rgpu job --name exp1 --scheduler tmux --script run_exp.sh
```

The job log is `logs/exp1.log`; `runs/` is not required.

## Slurm

```powershell
rgpu job --name exp1 --scheduler sbatch `
  --partition <partition> --time 4:00:00 --gpu 0 `
  -- "python train.py --config configs/exp1.yaml"
```

`--sbatch-arg` adds raw directives:

```powershell
rgpu job --name exp1 --scheduler sbatch `
  --sbatch-arg "mem=64G" --sbatch-arg "cpus-per-task=8" `
  -- "python train.py"
```

Do not run training on a login node. Submit and return; `rgpu jobs` reads
`sacct`/`squeue`, and `rgpu logs` tails the log.

## Kubernetes

```powershell
rgpu job --name exp1 --scheduler k8s `
  --image <registry>/<project>:<tag> `
  --pvc <claim> --mount-path /workspace --namespace <ns> `
  --gpu 0 -- "python train.py"
```

The PVC must be mounted at `--mount-path` and contain the project (`source/`,
`data/`, `logs/`, `.rgpu/`). `kubectl` runs locally.

## Dataset download

```powershell
rgpu job --name data-<name> --scheduler tmux --gpu none -- `
  "export HF_HOME=$PWD/../data/.hf && `
   python -m pip install -U huggingface_hub && `
   hf download <repo> --local-dir ../data/<name>"
```

Or an existing project tool:

```powershell
rgpu job --name data-<name> -- "git clone <url> ../data/<name>"
```

## Preflight

```powershell
rgpu preflight --smoke "python train.py --limit-batches 2 --epochs 1" --timeout 300
```

It runs the doctor checks, launches the smoke command as a job, and returns 0
only if the job exits 0.

## Time box and graceful stop

```powershell
rgpu job --name exp1 --max-hours 8 -- "python train.py"
rgpu stop exp1 --grace 30
```

`--max-hours` wraps the command in `timeout`; `stop --grace` sends Ctrl-C and
waits for the exit marker before killing the tmux session. `sbatch` uses
`scancel`; `k8s` deletes the Job.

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

## Verify a pulled artifact

```powershell
rgpu pull outputs/exp1 --manifest --yes
rgpu verify outputs/exp1 --local-path .rgpu/artifacts/exp1
rgpu verify outputs/exp1 --manifest .rgpu/manifests/exp1.json
```

For a real PyTorch load test, run it as a project command:

```powershell
rgpu run "python -c \"import torch; obj=torch.load('../outputs/exp1/best.pt', map_location='cpu'); print(type(obj).__name__)\""
```

## Logs

- `logs/<name>.log` is the job's stdout/stderr plus `__RGP_EXIT__ <code>`.
- `rgpu logs <name> --tail 100`.
- `rgpu logs <name> --follow --timeout 120`.
- `rgpu pull logs/<name>.log`.
