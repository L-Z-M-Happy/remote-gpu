---
name: remote-gpu
description: "Keep code local while running GPU training and large dataset downloads on a remote Linux server. Connects to the host chosen by the user (passwordless if available; otherwise asks for host/port/user and installs a key from a password). Creates a same-named workdir under the configured remote root, syncs code only (rsync on Linux/macOS, tar over ssh on Windows), keeps one persistent SSH session with keep-alive and auto-reconnect, launches durable tmux jobs, and pulls back logs and artifacts. Use for 远程训练, 服务器 GPU, 数据集下载, SSH 保活, 持续交互, 多服务器."
---

# Remote GPU (rgpu)

## Use this skill when

- The task needs a GPU or a large dataset download, and the work should run on a
  remote Linux server while the code stays local.
- The user asks to run training on a configured host, inspect GPU memory,
  download a dataset on the server, monitor a run, or pull results back.
- The user says: 远程训练, 服务器跑, 租的卡, GPU, GPU 型号, 数据集下载,
  SSH 保活, 持续交互, 断点续训.

Do **not** use it for local-only work, or for a one-off `ssh host "command"`
where no project directory or durable job is involved.

## Hard rules

1. **Local code is the source of truth.** Edit locally, then `push`. Do not
   hand-edit code on the server; if you must, copy the change back immediately.
2. **Datasets and checkpoints stay on the server.** Never download a dataset
   locally or upload one from local. Never pull a checkpoint without asking.
3. **One local project root ↔ one remote project folder.** The remote folder
   name is exactly the local project root folder name, under `<remote_root>`;
   it cannot be overridden. If the folder is missing, every command that
   executes or transfers creates it with `source/`, `data/`, `logs/` and
   `.rgpu-remote.json`. Code is copied into `source/`; the shell and jobs run
   there. `data/` (datasets) and `logs/` (logs) are siblings of `source/`.
   **Do not assume more than this top-level contract**: checkpoints, metrics,
   result dirs, and subdirectories inside `data/`/`logs/` are the project's and
   the agent's choice. Reuse the project folder only if the marker points to
   the same local root. If it is non-empty without a marker, or the marker
   points to another local project, stop and ask; never merge or overwrite.
   Read-only `doctor`/`status`/`jobs` do not create anything.
4. **All remote commands go through `rgpu`.** Do not issue repeated one-off
   `ssh host "..."` calls for interactive work; that loses `cd`, exports and the
   project environment. Use `rgpu run` for short probes and `rgpu job` for long
   work.
5. **Long work must be detached.** Anything over ~2 minutes (training, dataset
   download, evaluation sweep) must run as `rgpu job` under tmux with a log
   file. The persistent shell is for control, not for hosting the job.
6. **Confirm before destructive or expensive actions:** `stop`, `pull` above the
   configured size limit, `push --prune`, deleting remote files, or launching a
   multi-GPU job. Pass `--yes` only after the user agrees.
