---
name: remote-gpu
description: "Keep code local while running GPU training and large dataset downloads on a remote Linux server. Uses short SSH commands, syncs code only (rsync on Linux/macOS, tar over SSH on Windows), and hands long work to tmux, Slurm sbatch or a Kubernetes Job. Adds a host registry, passwordless bootstrap, preflight checks, job provenance, logs, manifests and artifact verification. Use for 远程训练, 服务器 GPU, 数据集下载, Slurm, Kubernetes, 多服务器."
---

# Remote GPU (rgpu)

## Use this skill when

- The task needs a GPU or a large dataset download, and the work should run on a
  remote Linux server while the code stays local.
- The user asks to run training on a configured host, inspect GPU memory,
  download a dataset on the server, monitor a run, or pull results back.
- The user says: 远程训练, 服务器跑, 租的卡, GPU, 数据集下载, Slurm, sbatch,
  Kubernetes, 多服务器, 断点续训.

Do **not** use it for local-only work, or for a one-off `ssh host "command"`
where no project directory or durable job is involved.

## Hard rules

1. **Every command is a short SSH call.** There is no local daemon and no
   persistent remote shell. `cd`, exports and `conda activate` do **not** carry
   over between `rgpu run` calls; make each command self-contained or set
   `env_setup`.
2. **Long work goes to a scheduler.** Anything over ~2 minutes (training,
   dataset download, evaluation sweep) must run as `rgpu job`, not `rgpu run`.
   Supported schedulers: `tmux`, `sbatch` (Slurm), `k8s` (Kubernetes Job).
3. **Local code is the source of truth.** Edit locally, then `push`. Do not
   hand-edit code on the server; if you must, copy the change back immediately.
4. **Datasets and checkpoints stay on the server.** Never download a dataset
   locally or upload one from local. Never pull a checkpoint without asking.
5. **One local project root ↔ one remote project folder.** The remote folder
   name is exactly the local project root folder name, under `<remote_root>`;
   it cannot be overridden. The marker refuses a non-empty unmarked directory
   and a folder owned by another project ID. Read-only `status`/`doctor`/`jobs`
   do not create remote files.
6. **Confirm before destructive or expensive actions:** `stop`, `pull` above the
   configured size limit, `push --prune`, `--force` overwrites, deleting remote
   files, or launching a multi-GPU job. Pass `--yes` only after the user agrees.
