---
name: remote-gpu
description: "Run GPU experiments on a remote Linux server from a local project. Sync code with a small tar-over-SSH helper that propagates local deletions, run long jobs with nohup, and inspect logs, processes and GPU state over SSH. Use for 远程训练, 服务器跑实验, GPU, 后台任务, 源码同步."
---

# Remote GPU experiments

## When to use

- The user wants to run a GPU experiment on a remote Linux server.
- The code stays local; the server only runs it.
- The server already has SSH access, or the user can provide host/port/user/password.

Do not use this for local-only work, cloud provisioning, or multi-node orchestration.

## Locating the sync helper

Set `SKILL_DIR` to the directory containing this `SKILL.md`. Examples below use:

```bash
python "$SKILL_DIR/scripts/sync.py"
```

If the skill was copied into the project, `scripts/sync.py` is also valid.

## Optional helper examples

`examples/` contains small reference scripts. They are optional; use them from
bash/WSL/Git Bash, or read them as patterns:

- `examples/pick_gpu.sh` — print the GPU with the most free memory.
- `examples/launch_job.sh` — pick a GPU, start `nohup`, write `.rgpu/jobs/<job>.json`.
- `examples/job_status.sh` — show status/logs, or stop a job.
- `examples/run_exp.sh` — project-side experiment template.

`launch_job.sh` checks that the script exists and that the process is still
alive after 1 second. `job_status.sh --stop` checks that the PID still matches
the recorded script and stops the process group; use `--force` only when you
are sure.

`scripts/sync.py` remains the only required script.

## Hard rules

1. **Local code is the source of truth.** Edit locally, then sync.
2. **`data/` and `logs/` stay on the server.** Never sync them.
3. **One local project root ↔ one remote folder.**
   The remote folder name is exactly the local project folder name.
4. **There is no persistent shell.** Every command is self-contained.
5. **Long work runs with `nohup`.** Do not hold the SSH connection open.
6. **Default GPU: the card with the most free memory.**
   If the user names a GPU, use that index and do not override it.
   If `nvidia-smi` is unavailable, run without `CUDA_VISIBLE_DEVICES`.
7. **Ask before destructive actions:** deleting remote files, overwriting a
   non-empty directory, or stopping a job.
8. **Never ask for a password in chat.** Use the agent's private secret input,
   or run the command in a terminal and let it prompt.

## Remote layout

These top-level entries are fixed:

```text
<remote_root>/<local_project_name>/
├── source/              # code, sync target
├── data/                # datasets, never synced
├── logs/                # log tree, never synced
├── .rgpu/jobs/          # job metadata (PID, log path, GPU)
└── .rgpu-remote.json    # project marker
```

Everything else is project-defined. Do not assume `outputs/`, `checkpoints/`,
`runs/` or any other directory exists; the project decides.

`logs/` is a tree, not a single file. Any layout is fine:

```text
logs/
├── exp1/
│   ├── train.log
│   └── eval.log
├── exp2/2026-12-13/run.log
└── data-download.log
```

Record the chosen log path in `.rgpu/jobs/<job>.json`; do not assume
`logs/<job>.log`.

## 1. First-time setup

### 1.1 Test passwordless SSH

```bash
ssh -o BatchMode=yes <alias> true
```

If this succeeds, skip to 1.3.

### 1.2 Configure passwordless SSH

Ask the user for:

- alias (for example `gpu2`)
- hostname or IP
- port (default 22)
- username
- remote root (for example `/data/work`)

If the user does not know the password, ask them to enter it through the
agent's private secret input. Never put it in the chat.

Generate a key (Linux/macOS/WSL):

```bash
ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519_rgpu -N ""
ssh-copy-id -i ~/.ssh/id_ed25519_rgpu.pub -p <port> <user>@<host>
```

Windows PowerShell (no `ssh-copy-id`):

```powershell
ssh-keygen -t ed25519 -f $env:USERPROFILE\.ssh\id_ed25519_rgpu -N '""'
type $env:USERPROFILE\.ssh\id_ed25519_rgpu.pub | ssh -p <port> <user>@<host> `
  "mkdir -p ~/.ssh && chmod 700 ~/.ssh && cat >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys"
```

Add a block to `~/.ssh/config`:

```text
Host <alias>
  HostName <host>
  Port <port>
  User <user>
  IdentityFile ~/.ssh/id_ed25519_rgpu
  ServerAliveInterval 30