7. **No secrets in commands.** Put dataset/tracker API tokens in a server-side
   file with `chmod 600` (or the platform's credential store). `rgpu run` logs
   commands.
8. **First use needs confirmation.** Do not upload a project or start a job
   until the user has agreed on the host and project. Check `rgpu status` first.
9. **The host is chosen by the user; never assume one.** Use `rgpu host list`
   and `rgpu host test <alias>`. If passwordless SSH works, use it. If not, ask
   for alias/hostname/port/user (never the password in chat), then run
   `rgpu host add` with `RGPU_PASSWORD`, or let it prompt in a terminal. It
   generates a key and installs it. Registered hosts are user data, not
   defaults.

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
  --user <user> --remote-root <path>
python $R host test <alias>
python $R use <alias>
python $R setup --host <alias> --remote-root <path> --yes --gitignore

# 3. Verify and open the persistent session.
python $R doctor
python $R ensure
python $R open
```

- `host add` uses an existing key with `--identity-file`; otherwise it
  generates `~/.ssh/id_ed25519_rgpu_<alias>` and installs it with the password
  from `RGPU_PASSWORD`, or from an interactive prompt when stdin is a TTY.
- `host add` writes a marked `~/.ssh/config` block (backed up first) by
  default. Use `--no-ssh-config` / `--ssh-mode direct` to avoid editing it.
- Registered hosts live in `~/.config/rgpu/rgpu.json` on Linux/macOS and
  `%APPDATA%\rgpu\rgpu.json` on Windows. Old `~/.config/opencode/rgpu.json`
  files are read automatically for migration.
- `--project` defaults to the current directory; every command accepts it. If
  the shell is not at the project root, pass `--project <project-root>`: the
  remote folder name is that root's basename.
- `setup` writes `.rgpu/config.json`. Do not commit it; `--gitignore` adds
  `.rgpu/` to `.gitignore`.
- Environment activation is project-defined. Put `conda activate`, `uv sync`,
  `source .venv/bin/activate` in the job command/script, or run it once in the
  persistent shell. See `references/examples.md`.
- To install the skill for every project, put this directory in
  `~/.agents/skills/` (Codex, Cursor, Gemini, OpenCode) and/or
  `~/.claude/skills/` (Claude Code). Each project still needs its own `.rgpu/`
  state. The repository's `install.py` automates this.

### Remote naming (hard rule)

| Local project root | Remote project folder | Code |
|---|---|---|
| `<local_project_root>` | `<remote_root>/<local_project_name>` | `<remote_root>/<local_project_name>/source/` |

`<remote_root>` is the per-host/per-project root; there is no built-in default.
The project folder name is derived from the project root, not from a
subdirectory and not from a config field. If a same-name folder already belongs
to another local path, stop and resolve the collision; do not reuse it
silently.

## Standard workflow

1. **Status / setup**
   - `rgpu status`; if no host is selected, run the first-run block above.
   - `rgpu doctor` reports the host, tools, disks, GPUs and the top-level
     `source/`, `data/`, `logs/` dirs. It does not judge the project type; run
     project-specific checks yourself (imports, CUDA, data paths, etc.).
2. **Sync code**
   - `rgpu push` (auto transport; see below). Code lands in
     `<remote_root>/<project>/source/`.
   - Check the output: `transport: ...` and exit code 0.
3. **Probe the environment** (short commands only)
   - `rgpu run "pwd; nvidia-smi --query-gpu=index,memory.free --format=csv,noheader"` (NVIDIA hosts)
   - `rgpu run "df -h .; df -i ."` (cwd is `source/`)
4. **Dataset download** (on the server, never locally)
   - `rgpu job --name data-<name> --gpu none -- <download command>`
   - Put data under the remote project's `data/` (`HF_HOME`/`TORCH_HOME` there).
   - Monitor with `rgpu logs data-<name> --tail 80`.
   - Check the tools on the host (`rgpu run "command -v git curl wget hf"`);
     install only after asking the user.
5. **Smoke test before the long run**
   - Run the exact launch command with a tiny config via
     `rgpu job --name smoke -- ...`.
   - Read the log; a job that dies within 3 seconds is reported as failed.
6. **Run the job/training**
   - `rgpu job --name <name> -- <command>` for a command.
   - `rgpu job --name <name> --script <path>` for a project-written script.
   - `--gpu N` (or `0,1`) only sets `CUDA_VISIBLE_DEVICES`; it does not choose
     a card. Inspect `nvidia-smi` yourself (see `references/examples.md`).
   - `rgpu` writes only `logs/<name>.log` and a hidden wrapper under
     `.rgpu/jobs/<name>.sh`. It does **not** create `runs/`, `metrics.json` or
     any output layout. The command/script decides where to write checkpoints,
     metrics, images or other artifacts.
   - A job name that is still running is refused. Use a new name or stop it
     first.
7. **Monitor**
   - `rgpu jobs` — state, GPU, start time, log path.
   - `rgpu logs <name> --tail 100` — last lines.
   - `rgpu logs <name> --follow --timeout 120` — stream for up to 2 minutes.
   - The log ends with `__RGP_EXIT__ <code>`; that is the authoritative exit code.
8. **Pull and verify**
   - `rgpu pull logs/<name>.log --yes` — pull the job log.
   - `rgpu pull <project-output-path> --yes` — checkpoints, metrics, images,
     etc., wherever the job wrote them.
   - `rgpu verify <path>` — size + sha256. For a real PyTorch load test, run it
     as a project-specific command; see `references/examples.md`.
9. **Close**
   - `rgpu close` stops the control connection; tmux jobs keep running.
   - `rgpu attach <name>` prints the SSH command for the human to attach.

## `run` vs `job`

| Command | Use for | Behavior |
|---|---|---|
| `rgpu run "cmd"` | probes, `ls`, `nvidia-smi`, short Python one-liners | same persistent bash, cwd `source/`; returns output and exit code; `--timeout` default 120s |
| `rgpu job --name x -- <cmd>` | dataset download, evaluation, rendering, training, any long task | detached tmux, cwd `source/`; optional `--gpu` pin; log `logs/x.log`; outputs project-defined |
| `rgpu job --name x --script run.sh` | complex job with its own env/GPU/output setup | runs the project script in tmux; log `logs/x.log` |

`rgpu` does not create a `runs/` directory, `metrics.json`, `best.pth` or any
other project artifact. Decide the output layout from the project itself.

Commands run in `source/`; `data/` and `logs/` are its siblings. Use `../data`,
`../logs` or absolute paths when a command needs them, or let the project's own
config point at them.

If a `run` command times out, it keeps running remotely. The CLI prints
`[still running] id=N`; use `rgpu wait N --timeout <seconds>` or switch to a
detached job next time. Do not start a second long command in the same shell.

## Transport selection

`rgpu push` / `rgpu pull` choose automatically:

| Local OS | `auto` |
|---|---|
| Windows | tar over ssh (zero dependency) |
| Linux | rsync if local **and** remote rsync exist, else tar |
| macOS | rsync if available, else tar |
| WSL | rsync (WSL is Linux) |

Force with `--transport rsync` or `--transport tar`. `--transport rsync` fails
clearly on Windows because rsync is not installed natively; run from WSL or use
tar. `--prune` (`rsync --delete`) is refused in tar mode; always run
`rgpu push --dry-run` first.

## GPU and environment

- Inspect the actual host with `nvidia-smi` (see `references/examples.md`).
  `doctor` reports GPUs only when `nvidia-smi` exists; never assume a model,
  a count, or that GPU 0 is free.
- `rgpu job --gpu 0` or `--gpu 0,1` only sets `CUDA_VISIBLE_DEVICES`; it does
  not choose a card. Choose based on free memory, or omit `--gpu` and let the
  project script set the vendor runtime.
- Environment activation is project-defined. Use conda, uv, venv, docker or
  nothing; put the activation in the job command or in `--script`. The
  persistent shell also keeps an activation between `rgpu run` calls.
- `CUDA_VISIBLE_DEVICES` is set by `--gpu` or by your script, not globally.

## Files and state

```text
<project>/.rgpu/
├── config.json      # host, remote root, transport
├── session.json     # live daemon (pid/port/token); do not commit
├── jobs.json        # job registry
├── daemon.log       # daemon diagnostics
└── logs/            # local copies of rgpu run output
```

```text
<remote_root>/<project>/
├── source/              # synced code; shell/training cwd
├── data/                # datasets, remote-only
├── logs/<job>.log       # stdout/stderr + __RGP_EXIT__
├── .rgpu/jobs/<job>.sh  # hidden job wrapper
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
  password or a working `--identity-file`. The daemon cannot answer password
  prompts.
- **Daemon seems stuck**: `rgpu status`; `rgpu close` then `rgpu open`. Read
  `.rgpu/daemon.log`.
- **Connection dropped**: the daemon reconnects automatically for
  `reconnect_minutes` (default 10). tmux jobs survive; `rgpu jobs` re-reads
  their state.
- **Transport failed**: re-run `rgpu push` (tar overlays; rsync resumes). Check
  `df -h` and `df -i` on the server.
- **Job dies immediately**: `rgpu logs <name> --tail 80`; common causes are a
  missing env, wrong data path, resource OOM, or a typo in the command.
- **Disk is tight**: check `df -h .`, `df -i .`, and `du -sh data/*` before
  downloading; ask before deleting anything. Shared disks may be nearly full.
- **CRLF in `.sh`**: `.sh` authored on Windows may fail on Linux. Add
  `*.sh text eol=lf` to `.gitattributes` or run `sed -i 's/\r$//'` on the
  server.

See `references/troubleshooting.md` for details.

## References

- `references/hosts.md` — host registry, passwordless checks, password bootstrap.
- `references/setup.md` — first-run setup and project config.
- `references/examples.md` — env activation, GPU choice, job scripts, datasets.
- `references/host-profile-example.md` — optional example host profile (not a default).
- `references/protocol.md` — daemon protocol, state files, reconnect behavior.
- `references/training.md` — optional notes on long jobs and logs.
- `references/datasets.md` — download patterns and disk hygiene.
- `references/troubleshooting.md` — common errors and fixes.
- `evals/cases.md` — scenarios for checking the skill after edits.
