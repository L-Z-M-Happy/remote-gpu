---
name: remote-gpu
description: "Run or manage compute jobs on a user's remote Linux server over SSH, especially GPU experiments. Use whenever the user asks to sync a local project, launch or inspect remote work, choose a remote Python environment, or download and transfer datasets for a remote run."
compatibility: "Local Python 3.10+ and OpenSSH; remote Linux with tar, plus Bash for the optional shell helpers."
---

# Remote compute on a Linux server

Use this skill when the user wants local project code run on a Linux server through SSH, including GPU experiments, simulations, rendering, data processing, and other project-specific workloads. Do not apply it to local-only work, cloud provisioning, or multi-node orchestration.

## Operating contract

- Resolve the local project root from the current working directory when it is the project. If the conversation directory is separate, locate the actual project; ask only when the root is ambiguous.
- The user chooses the SSH host and remote root. Reuse values they gave for this project or stored in its `.rgpu/config.json`; otherwise ask. Never invent a server or remote path.
- The remote project name is the local project-root folder name. Do not ask for a separate project name.
- Reserve `source/` for the code mirror, `data/` for datasets, and `logs/` for logs. `.rgpu/` and `.rgpu-remote.json` are hidden sync/job control state. Let the project decide every other directory and file name; do not assume `runs/`, `outputs/`, `metrics.json`, checkpoints, or a deep-learning framework.
- `examples/` are reference patterns. Inspect the project and generate or adapt the actual commands and scripts; do not copy an example as a project template without checking fit.

## Workflow

1. Test the user's SSH connection. If key authentication is not ready, gather the missing host details, configure a key without overwriting existing keys, and keep any password in the host's private secret flow or an interactive terminal. Verify the host key and test passwordless access. See `references/operations.md`.
2. Inspect the project files and instructions. Determine whether the workload needs a GPU and Python; do not add GPU or Python assumptions to other workloads.
3. If Python is required and the user did not choose an environment, inspect the remote Conda environments and ask them to choose. If Conda is absent, ask before installing Miniconda. A project environment file can guide the recommendation, but does not silently select an environment. Never default to `base` or `myenv`.
4. Run read-only inspection and `--dry-run` directly. Show the deletion list; if removal or adoption of existing files has not already been authorized, ask before applying it. Reuse authorization for the agreed project and scope. Do not sync while a job is reading `source/`.
5. Generate the smallest project-specific runner and status commands needed. Start long work detached on the server, record its PID, process group where available, and chosen log path, then return control with the job name and log path. Do not keep the session open polling the job.
6. For datasets, prefer a background download on the server. If the server cannot reach the source after reasonable mirror alternatives, use one local background worker that downloads successfully first and only then uploads to remote `data/`. Report its PID and log path and return without monitoring. Read `references/datasets.md` for the transfer sequence.

## Safety and completion

- Sync regular files with their relative paths intact; the helper sends a full snapshot, skips symlinks and empty directories, and preserves excluded remote paths. Other remote-only files under `source/` are removed. Keep datasets in `data/`, logs in `logs/`, and generated artifacts outside the mirror or excluded with `.rgpuignore`.
- Before stopping work, read its metadata and verify the PID/process group still belongs to that job. Never stop another user's or an unidentified process.
- Never put passwords, tokens, or private keys in commands, project files, or logs. Ask before deleting remote data or overwriting an existing non-empty project directory.
- Report actions truthfully: a proposed script is not a started job. Give a PID only after the launcher actually returns one, and claim download, upload, or verification only when observed evidence supports it.
- Submission is distinct from completion. Keep the actual exit code for quick jobs; an absent process is not by itself a launch failure. Publish downloaded data only after the remote copy passes verification.
- If a later step depends on a background transfer, state that it is waiting for the transfer and what completion signal the user can provide; do not monitor it continuously.

## References

- `references/operations.md` — Read before first-time SSH setup, sync, GPU/Python selection, launch, status, stop, or pull.
- `references/datasets.md` — Read for remote downloads and the local-download/background-upload fallback.
