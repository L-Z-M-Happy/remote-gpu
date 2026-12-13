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

`examples/` contains reference scripts, not a fixed workflow. Generate the
launcher and status commands that fit the project; when you do, keep the job
metadata contract and the safety rules below. The examples are useful as
patterns:

- `examples/pick_gpu.sh` — print the GPU with the most free memory.
- `examples/launch_job.sh` — pick a GPU, start `setsid nohup`, write `.rgpu/jobs/<job>.json`.
- `examples/job_status.sh` — show status/logs, or stop a job.
- `examples/run_exp.sh` — project-side experiment template.

`launch_job.sh` refuses a name whose recorded job is still running, checks that
the script exists, and verifies the process is alive after 1 second.
`job_status.sh --stop` checks that the PID still matches the recorded script and
stops the process group; use `--force` only when you are sure.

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
9. **Never assume a Python environment.** If the user did not name one, list
   the conda environments (or ask about installing Miniconda) and let the user
   choose. Do not default to `base` or `myenv`.
10. **If the server cannot download, fetch locally and upload to `data/`.**
    Do not keep retrying blocked mirrors. Run the download and upload in the
    background; do not hold the session watching it.

## Paths

- **Local project root:** the current working directory by default, or
  `--project <path>`. There is no fixed `D:\work\...` requirement. If the
  conversation directory is not the project, ask which folder is the project
  root and pass `--project`.
- **Remote root:** chosen by the user with `--remote-root <path>` or
  `"remote_root"` in `.rgpu/config.json`. There is no default remote path.
- **Remote project folder:** `<remote_root>/<local_project_name>/`, where
  `<local_project_name>` is the folder name of the local project root.
- **Project name:** the folder name of the local project root. There is no
  separate project-name setting: if the current directory is `myproj`, the
  remote folder is `<remote_root>/myproj/`. To use another name, rename the
  local folder or point `--project` at it.

`gpu2`, `/data/work`, `D:\work\...`, and `/root/lzm_workspace/...` in examples
are placeholders; replace them with the user's host and paths.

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

`source/` is an exact mirror of the local project. Anything created there that
does not exist locally is deleted by the next sync. Write generated artifacts
outside `source/` (for example `../outputs` or `../checkpoints`) or list them
in `.rgpuignore`.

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

### Job metadata

Every job writes one JSON object to `.rgpu/jobs/<job>.json`. Generated
launchers and the examples use the same fields:

```json
{
  "job": "exp1",
  "pid": 12345,
  "pgid": 12345,
  "process_group": true,
  "script": "run_exp.sh",
  "log": "logs/exp1/train.log",
  "gpu": "3",
  "started_at": "2026-12-13T20:41:31+08:00"
}
```

- `pid` and `pgid` are integers; `pgid` is the process group id.
- `process_group` is `true` only when the job was started with `setsid`.
- `script` is the path given to the launcher; relative paths resolve under
  `source/`. `log` follows the same rule: relative to the project root,
  absolute stays absolute.
- `gpu` may be `null` when no card was selected.

Read the JSON with `cat` and parse it; do not grep for `"pid"`, because
`json.dumps` may insert a space after the colon.

## 1. First-time setup

### 1.1 Test passwordless SSH

Accept the host key once interactively; `BatchMode` cannot answer the prompt:

```bash
ssh <alias> true
```

Then test passwordless login:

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

`gpu2` and `/data/work` are examples. Use the user's SSH alias and the remote
root the user chooses. This file is read by `scripts/sync.py`; command-line
flags override it.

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
- never touches project-level `data/`, `logs/`, `outputs/` or other
  directories outside `source/`.

Default excludes:

```text
.git/       # any depth
/.rgpu/     # project root only
/data/      # project root only
/logs/      # project root only
```

Pattern rules:

- a leading `/` anchors the pattern to the project root;
- a trailing `/` matches a directory and everything under it;
- `*` stays inside one path segment; `**` matches any number of segments;
- without `/`, a pattern matches a file or directory name at any depth.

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

Anything inside `source/` is part of the mirror. If a script writes results to
`source/outputs/`, the next sync deletes them. Put results in `../outputs` or
add the path to `.rgpuignore`.

### Windows

`scripts/sync.py` uses Windows' built-in `tar`; no `rsync` or WSL required.

If you prefer WSL, this is an approximation (empty directories and symlinks
behave differently, and it does not write the marker):

