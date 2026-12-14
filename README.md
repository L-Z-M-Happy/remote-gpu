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
  <img src="https://img.shields.io/badge/python-3.10%2B-3776ab?style=flat-square" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/remote-Linux-f59e0b?style=flat-square" alt="Remote Linux">
  <img src="https://img.shields.io/badge/agent-skill-0ea5e9?style=flat-square" alt="Agent Skill">
</p>

<h3 align="center">Keep the project local. Run its workload on your Linux server.</h3>

<p align="center">
  SSH-first remote execution for GPU experiments and other project-specific compute.
</p>

---

## The contract

The local project remains the source of truth. The skill mirrors its code into
the remote project's `source/`, keeps datasets in `data/`, and writes logs in
`logs/`. Those are the only fixed user-facing directories. `.rgpu/` and
`.rgpu-remote.json` hold hidden sync and job state.

The local project folder supplies the remote project name. The user chooses the
SSH host and remote root. Everything else—runtime, commands, output names, and
artifact layout—comes from the project and the user's request. The skill does
not assume a machine-learning stack or directories such as `runs/` or
`outputs/`.

## What it does

| Capability | Behavior |
|---|---|
| Code sync | Linux client: incremental rsync over SSH. Windows client: tar stream over SSH. Deletions stay inside `source/`. |
| Remote jobs | Starts long commands detached and records process and log details. |
| GPU selection | Uses the user's chosen GPU, or inspects availability when the job needs one. |
| Python choice | Honors the user's environment; asks before selecting or installing one. |
| Server profile | Writes local `.rgpu/server.md` with the project/server mapping, chosen Conda environment, Python path, and remote directory tree; refreshes after sync, launch, and status/stop. |
| Dataset fallback | Tries the server first; if blocked, chains local download then upload in one background worker. |
| Project layout | Reserves `source/`, `data/`, and `logs/`; leaves internal structure to the project. |

Sync preserves regular-file paths and skips symlinks and empty directories.
Linux rsync transfers changed files; Windows tar sends a full snapshot. Paths
excluded through `.rgpuignore` are also protected from remote deletion.

## Install

Copy this skill folder into the skills directory used by your agent. Keep
`SKILL.md`, `scripts/`, `references/`, and any required `examples/` together.
The repository's `README.md`, tests, and banner assets are for maintainers and
the GitHub project page.

## Windows and Linux clients

The remote machine is Linux. The required sync entry point is Python, so run it
from Windows PowerShell or a Linux shell; it does not require local Bash. A
Linux client uses local `rsync` over SSH to send only changed files, plus one
temporary OpenSSH control connection for marker checks, remote inventory,
transfer, and cleanup. If remote `rsync` is missing, the helper installs its
package with the remote Linux package manager when root or non-interactive
sudo is available. A Windows client uses Python's standard-library tar writer
and Windows OpenSSH, sending a gzip tar stream for remote GNU `tar` to extract;
the helper installs that package if needed. Installation is limited to the
selected transfer tool and does not upgrade the system or add unrelated tools.
The optional Bash launcher and status helpers also reuse a temporary SSH
connection on Linux clients. The status helper batches its exit-code, process,
GPU, and log-tail reads into one remote command. Git Bash on Windows keeps the
native OpenSSH path.

The optional `examples/*.sh` helpers are Bash scripts. Run them directly on
Linux, or from Git Bash on Windows. They use Bash and common Unix text tools on
the client and issue Linux process/GPU commands over SSH; they are not native
PowerShell scripts. WSL is also possible when its SSH configuration and project
paths are set up for that environment.

## Quick start

Set the skill-folder variable for the shell you are using. Run from the local
project root, or pass its path with `--project`.

Create `.rgpu/config.json` in the local project with the SSH alias and the
remote root chosen by the user. For Python workloads, also record the chosen
environment and its remote interpreter; non-Python projects may omit those two
keys:

```json
{
  "host": "<user-ssh-alias>",
  "remote_root": "<user-chosen-absolute-linux-path>",
  "conda_env": "<chosen-conda-env>",
  "python": "<remote-absolute-python-path>"
}
```

Preview first, inspect the deletion list, then sync after approval:

```powershell
$SkillDir = "<installed-skill-folder>"
python "$SkillDir\scripts\sync.py" --dry-run
python "$SkillDir\scripts\sync.py"
```

On Linux, use native paths (typically `python3` and
`$SKILL_DIR/scripts/sync.py`) with the same `--dry-run` then apply sequence.

The target is `<remote_root>/<local-project-folder>/`. No separate project name
is entered. The helper creates the three reserved directories and hidden
control state; it does not create a project-specific training layout.

Generate the runner for the actual project. If the optional launcher helper
fits, pass the project-selected script and log path explicitly:

```bash
bash "$SKILL_DIR/examples/launch_job.sh" \
  --name "$JOB_NAME" \
  --script "$RUNNER" \
  --log "$LOG_PATH" \
  --python "$PYTHON_PATH"
```

Set those values from the current project and user's choices; choose
`$LOG_PATH` under `logs/`. `--python` is only needed for a Python workload.
The helper records job metadata under `.rgpu/jobs/`.

A successful launcher confirms submission. Completed jobs retain their actual
exit code under `.rgpu/jobs/`; `job_status.sh` reports `finished` or `failed`
from that record, including jobs that finish immediately. A stable wrapper
keeps stop commands usable when the project runner uses `exec`.

## Server profile

The local project keeps a generated `.rgpu/server.md` describing the SSH host,
remote project paths, chosen Conda environment and Python path, and a
depth-limited snapshot of the remote project directory tree. Local AI agents
should read it before asking about the server or environment.

`sync.py`, `launch_job.sh`, and `job_status.sh` refresh the profile after
successful operations. Refresh it manually after remote-side changes, or record
the chosen environment:

```bash
python "$SKILL_DIR/scripts/server_profile.py" --project "$PROJECT_ROOT" \
  --host "$SSH_ALIAS" --remote-root "$REMOTE_ROOT" \
  --conda-env "$CONDA_ENV" --python "$PYTHON_PATH"
```

`--conda-env` and `--python` persist in `.rgpu/config.json`. `--tree-depth`
(default 4), `--max-entries` (default 300), `--output`, and `--quiet` are
optional. A failed refresh leaves the previous profile untouched. `sync.py
--no-profile` skips its automatic refresh.

## Datasets

Prefer downloading directly to remote `data/` in a detached server job. When
the server has no working route to the source, generate one local worker that
downloads into `.rgpu/cache/`, checks that download succeeded, and then uploads
to remote `data/`. Start the complete sequence in the background, report its
PID and log, and return control without watching it. See
[`references/datasets.md`](references/datasets.md) for platform-specific
patterns.

For the local-transfer fallback, Linux uses rsync over SSH with progress and
partial-file retention. Windows uses rsync when available or its native
OpenSSH `scp` client. Pull requested results with the same platform split and
never use deletion options for datasets or result downloads.

## Requirements

- Local: Windows or Linux, Python 3.10+, and OpenSSH. Linux clients need local
  `rsync`; Windows uses Python's standard library for the archive stream. Local
  Bash is needed only for optional shell helpers (Git Bash or WSL on Windows).
- Remote: Linux. The selected transfer tool (`rsync` for Linux clients, GNU
  `tar` for Windows clients) is installed if missing when root or
  non-interactive sudo is available. Bash is needed for detached shell jobs.
- GPU workloads need the relevant driver/runtime. Conda is optional.
- The required sync helper uses the Python standard library only.

## Tests

Run the suite with:

```bash
python -m unittest discover -s tests
```

The tests exercise sync validation, server profile generation, fake-SSH helper
execution, and real local filesystem behavior for deletion propagation and
file/directory type changes.

## License

MIT — see [LICENSE](LICENSE).