```

Test:

```bash
ssh -o BatchMode=yes <alias> true
```

If the host key prompt appears, verify the fingerprint with the user before
accepting it.

### 1.3 Write project config (optional but recommended)

Create `.rgpu/config.json` (create the directory first):

```bash
mkdir -p .rgpu
cat > .rgpu/config.json <<'EOF'
{
  "host": "gpu2",
  "remote_root": "/data/work"
}
EOF
```

This is read by `scripts/sync.py`; command-line flags override it.

## 2. Sync code

The skill includes one script, `scripts/sync.py`. It only syncs local code into
remote `source/` and propagates local deletions. Run it from the project root,
or pass `--project <project-root>`.

Preview:

```bash
python "$SKILL_DIR/scripts/sync.py" --dry-run
```

Real sync:

```bash
python "$SKILL_DIR/scripts/sync.py"
```

or with explicit values:

```bash
python "$SKILL_DIR/scripts/sync.py" --host gpu2 --remote-root /data/work
```

What it does:

- creates `source/`, `data/`, `logs/`, `.rgpu/jobs/` and the marker if missing;
- uploads non-excluded files with `tar` over SSH (works on Windows/Linux);
- deletes files under `source/` that no longer exist locally;
- never touches `data/`, `logs/`, `outputs/` or other project directories.

Default excludes are root-anchored:

```text
/.git/
/.rgpu/
/data/
/logs/
```

Caches and secrets are also excluded (`__pycache__/`, `.venv/`, `.env*`,
`*.pem`, `*.key`). Add project-specific patterns to `.rgpuignore`:

```text
outputs/
checkpoints/
runs/
wandb/
*.pt
*.pth
```

If the remote directory is non-empty and has no marker, the script refuses.
Use `--adopt` only after confirming it is yours. If the marker belongs to
another local path, move the project or pass `--adopt`.

### Windows

`scripts/sync.py` uses Windows' built-in `tar`; no `rsync` or WSL required.

If you prefer WSL, the equivalent command is:

```bash
rsync -az --delete \
  --exclude '/.git/' --exclude '/.rgpu/' --exclude '/data/' --exclude '/logs/' \
  ./ <alias>:<remote_root>/<project>/source/
```

### Optional automatic sync

`sync.py` is on-demand. If the user wants continuous sync, run a loop in a
separate terminal:

```bash
while true; do python "$SKILL_DIR/scripts/sync.py"; sleep 2; done
```

Do not run this loop as a background daemon inside the agent.

## 3. Choose a GPU

If the user named a GPU, use that index. Otherwise, before every launch:

```bash
ssh <alias> "nvidia-smi --query-gpu=index,memory.total,memory.free,utilization.gpu --format=csv,noheader,nounits"
```

Choose the row with the largest `memory.free`. If two cards tie, use the lower
index.

One-liner:

```bash
GPU=$(ssh <alias> "nvidia-smi --query-gpu=index,memory.free \
  --format=csv,noheader,nounits | sort -t, -k2 -nr | head -n1 \
  | cut -d, -f1 | tr -d ' '")
```

If the largest free memory is below the project's estimated requirement, tell
the user before launching. If `nvidia-smi` is missing, skip the selection and
run without `CUDA_VISIBLE_DEVICES`.

Or use the example helper:

```bash
bash "$SKILL_DIR/examples/pick_gpu.sh" --host <alias>
```

## 4. Run an experiment in the background

Put the exact command in a project script, for example `run_exp.sh`:

```bash
#!/usr/bin/env bash
set -uo pipefail

# CUDA_VISIBLE_DEVICES is set by the launcher; do not hardcode it here.
echo "START $(date -Is) GPU=${CUDA_VISIBLE_DEVICES:-none}"
nvidia-smi --query-gpu=index,memory.free --format=csv,noheader,nounits

source /opt/conda/etc/profile.d/conda.sh
conda activate <env>

python train.py --config configs/exp1.yaml
```

Sync it, then launch:

```bash
ssh <alias> 'cd <remote_root>/<project>/source && \
  mkdir -p ../logs/exp1 && \
  CUDA_VISIBLE_DEVICES=<index> nohup bash run_exp.sh \
  > ../logs/exp1/train.log 2>&1 & \
  pid=$!; \
  printf "{\"job\":\"exp1\",\"pid\":%s,\"log\":\"logs/exp1/train.log\",\"gpu\":\"<index>\",\"started_at\":\"%s\"}\n" \
    "$pid" "$(date -Is)" > ../.rgpu/jobs/exp1.json'
