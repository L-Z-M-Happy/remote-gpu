<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/banner-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/banner-light.svg">
    <img src="assets/banner-light.svg" alt="remote-gpu" width="100%">
  </picture>
</p>

<p align="center">
  <a href="https://github.com/L-Z-M-Happy/remote-gpu/releases"><img src="https://img.shields.io/github/v/release/L-Z-M-Happy/remote-gpu?style=flat-square&amp;color=14b8a6" alt="release"></a>
  <img src="https://img.shields.io/badge/license-MIT-6366f1?style=flat-square" alt="MIT">
  <img src="https://img.shields.io/badge/python-3.9%2B-3776ab?style=flat-square" alt="Python 3.9+">
  <img src="https://img.shields.io/badge/tests-38-22c55e?style=flat-square" alt="38 tests">
  <img src="https://img.shields.io/badge/remote-Linux-f59e0b?style=flat-square" alt="Remote Linux">
  <img src="https://img.shields.io/badge/agent-skill-0ea5e9?style=flat-square" alt="Agent Skill">
</p>

<h3 align="center">Keep code local. Run GPU experiments on a remote Linux server.</h3>

<p align="center">
  A small Agent Skill: one Markdown contract, one sync helper, no daemon.
</p>

---

## Why

Most "remote GPU" setups start with a daemon, a scheduler, a manifest, and a
CLI. This one starts with a simpler question: *what would an agent do if it
only had `ssh`?*

`remote-gpu` gives the agent a clear contract: sync code into `source/`, run
the experiment with `setsid nohup`, write one JSON file per job, and inspect
`ps`, `tail`, and `nvidia-smi` directly. There is no control plane to keep
alive.

## What you get

| Feature | What it means |
|---|---|
| **One-way sync** | Local code is the source of truth; deletions propagate to remote `source/`. |
| **GPU-aware** | Picks the card with the most free memory unless you name one. |
| **Survives disconnect** | `setsid nohup` + PID/PGID metadata + a log tree. |
| **Ask-first Python env** | Lists conda environments or offers Miniconda; never defaults to `base` or `myenv`. |
| **Dataset fallback** | If the server has no outbound network, download locally and upload to `data/` in the background. |
| **Safe by default** | Dry-run, project marker, exact-mirror warning, and `--adopt` for existing folders. |
| **Tiny** | One required script, stdlib only, no third-party packages. |

## Install

```bash
npx skills add L-Z-M-Happy/remote-gpu
```

Or copy `SKILL.md`, `scripts/`, `examples/`, and `tests/` into your agent's
skill folder.

## Quick start

Set `SKILL_DIR` to the folder containing `SKILL.md`, and run commands from your
project root.

### 1. Configure the host once

Add an alias to `~/.ssh/config` (see `SKILL.md` for `ssh-keygen` and
`ssh-copy-id`):

```text
Host gpu2
  HostName 10.0.0.10
  User root
  Port 22
  IdentityFile ~/.ssh/id_ed25519_rgpu
```

Then verify passwordless login:

```bash
ssh -o BatchMode=yes gpu2 true
```

### 2. Point the project at the server

The local side is the current project directory (or `--project <path>`). The
remote folder is named after that local folder, so you do not enter a separate
project name. The remote side is the `remote_root` the user chooses; `gpu2` and
`/data/work` are examples.

```bash
mkdir -p .rgpu
cat > .rgpu/config.json <<'EOF'
{"host": "gpu2", "remote_root": "/data/work"}
EOF
```

### 3. Preview and sync

```bash
python "$SKILL_DIR/scripts/sync.py" --dry-run
python "$SKILL_DIR/scripts/sync.py"
```

> [!NOTE]
> `source/` is an exact mirror. Write results to `../outputs` or add them to
> `.rgpuignore`; otherwise the next sync removes them.

### 4. Pick a GPU and an environment

```bash
bash "$SKILL_DIR/examples/pick_gpu.sh" --host gpu2
```

If you did not name a Python environment, the agent lists `conda env list` or
offers to install Miniconda. It never assumes `base` or `myenv`.

