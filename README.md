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
| Code sync | Tar over SSH; previews changes and propagates local deletions only inside `source/`. |
| Remote jobs | Starts long commands detached and records process and log details. |
| GPU selection | Uses the user's chosen GPU, or inspects availability when the job needs one. |
| Python choice | Honors the user's environment; asks before selecting or installing one. |
| Dataset fallback | Tries the server first; if blocked, chains local download then upload in one background worker. |
| Project layout | Reserves `source/`, `data/`, and `logs/`; leaves internal structure to the project. |

Sync preserves regular-file paths, sends a full snapshot, and skips symlinks
and empty directories. Paths excluded through `.rgpuignore` are also protected
from remote deletion.

## Install

Copy this skill folder into the skills directory used by your agent. Keep
`SKILL.md`, `scripts/`, `references/`, and any required `examples/` together.
The repository's `README.md`, tests, and banner assets are for maintainers and
the GitHub project page.

## Quick start

Set `SKILL_DIR` to the installed skill folder. Run from the local project root,
or pass its path with `--project`.

Create `.rgpu/config.json` in the local project with the SSH alias and the
remote root chosen by the user:

```json
{
  "host": "<user-ssh-alias>",
  "remote_root": "<user-chosen-absolute-linux-path>"
}
```

Preview first, inspect the deletion list, then sync after approval:

```bash
python "$SKILL_DIR/scripts/sync.py" --dry-run
python "$SKILL_DIR/scripts/sync.py"
```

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

## Datasets

Prefer downloading directly to remote `data/` in a detached server job. When
the server has no working route to the source, generate one local worker that
downloads into `.rgpu/cache/`, checks that download succeeded, and then uploads
to remote `data/`. Start the complete sequence in the background, report its
PID and log, and return control without watching it. See
[`references/datasets.md`](references/datasets.md) for platform-specific
patterns.

## Requirements

- Local: Python 3.10+, OpenSSH, and `tar`; Bash is needed to use the optional
  shell helpers (Git Bash or WSL on Windows).
- Remote: Linux and `tar`; Bash is needed for detached shell jobs.
- GPU workloads need the relevant driver/runtime. Conda is optional.
- The required sync helper uses the Python standard library only.

## Tests

Run the suite with:

```bash
python -m unittest discover -s tests
```

The tests exercise sync validation, fake-SSH helper execution, and real local
filesystem behavior for deletion propagation and file/directory type changes.

## License

MIT — see [LICENSE](LICENSE).