```

The log path is chosen by the project. It can be `logs/exp1/train.log`,
`logs/2026-12-13/exp1.log`, or anything else. The metadata JSON records it.

Do not try to quote a complex command inline; write a script.

Or use the example helper (it reads `.rgpu/config.json` when `--host/--root`
are omitted):

```bash
bash "$SKILL_DIR/examples/launch_job.sh" --name exp1 --script run_exp.sh
```

## 5. Check status and outputs

Read the job metadata first:

```bash
ssh <alias> "cat <remote_root>/<project>/.rgpu/jobs/exp1.json"
```

Or use the example helper:

```bash
bash "$SKILL_DIR/examples/job_status.sh" --name exp1
```

Is the process alive?

```bash
ssh <alias> 'cd <remote_root>/<project>; \
  pid=$(grep -o "\"pid\":[0-9]*" .rgpu/jobs/exp1.json | cut -d: -f2); \
  ps -p "$pid" -o pid,etime,cmd || echo not-running'
```

If `ps` prints no process, the job finished or died. Read the recorded log:

```bash
ssh <alias> "tail -n 100 <remote_root>/<project>/logs/exp1/train.log"
```

Search for failures:

```bash
ssh <alias> "grep -nE 'Traceback|Error|Killed|OOM' <remote_root>/<project>/logs/exp1/train.log | tail -n 20"
```

GPU state:

```bash
ssh <alias> "nvidia-smi"
```

Outputs: the project decides the layout. Inspect it, do not assume:

```bash
ssh <alias> "ls -lh <remote_root>/<project>"
ssh <alias> "ls -lh <remote_root>/<project>/outputs"
ssh <alias> "tail -n 20 <remote_root>/<project>/outputs/exp1/metrics.json"
```

## 6. Stop a job

```bash
ssh <alias> 'cd <remote_root>/<project>; \
  pid=$(grep -o "\"pid\":[0-9]*" .rgpu/jobs/exp1.json | cut -d: -f2); \
  kill "$pid"'
```

Verify:

```bash
ssh <alias> 'cd <remote_root>/<project>; \
  pid=$(grep -o "\"pid\":[0-9]*" .rgpu/jobs/exp1.json | cut -d: -f2); \
  ps -p "$pid" -o pid,cmd || echo stopped'
```

If child processes remain, use `pkill -P <pid>` or kill the process group;
ask before killing anything that is not yours.

Or use the example helper:

```bash
bash "$SKILL_DIR/examples/job_status.sh" --name exp1 --stop
```

`job_status.sh --stop` verifies the PID still matches the recorded script and
stops the process group. Pass `--force` only after confirming the PID is yours.

## 7. Pull results

Only pull what you need:

```bash
rsync -az <alias>:<remote_root>/<project>/outputs/exp1/ ./outputs/exp1/
```

or:

```bash
scp <alias>:<remote_root>/<project>/outputs/exp1/metrics.json ./outputs/exp1/
```

Do not pull datasets or checkpoints unless the user asks.

## 8. Datasets

`data/` is remote-only. Download on the server, for example:

```bash
ssh <alias> 'cd <remote_root>/<project>/source && \
  mkdir -p ../logs/data-<name> && \
  nohup bash -c "export HF_HOME=\$PWD/../data/.hf && \
  hf download <repo> --local-dir ../data/<name>" \
  > ../logs/data-<name>/download.log 2>&1 & \
  pid=$!; \
  printf "{\"job\":\"data-<name>\",\"pid\":%s,\"log\":\"logs/data-<name>/download.log\"}\n" \
    "$pid" > ../.rgpu/jobs/data-<name>.json'
```

Check disk first:

```bash
ssh <alias> "df -h <remote_root>; df -i <remote_root>"
```

## 9. Troubleshooting

| Symptom | Fix |
|---|---|
| `Permission denied (publickey)` | Check `~/.ssh/config`, key path, and `ssh -o BatchMode=yes <alias> true`. |
| `Host key verification failed` | Verify the fingerprint with the user, then accept it. |
| `sync.py` cannot create directories | Check SSH access and `remote_root` permissions. |
| Remote folder has no marker but is not empty | Confirm it is yours, then use `--adopt`. |
| `nohup` process exits immediately | Read the log; usually activation, path, or import error. |
| `ps` shows no process | The job finished or died; read the log. |
| GPU OOM | Check `nvidia-smi`; choose a free card; reduce batch size. |
| Disk full | `df -h`, `df -i`; ask before deleting anything. |
| `CUDA_VISIBLE_DEVICES` ignored | Check whether the command or framework overrides it. |
| Job still running but no output | Check `ps`, log mtime, and GPU utilization. |

## 10. Safety rules

- Never sync `data/` or `logs/`.
- Run `python "$SKILL_DIR/scripts/sync.py" --dry-run` before the first `--delete` sync.
- Never delete a remote non-empty directory without confirmation.
- Never put passwords or tokens in a command or a log.
- The server is shared unless the user says otherwise; do not kill other users'
  processes.
- Use `nohup` for long jobs; do not hold an SSH session open for training.