### 5. Launch

```bash
bash "$SKILL_DIR/examples/launch_job.sh" \
  --name exp1 \
  --script run_exp.sh \
  --python /root/miniconda3/envs/project/bin/python
```

The helper writes `.rgpu/jobs/exp1.json` and checks that the process is alive
after one second.

## How it works

```mermaid
flowchart LR
    A[Local project] -->|sync.py<br/>tar over SSH| B[Remote source/]
    B -->|setsid nohup| C[Experiment]
    C --> D[logs/]
    C --> E[.rgpu/jobs/job.json]
    F[(data/)] -.-> C
```

The agent reads the same files a human would: `ps`, `tail`, `nvidia-smi`, and
the JSON metadata. No hidden state.

## Remote layout

```text
<remote_root>/<project>/
├── source/              # code, exact mirror
├── data/                # datasets, never synced
├── logs/                # log tree, never synced
├── .rgpu/jobs/          # job metadata
└── .rgpu-remote.json    # project marker
```

`outputs/`, `checkpoints/`, `runs/`, `eval/` are project-defined. The skill
does not create or assume them.

## Datasets

`data/` is remote-only. Prefer a background download on the server.

If the server has no outbound network or the mirrors are broken, download
locally into `.rgpu/cache/<name>/` and upload to
`<remote_root>/<project>/data/<name>/` with `rsync`, `scp`, or tar over SSH.
Run both steps in the background, report the PID and log path, and do not hold
the session watching the transfer. `SKILL.md` has the commands and the checksum
check.

## Python environment

```mermaid
flowchart TD
    A[User named an environment?] -->|yes| B[Use it]
    A -->|no| C{conda on the server?}
    C -->|yes| D[conda env list → ask which one]
    C -->|no| E[Ask to install Miniconda]
    E --> F[Install under $HOME/miniconda3]
```

`examples/run_exp.sh` requires `PYTHON`; it fails with a clear message instead
of silently using the wrong interpreter. `launch_job.sh --python` exports it
for the job.

## Commands

| Command | What it does |
|---|---|
| `python sync.py` | Sync code and propagate deletions. |
| `python sync.py --dry-run` | List the full upload and stale paths; change nothing. |
| `python sync.py --no-delete` | Upload only; keep remote-only files. |
| `python sync.py --adopt` | Take over a non-empty remote folder you own. |
| `examples/pick_gpu.sh` | Print the GPU with the most free memory. |
| `examples/launch_job.sh` | Start a job, record PID/PGID/log/GPU, check liveness. |
| `examples/job_status.sh` | Show status/logs, or stop the process group. |
| `examples/run_exp.sh` | Project-side experiment template. |

`examples/` are reference templates. The agent generates the launcher that fits
the project; the metadata schema and safety rules in `SKILL.md` still apply.

## Tests

```bash
python -m unittest discover -s tests
```

```text
Ran 38 tests
OK
```

- `test_skill.py` — sync validation, excludes, marker/adopt, dry-run.
- `test_helpers.py` — helper execution against a fake ssh: CRLF metadata, PGID
  mismatch, orphan groups, duplicate jobs, launch.
- `test_sync_e2e.py` — real filesystem + fake ssh: deletion propagation,
  dry-run, file↔directory changes.

## Requirements

- **Local:** Python 3.9+, OpenSSH, `tar` (Windows 10+ ships it).
- **Remote:** Linux, `bash`, `tar`, `nvidia-smi` for NVIDIA GPUs. `conda` is
  optional; Miniconda can be installed after asking.
- **No** third-party Python packages.

## Safety

- Run `--dry-run` before the first deletion-enabled sync.
- Do not sync while a job is running; `source/` is replaced under it.
- Treat `.rgpu/config.json` as untrusted input; a `host` starting with `-` is
  an SSH option injection.
- Never put passwords or tokens in a command or a log.
- Ask before deleting a non-empty remote directory or stopping a job.

## License

MIT — see [LICENSE](LICENSE).

<p align="center">
  <sub>Built for agents that would rather run the experiment than babysit SSH.</sub>
</p>
