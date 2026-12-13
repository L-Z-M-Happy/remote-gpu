# Execution model

## Short SSH, no daemon

`rgpu` does not keep a local daemon or a persistent remote shell. Every command
is one SSH invocation:

```text
ssh <options> <destination> "bash -lc '<command>'"
```

Consequences:

- `cd`, exports and `conda activate` do **not** persist between `rgpu run`
  calls. Make each command self-contained, or set `env_setup` in
  `.rgpu/config.json`.
- A dropped connection only loses the command in flight. Scheduler-owned jobs
  (`tmux`, `sbatch`, Kubernetes) are unaffected.
- There is no `open`, `close`, `wait` or `session.json`.

`rgpu run` and the job wrapper start in `<remote_dir>/source`. Other commands
use absolute paths and do not `cd` first.

## Command construction

`core.ssh_run(config, command)` builds:

```text
cd <source> && <env_setup> && <command>
```

and sends it as one argument to `bash -lc`. `--env-setup` overrides the project
`env_setup` for one call. A command that needs a different directory can `cd`
inside the command string.

## Schedulers

`rgpu job` hands long work to one of three adapters:

| Scheduler | Launch | Status | Stop |
|---|---|---|---|
| `tmux` | `tmux new-session -d -s <name> -c <source> "bash <wrapper> > <log> 2>&1"` | `tmux has-session -t '=<name>'`, then the log marker | Ctrl-C, wait for the marker, `kill-session -t '=<name>'` |
| `sbatch` | `sbatch --parsable <script>` with `#SBATCH` directives | `sacct`/`squeue`, then the log marker | `scancel <job-id>` |
| `k8s` | local `kubectl apply -f -` of a `batch/v1` Job | local `kubectl get job -o json` | local `kubectl delete job` |

`auto` prefers `sbatch`, then `tmux`. Kubernetes is explicit because it needs
an image, a PVC and a kubeconfig.

### Job wrapper

Every scheduler runs the same wrapper at
`<remote_dir>/.rgpu/jobs/<name>.sh`:

1. `cd` to `<remote_dir>/source`.
2. Export `CUDA_VISIBLE_DEVICES` if `--gpu` was passed.
3. Run `env_setup`.
4. Write `START`, `HOST`, `GPU`, `RUN` to stdout (the launcher captures it in
   `logs/<name>.log`).
5. Run the command or script, optionally under
   `timeout --signal=INT --kill-after=60s <max-hours>`.
6. Write `__RGP_TIMEOUT__ 124` if the time box fired, then
   `__RGP_EXIT__ <rc>` and exit with that code.

`tmux` redirects the wrapper to the log; `sbatch` uses `#SBATCH --output`;
Kubernetes uses `tee -a` inside the container.

### Slurm notes

- `--partition`, `--time` and repeated `--sbatch-arg` map to `#SBATCH`
  directives. `--gpu 0,1` becomes `#SBATCH --gres=gpu:2` by default; override
  with `--sbatch-arg "gres=gpu:..."` if the cluster uses another syntax.
- The wrapper is a normal batch script. Do not run training on a login node.
- `jobs` reads `sacct` first, then `squeue`, then the log marker.

### Kubernetes notes

- Required: `--image`, `--pvc`. Optional: `--namespace`, `--mount-path`,
  `--service-account`, `--k8s-context`.
- `--mount-path` is where the PVC is mounted inside the container and must
  contain the project (`source/`, `data/`, `logs/`, `.rgpu/`). The default is
  the host `remote_dir`, which works when the PVC is mounted at the same path.
- `rgpu` uses the local `kubectl`, so the kubeconfig must be available on the
  machine running the agent.

## State

Local `.rgpu/`:

```text
config.json      host, remote_root, transport, scheduler, env_setup, project_id
jobs.json        job registry with scheduler, ids, log, command hashes, git
lock             cross-process lock for jobs.json and config writes
manifests/       manifests written by `rgpu manifest` / `pull --manifest`
artifacts/       default destination for non-log pulls
logs/            local copies of rgpu output
```

Remote project:

```text
source/              code
data/                datasets
logs/<job>.log       job log
.rgpu/jobs/<job>.sh  wrapper
.rgpu/jobs/<job>.sbatch
.rgpu-remote.json    project_id + local_root marker
```

## Trust boundary

- Global/host config may set `ssh_args`/`ssh_extra_args`; **project config may
  not**. This prevents a cloned repository from injecting `ProxyCommand` or
  `LocalCommand` into `ssh`.
- A project config may set `env_setup`, which is executed as part of every
  `run`/`job`. Treat `.rgpu/config.json` as code.
- New host keys are scanned with `ssh-keyscan` and must be accepted explicitly.
  The password is sent only after the key is trusted.