7. **No secrets in commands.** Put dataset/tracker API tokens in a server-side
   file with `chmod 600` (or the platform's credential store). Use a private
   prompt or `read -s`; never paste the token into a command, a job name, a log
   line or the repository. `rgpu run` logs commands.
8. **First use needs confirmation.** Do not upload a project or start a job
   until the user has agreed on the host and project. Check `rgpu status` first.
9. **The host is chosen by the user; never assume one.** Use `rgpu host list`
   and `rgpu host test <alias>`. If passwordless SSH works, use it. If not, ask
   for alias/hostname/port/user (never the password in chat), then run
   `rgpu host add`. A new host key must be accepted explicitly
   (`--trust-host-key <sha256>` or `--accept-new-host-key`), or confirmed at an
   interactive prompt.

## Locating the CLI

Resolve this skill's directory first. It is usually one of:

```text
<project>/.agents/skills/remote-gpu/
<project>/.claude/skills/remote-gpu/
<project>/.opencode/skills/remote-gpu/
~/.agents/skills/remote-gpu/
~/.claude/skills/remote-gpu/
~/.config/opencode/skills/remote-gpu/
```

Set `$R` to the `scripts/rgpu.py` inside that directory. All commands below use
`python $R ...`; use the absolute Python 3.9+ interpreter available to the agent
when plain `python` is not it.

## First run: pick the host first

```powershell
$R = "<skill-dir>/scripts/rgpu.py"

# 1. See what is already configured; test the chosen host only.
python $R host list
python $R host test <alias>

# 2a. A working host: select it for this project.
python $R use <alias>
python $R setup --host <alias> --remote-root <path> --yes --gitignore

# 2b. No working host: ask for alias/host/port/user, then install a key.
#     Set RGPU_PASSWORD through the agent's private secret input, or run
#     `rgpu host add` in a terminal where it can prompt.
python $R host add --alias <alias> --hostname <host> --port <port> `
  --user <user> --remote-root <path> --accept-new-host-key
python $R host test <alias>
python $R use <alias>
python $R setup --host <alias> --remote-root <path> --yes --gitignore

# 3. Verify the host and scheduler.
python $R status
python $R doctor
python $R ensure
```

- `host add` uses an existing key with `--identity-file`; otherwise it
  generates `~/.ssh/id_ed25519_rgpu_<alias>` and installs it with the password
  from `RGPU_PASSWORD`, or from an interactive prompt when stdin is a TTY.
- Before the password is sent, `rgpu` scans the host key with `ssh-keyscan` and
  prints its SHA256 fingerprint. Pass `--trust-host-key <sha256>` after
  verifying it out-of-band, or `--accept-new-host-key` for explicit TOFU.
- `host add` writes a marked `~/.ssh/config` block (backed up first) by
  default. Use `--no-ssh-config` / `--ssh-mode direct` to avoid editing it.
- Registered hosts live in `~/.config/rgpu/rgpu.json` on Linux/macOS and
  `%APPDATA%\rgpu\rgpu.json` on Windows. Old `~/.config/opencode/rgpu.json`
  files are read automatically for migration.
- `--project` defaults to the current directory; every command accepts it.
- `setup` writes `.rgpu/config.json`. Do not commit it; `--gitignore` adds
  `.rgpu/` to `.gitignore`.

### Remote naming (hard rule)

| Local project root | Remote project folder | Code |
|---|---|---|
| `<local_project_root>` | `<remote_root>/<local_project_name>` | `<remote_root>/<local_project_name>/source/` |

`<remote_root>` is the per-host/per-project root; there is no built-in default.
The project folder name is derived from the project root, not from a
subdirectory and not from a config field.

## Standard workflow

1. **Status / setup**
   - `rgpu status` prints host, remote dir, SSH test and scheduler.
   - `rgpu doctor` reports local tools, remote tools, GPUs, disks and the
     top-level `source/`, `data/`, `logs/` dirs. It does not judge the project
     type.
   - `rgpu preflight` runs the doctor checks and, with `--smoke "cmd"`, launches
     a small job and waits for its exit marker.
2. **Sync code**
   - `rgpu push` (auto transport; see below). Code lands in
     `<remote_root>/<project>/source/`.
   - `rgpu push --dry-run` lists what would be sent.
3. **Probe the environment** (short commands only)
   - `rgpu run "pwd; nvidia-smi --query-gpu=index,memory.free --format=csv,noheader"`
   - `rgpu run "df -h .; df -i ."` (cwd is `source/`)
4. **Dataset download** (on the server, never locally)
   - `rgpu job --name data-<name> --gpu none -- <download command>`
   - Put data under the remote project's `data/` (`HF_HOME`/`TORCH_HOME` there).
   - Monitor with `rgpu logs data-<name> --tail 80`.
5. **Smoke test before the long run**
   - `rgpu preflight --smoke "<tiny command>" --timeout 300`.
   - Or launch a tiny job with `rgpu job --name smoke -- ...`; a job that dies
     within 3 seconds is reported as failed and recorded.
6. **Run the job**
   - `rgpu job --name <name> -- <command>` for a command.
   - `rgpu job --name <name> --script <path>` for a project-written script.
   - `--scheduler tmux|sbatch|k8s` selects the scheduler; `auto` prefers
     `sbatch`, then `tmux`.
   - `--gpu N` (or `0,1`) only sets `CUDA_VISIBLE_DEVICES` for tmux. For
     `sbatch`, it adds `--gres=gpu:<count>`; for `k8s`, it sets
     `nvidia.com/gpu`.
   - `--max-hours N` wraps the command in `timeout` and records
     `__RGP_TIMEOUT__ 124`.
   - `rgpu` writes only `logs/<name>.log` and hidden control files under
     `.rgpu/jobs/`. It does **not** create `runs/`, `metrics.json` or any output
     layout.
7. **Monitor**
   - `rgpu jobs` — scheduler, state, rc, GPU, start time, log path.
   - `rgpu logs <name> --tail 100` — last lines.
   - `rgpu logs <name> --follow --timeout 120` — bounded stream.
   - The log ends with `__RGP_EXIT__ <code>`; that is the authoritative exit code.
   - `rgpu jobs --reconcile` reports tmux sessions that have no local record.
8. **Pull and verify**
   - `rgpu pull logs/<name>.log --yes` — pull the job log.
   - `rgpu pull <project-output-path> --yes` — defaults to
     `.rgpu/artifacts/<basename>/`; use `--into` for another destination.
   - Existing local targets are refused unless `--force`.
   - `rgpu pull <path> --manifest` builds a remote path/size/sha256 manifest,
     pulls, verifies every file, and writes `.rgpu/manifests/<name>.json`.
   - `rgpu verify <path> --local-path <local>` compares a file by size/sha256
     and a directory by file count/bytes. A directory without a local copy is
     reported as `unverifiable` and exits 2.
   - `rgpu verify <path> --manifest <file>` compares the remote tree to a
     manifest.
9. **Stop / attach**
   - `rgpu stop <name> --grace 10` sends Ctrl-C for tmux, waits for the exit
     marker, then kills the session; `sbatch` uses `scancel`; `k8s` deletes the
     Job.
   - `rgpu attach <name>` prints the SSH/kubectl command for the human.

## `run` vs `job`

| Command | Use for | Behavior |
|---|---|---|
| `rgpu run "cmd"` | probes, `ls`, `nvidia-smi`, short Python one-liners | one short SSH call, cwd `source/`; returns output and exit code; `--timeout` default 120s |
| `rgpu job --name x -- <cmd>` | training, dataset download, evaluation, any long task | scheduler-owned; log `logs/x.log`; outputs project-defined |
| `rgpu job --name x --script run.sh` | complex job with its own env/GPU/output setup | runs the project script on the scheduler |

`rgpu` does not create a `runs/` directory, `metrics.json`, `best.pth` or any
other project artifact. Decide the output layout from the project itself.

Commands run in `source/`; `data/` and `logs/` are its siblings. Use `../data`,
`../logs` or absolute paths when a command needs them, or let the project's own
config point at them.

## Schedulers

```powershell
# tmux: a normal Linux box
rgpu job --name exp1 --scheduler tmux --gpu 0 -- "python train.py"

# Slurm: submit a batch script; --partition/--time/--sbatch-arg are optional
rgpu job --name exp1 --scheduler sbatch --partition gpu --time 4:00:00 `
  --gpu 0 -- "python train.py"

# Kubernetes: the PVC must contain the project at --mount-path
rgpu job --name exp1 --scheduler k8s --image <image> --pvc <claim> `
  --mount-path /workspace --namespace default -- "python train.py"
```

- `auto` detects `sbatch` first, then `tmux`. Kubernetes is never auto-selected.
- Slurm and Kubernetes need their own cluster context (`sbatch` on the host,
  `kubectl` locally for `k8s`).
- For Slurm, do not run training on the login node; `rgpu job --scheduler
  sbatch` submits and returns.
- For Kubernetes, `--image` and `--pvc` are required; `rgpu` writes the wrapper
  into the mounted project and creates a `batch/v1` Job.

## GPU and environment

- Inspect the actual host with `nvidia-smi` (see `references/examples.md`).
  `doctor` reports GPUs only when `nvidia-smi` exists; never assume a model,
  a count, or that GPU 0 is free.
- `rgpu job --gpu 0` or `--gpu 0,1` only sets `CUDA_VISIBLE_DEVICES` for tmux.
  Choose based on free memory, or omit `--gpu` and let the project script set
  the vendor runtime.
- There is no persistent shell. Use `env_setup` in `.rgpu/config.json`, or pass
  `--env-setup "source ... && conda activate ..."` to `run`/`job`, or make each
  command self-contained. See `references/examples.md`.
- `CUDA_VISIBLE_DEVICES` is set by `--gpu` or by your script, not globally.

## Files and state

```text
<project>/.rgpu/
├── config.json      # host, remote root, transport, scheduler, env_setup
├── jobs.json        # job registry with provenance
├── lock             # cross-process state lock
├── manifests/       # pull/verify manifests
├── artifacts/       # default pull destination for non-log paths
└── logs/            # local copies of rgpu output
```

```text
<remote_root>/<project>/
├── source/              # synced code; shell/job cwd
├── data/                # datasets, remote-only
├── logs/<job>.log       # stdout/stderr + __RGP_EXIT__
├── .rgpu/jobs/<job>.sh  # hidden job wrapper
├── .rgpu/jobs/<job>.sbatch
└── .rgpu-remote.json
```

`data/`, `logs/`, `.rgpu/`, `.git/`, virtualenvs, caches and secrets are
excluded from `push` by default. Add project-specific output dirs (`outputs/`,
`checkpoints/`, `runs/`, ...) to `.rgpuignore`, especially if you pulled them
locally; otherwise the next `push` sends them back into `source/`.
**There is no prescribed output layout**: create `runs/`, `outputs/`,
`checkpoints/`, `results/`, or anything else the project needs.

`rgpu pull` / `rgpu verify` paths are relative to the **project root**, not
`source/`. Pull `logs/<job>.log`, `source/<file>`, or whatever output path the
job wrote.

## Failure handling

- **SSH auth fails**: run `ssh <alias> true` once locally; check the key and
  `BatchMode`. If passwordless is not configured, use `rgpu host add` with a
  password or a working `--identity-file`.
- **Unknown host key**: verify the printed SHA256 fingerprint, then pass
  `--trust-host-key <sha256>` (or `--accept-new-host-key` for TOFU).
- **Scheduler missing**: `rgpu status`/`doctor` shows `tmux`, `sbatch` and
  `kubectl` availability. Install one, or use `--scheduler k8s` with a local
  kubeconfig.
- **Job dies immediately**: `rgpu logs <name> --tail 80`; the job record is kept
  with status `failed` and its rc.
- **Transport failed**: re-run `rgpu push` (tar overlays; rsync resumes). Check
  `df -h` and `df -i` on the server.
- **Disk is tight**: check `df -h .`, `df -i .`, and `du -sh data/*` before
  downloading; ask before deleting anything.
- **CRLF in `.sh`**: `.sh` authored on Windows may fail on Linux. Add
  `*.sh text eol=lf` to `.gitattributes` or run `sed -i 's/\r$//'` on the
  server.

See `references/troubleshooting.md` for details.

## References

- `references/hosts.md` — host registry, passwordless checks, host-key policy.
- `references/setup.md` — first-run setup, project config, schedulers.
- `references/examples.md` — env activation, GPU choice, job scripts, Slurm,
  Kubernetes, datasets, manifests.
- `references/execution.md` — short-SSH execution model and scheduler adapters.
- `references/training.md` — long jobs, max-hours, graceful stop, logs.
- `references/datasets.md` — download patterns and disk hygiene.
- `references/troubleshooting.md` — common errors and fixes.
- `references/platforms.md` — rented-GPU survival matrix and stop/destroy verbs.
- `evals/cases.md` — scenarios for checking the skill after edits.