```bash
rsync -az --delete \
  --exclude '.git/' --exclude '/.rgpu/' --exclude '/data/' --exclude '/logs/' \
  --exclude '__pycache__/' --exclude '*.pyc' \
  --exclude '.pytest_cache/' --exclude '.mypy_cache/' --exclude '.ipynb_checkpoints/' \
  --exclude '.venv/' --exclude 'venv/' \
  --exclude '.env' --exclude '.env.*' --exclude '*.pem' --exclude '*.key' \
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

## 4. Choose the Python environment

Do not assume a Python environment. The experiment script must use the one the
user chose.

- If the user named an environment in the conversation (conda env, venv, uv,
  docker image), use it.
- If the project has `environment.yml`, `requirements.txt`, `pyproject.toml`,
  or `uv.lock`, offer to create the environment from that file.
- If not, inspect the server and ask before launching:
  - if `conda` exists, list the environments and show them:
    ```bash
    ssh <alias> "command -v conda && conda env list"
    ```
    If `command -v conda` is empty, also check `$HOME/miniconda3/bin/conda`
    and `$HOME/anaconda3/bin/conda` before concluding conda is missing.
    Ask which environment to use, or whether to create a new one.
  - if `conda` is missing, tell the user and ask whether to install Miniconda.
    After confirmation, install it under a user-writable path:
    ```bash
    ssh <alias> 'set -e; \
      curl -fsSL https://repo.anaconda.com/miniconda/Miniconda3-latest-Linux-x86_64.sh \
        -o /tmp/miniconda.sh; \
      bash /tmp/miniconda.sh -b -p "$HOME/miniconda3"; \
      "$HOME/miniconda3/bin/conda" --version'
    ```
    Use `Miniconda3-latest-Linux-aarch64.sh` on aarch64. If `curl` is missing,
    use `wget -O /tmp/miniconda.sh <url>`. Do not install into a shared system
    path without permission.
- Never default to `base`, `myenv`, or `/opt/conda`. Those are examples, not
  assumptions.
- Put the chosen activation in the experiment script, not in this skill.

Any of these is fine, as long as the script resolves the chosen interpreter:

```bash
# conda
source "$HOME/miniconda3/etc/profile.d/conda.sh"
conda activate <env>

# venv
source <venv>/bin/activate

# direct interpreter
<venv>/bin/python train.py --config configs/exp1.yaml
```

## 5. Run an experiment in the background

Put the exact command in a project script, for example `run_exp.sh`:

```bash
#!/usr/bin/env bash
set -euo pipefail

# CUDA_VISIBLE_DEVICES is set by the launcher; do not hardcode it here.
echo "START $(date -Is) GPU=${CUDA_VISIBLE_DEVICES:-none}"
nvidia-smi --query-gpu=index,memory.free --format=csv,noheader,nounits || true

# The launcher can export PYTHON (--python), or set it here after asking
# which environment to use (section 4). Do not default to base/myenv.
PYTHON="${PYTHON:?set PYTHON to the chosen interpreter}"

"$PYTHON" train.py --config configs/exp1.yaml
```

Sync it, then launch on the server. The launcher must:

1. `cd` into `source/`;
2. check that the script exists;
3. start it with `setsid nohup`, so it gets its own process group;
4. write `.rgpu/jobs/<job>.json` using the schema above.

The core command:

```bash
cd <remote_root>/<project>/source
mkdir -p ../logs/exp1
CUDA_VISIBLE_DEVICES=<index> setsid nohup bash run_exp.sh \
  > ../logs/exp1/train.log 2>&1 < /dev/null &
pid=$!
# with setsid the pgid normally equals pid; confirm it:
ps -o pgid= -p "$pid"
```

The log path is chosen by the project. It can be `logs/exp1/train.log`,
`logs/2026-12-13/exp1.log`, or anything else; record it in the metadata.

Do not try to quote a complex command inline; generate a launcher script.

Or use the example helper (it reads `.rgpu/config.json` when `--host/--root`
are omitted, exports `--python` as `PYTHON`, refuses a duplicate live job, and
checks that the process is still alive after 1 second):

```bash
bash "$SKILL_DIR/examples/launch_job.sh" --name exp1 --script run_exp.sh \
  --python <absolute-python-path>
```

## 6. Check status and outputs

Read the job metadata first:

```bash
ssh <alias> "cat <remote_root>/<project>/.rgpu/jobs/exp1.json"
```

Or use the example helper:

```bash
bash "$SKILL_DIR/examples/job_status.sh" --name exp1
```

Read `pid` from the JSON, then check it:

```bash
ssh <alias> "ps -p <pid> -o pid,etime,cmd || echo not-running"
```

Do not parse the JSON with `grep`; `json.dumps` may insert a space after the
colon, so `"pid":123` and `"pid": 123` are both possible.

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

## 7. Stop a job

Read `pid`, `pgid`, `process_group` and `script` from the metadata first.
Confirm the PID is still the job:

```bash
ssh <alias> "ps -p <pid> -o args="
```

If it matches the recorded script, stop the whole group:

```bash
ssh <alias> "kill -TERM -<pgid>"
# after a grace period, if the group is still alive:
ssh <alias> "kill -KILL -<pgid>"
```

If `process_group` is false, signal the children first, then the parent:

```bash
ssh <alias> "pkill -TERM -P <pid>; kill -TERM <pid>"
```

Verify with `ps -p <pid>` and `nvidia-smi`. If the leader is gone but
`process_group` is true, inspect the group with
`ps -o pid,ppid,pgid,args -g <pgid>` before declaring it stopped. A job launched
without `setsid` has no group to clean up, so grandchildren may survive; prefer
`setsid`. `job_status.sh` waits `RGPU_STOP_GRACE` seconds (default 2) before
sending KILL. Ask before killing anything that is not yours.

Or use the example helper:

```bash
bash "$SKILL_DIR/examples/job_status.sh" --name exp1 --stop
```

`job_status.sh --stop` verifies the PID still matches the recorded script and
stops the process group. Pass `--force` only after confirming the PID is yours.

## 8. Pull results

Only pull what you need:

```bash
rsync -az <alias>:<remote_root>/<project>/outputs/exp1/ ./outputs/exp1/
```

or:

```bash
scp <alias>:<remote_root>/<project>/outputs/exp1/metrics.json ./outputs/exp1/
```

Do not pull datasets or checkpoints unless the user asks.

## 9. Datasets

`data/` is remote-only. Check disk first:

```bash
ssh <alias> "df -h <remote_root>; df -i <remote_root>"
```

### Download on the server (preferred)

Use a background job; do not hold the SSH session open:

```bash
ssh <alias> 'cd <remote_root>/<project>/source && \
  mkdir -p ../logs/data-<name> && \
  setsid nohup bash -c "export HF_HOME=\$PWD/../data/.hf && \
  hf download <repo> --local-dir ../data/<name>" \
  > ../logs/data-<name>/download.log 2>&1 < /dev/null & \
  pid=$!; \
  pgid=$(ps -o pgid= -p "$pid" | tr -d " "); \
  printf "{\"job\":\"data-<name>\",\"pid\":%s,\"pgid\":%s,\"process_group\":true,\"script\":\"\",\"log\":\"logs/data-<name>/download.log\"}\n" \
    "$pid" "${pgid:-$pid}" > ../.rgpu/jobs/data-<name>.json'
