# Long jobs and training

## Preflight

Before a long run:

1. `rgpu status` — host, SSH and scheduler.
2. `rgpu doctor` — tools, disks, GPUs, `source/`/`data/`/`logs/`.
3. `rgpu push` exits 0.
4. Data exists on the server under `data/`; check free space and inodes.
5. The project environment works: `rgpu run "source ... && python -c 'import ...'"`.
6. `rgpu preflight --smoke "<tiny command>"` completes with exit 0.

Cheap checks first. A missing import or a path error should not be discovered
after 30 minutes of compute.

## Execution model

There is no persistent shell. Each `rgpu run` is one short SSH call:

```text
cd <remote_dir>/source && <env_setup> && <command>
```

`conda activate` does not survive to the next call. Put activation in
`env_setup`, in `--env-setup`, or in the job script.

## Job wrapper

`rgpu job` writes:

```text
<remote_dir>/.rgpu/jobs/<name>.sh
```

It:

1. `cd` to `<remote_dir>/source`.
2. Exports `CUDA_VISIBLE_DEVICES` if `--gpu` was passed.
3. Runs `env_setup`.
4. Writes `START`, `HOST`, `GPU`, `RUN` to stdout (captured in `logs/<name>.log`).
5. Runs the command, or the script passed with `--script`.
6. Optionally wraps it in `timeout --signal=INT --kill-after=60s` for
   `--max-hours`.
7. Writes `__RGP_TIMEOUT__ 124` if the time box fired, then
   `__RGP_EXIT__ <code>` and exits with that code.

The launcher depends on the scheduler:

- `tmux`: `bash <wrapper> > <log> 2>&1`
- `sbatch`: `#SBATCH --output=<log>` / `--error=<log>`
- `k8s`: the container runs `bash <wrapper> 2>&1 | tee -a <log>`

## Schedulers

```powershell
# A normal Linux box
rgpu job --name exp1 --scheduler tmux --gpu 0 -- "python train.py"

# Slurm
rgpu job --name exp1 --scheduler sbatch --partition gpu --time 4:00:00 `
  --gpu 0 -- "python train.py"

# Kubernetes
rgpu job --name exp1 --scheduler k8s --image <image> --pvc <claim> `
  --mount-path /workspace -- "python train.py"
```

`auto` prefers `sbatch`, then `tmux`. Kubernetes is explicit.

For Slurm, do not run training on a login node. `rgpu job --scheduler sbatch`
submits and returns. For Kubernetes, the PVC must contain the project at
`--mount-path`; `kubectl` runs locally.

## Output layout

**`rgpu` does not prescribe an output layout.** There is no required `runs/`,
`metrics.json` or `best.pth`. Decide with the project, for example:

```text
outputs/<name>/        # generic outputs
checkpoints/<name>/    # model checkpoints
results/<name>/        # metrics, tables, images
source/...             # if the project expects outputs next to the code
```

Pull only what you need:

```powershell
rgpu pull logs/<name>.log --yes
rgpu pull outputs/<name> --yes
rgpu pull checkpoints/<name>/latest.pt --yes
```

Non-log paths default to `.rgpu/artifacts/<basename>/`; use `--into` for a
different destination. An existing target is refused unless `--force`.

## Checkpoints and resume (if applicable)

- Save to a durable project directory, not `/tmp`.
- Keep a `latest` checkpoint for resume and a `best` checkpoint for selection;
  avoid an unbounded per-iteration checkpoint tree.
- Make the command load the latest checkpoint unconditionally on startup if the
  project supports resume.
- Test resume once: stop the job, relaunch with the same name/config, confirm
  the step counter continues.
- Use `--max-hours` for a time box; it stops the job, not the machine.
- `rgpu pull <dir> --manifest` writes a path/size/sha256 manifest and verifies
  the pulled tree. `rgpu verify <dir> --manifest <file>` compares later.

## Monitoring

- `rgpu jobs` — scheduler, state, rc, GPU, start time, log path.
- `rgpu logs <name> --tail 100`.
- `rgpu logs <name> --follow --timeout 120` for a bounded stream.
- The exit marker is authoritative: `__RGP_EXIT__ 0` = success.
- `__RGP_TIMEOUT__ 124` means the time box fired.
- A job that disappears without an exit marker is `unknown`, not success.
- `rgpu stop <name> --grace 10` sends Ctrl-C, waits for the marker, then kills
  the tmux session. `sbatch` uses `scancel`; `k8s` deletes the Job.
- `rgpu jobs --reconcile` reports tmux sessions with no local record.

## Provenance

Each job record includes:

- scheduler, job id/session, host, remote dir
- command and its sha256
- script and its sha256
- git commit and dirty flag
- GPU, start time, rc, log path, max-hours

Use `rgpu jobs --json` to archive or inspect it. The record is a local cache;
if it is lost, `rgpu jobs --reconcile` can at least show tmux sessions.

## Common failures

| Symptom | Check |
|---|---|
| dies within seconds | log tail: missing env, bad path, import error, command typo |
| `ModuleNotFoundError` after a reconnect | expected: there is no persistent shell; put activation in `env_setup` |
| out of memory | host/GPU memory, batch/worker size, `--gpu` choice |
| no progress / stalled | process list, log mtime, CPU/GPU usage |
| output missing | disk full, wrong output path, script crashed before save |
| `sbatch: command not found` | Slurm is not installed on the host; use tmux or K8s |
| `kubectl: command not found` | install kubectl locally; k8s uses the local client |
| `timeout` not found | `--max-hours` is ignored; install coreutils or set a Slurm time limit |
| loss NaN / divergence (DL) | precision, LR, warmup, data ranges |
| DDP/FSDP hang (DL) | rank logs, `torchrun` args, one-rank divergence |

Keep the log and the job record with the job. They are the evidence for what
was actually executed.