```

`script` is empty for an inline command; `job_status.sh --stop` will require
`--force`. Add the other metadata fields if you want full management. If
`setsid` is missing, use `nohup` and set `process_group` to `false`.

Do not poll this job either; report the job name and log path, then return.

If the first source fails with DNS, timeout, 403, or a broken mirror, try at
most one alternative source. Do not keep retrying the same host.

### If the server cannot download

Some servers have no outbound network or broken mirrors. Fall back to
downloading on the local machine and uploading to `data/`.

Ask the user first if the dataset is large, licensed, or may not fit on the
local disk. Then run the whole fetch-and-upload in the background; do not hold
the AI session open to watch it.

1. Download into a local cache outside `source/`. `.rgpu/` is already excluded
   from sync, so `.rgpu/cache/` is safe:

   ```bash
   mkdir -p .rgpu/cache/<name>
   nohup bash -c '
     set -euo pipefail
     cd .rgpu/cache/<name>
     <download command>
   ' > .rgpu/cache/<name>.log 2>&1 &
   echo $!
   ```

   If the download command is complex, write a small `fetch_data.sh` and run
   that in the background instead of inlining it.

2. Upload in the same script, or as a second background job:

   ```bash
   nohup bash -c '
     set -euo pipefail
     rsync -avP .rgpu/cache/<name>/ \
       <alias>:<remote_root>/<project>/data/<name>/
   ' > .rgpu/cache/<name>-upload.log 2>&1 &
   echo $!
   ```

   Without `rsync` (for example Windows without WSL), use `scp -r` or tar over
   SSH:

   ```bash
   tar -C .rgpu/cache/<name> -czf - . | \
     ssh <alias> "mkdir -p <remote_root>/<project>/data/<name> && \
       tar -xzf - -C <remote_root>/<project>/data/<name>"
   ```

   On Windows without Git Bash/WSL, use PowerShell `Start-Process` with
   `-RedirectStandardOutput` and `-RedirectStandardError`, or run the same
   commands inside WSL.

3. Report the local PID and log path, then return control. Do not poll.

   Check later only when the user asks or when the data is needed:

   ```bash
   ps -p <local-pid> -o pid,etime,cmd || echo local-done
   tail -n 50 .rgpu/cache/<name>.log
   ssh <alias> "du -sh <remote_root>/<project>/data/<name>; \
     ls -lh <remote_root>/<project>/data/<name> | head"
   ```

   Verify before deleting the local cache:

   ```bash
   sha256sum .rgpu/cache/<name>/<file>
   ssh <alias> "sha256sum <remote_root>/<project>/data/<name>/<file>"
   ```

   On macOS use `shasum -a 256`. Keep the local cache until the remote copy is
   verified; remove it only with the user's agreement.

Never upload datasets into `source/`; they belong in `data/`. Keep tokens in
the environment or the tool's credential store, never in the command line or a
log.

## 10. Troubleshooting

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

## 11. Safety rules

- Never sync `data/` or `logs/`.
- Run `python "$SKILL_DIR/scripts/sync.py" --dry-run` before the first
  deletion-enabled sync.
- Do not sync while a job is running; `source/` is replaced under it.
- Treat `.rgpu/config.json` as untrusted input. A `host` starting with `-` is
  an SSH option injection; validate it before use.
- Never delete a remote non-empty directory without confirmation.
- Never put passwords or tokens in a command or a log.
- The server is shared unless the user says otherwise; do not kill other users'
  processes.
- Use `nohup` for long jobs; do not hold an SSH session open for training.

