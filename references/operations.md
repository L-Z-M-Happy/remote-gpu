# Remote operations

Read this reference when setting up SSH, syncing code, selecting a runtime or
GPU, launching a job, checking status, stopping it, or pulling results.

## 1. Resolve paths and SSH access

Use the actual local project root. By default it is the current working
directory; if that directory is only a conversation folder, locate the project
or ask when more than one candidate is plausible. Its final folder name is the
remote project name.

The remote root and host must come from the user or the current project's
`.rgpu/config.json`. Do not infer either from an old project, another machine,
or an example. The final remote path is:

```text
<user-remote-root>/<local-project-folder>/
```

Test an existing SSH alias first:

```bash
ssh <alias> true
ssh -o BatchMode=yes <alias> true
```

If the user supplied a host address instead of an alias, create a local SSH
config alias using the supplied host, port, and username; the sync helper uses
the alias or `user@host`, while the shell helpers expect the alias for a
non-default port.

When passwordless login is unavailable:

1. Ask only for missing connection details. Keep any password in the host's
   private secret input or an interactive SSH prompt, never in chat or a file.
2. Reuse an existing key when suitable. Otherwise create a key with a
   host-specific filename without overwriting an existing key.
3. Install its public key in the user's remote `authorized_keys`, set normal
   SSH permissions, add or update only the matching alias block, then test
   `BatchMode` login.
4. Verify the remote host-key fingerprint with the user before trusting a new
   host key.

Use `ssh-copy-id` on POSIX systems when available. On Windows, pipe the public
key through `ssh` to append it to `~/.ssh/authorized_keys`; do not transmit the
private key. If the runtime cannot handle the password privately or
interactively, ask the user to complete that one authentication prompt in a
terminal and resume with the passwordless test.

Store the explicit host and remote root in the project config when useful. For
Python workloads, also record the environment chosen by the user and its remote
interpreter (omit those keys for non-Python workloads):

```json
{
  "host": "<user-ssh-alias>",
  "remote_root": "<user-chosen-absolute-linux-path>",
  "conda_env": "<chosen-conda-env>",
  "python": "<remote-absolute-python-path>"
}
```

Command-line values override this file. Never insert a default host or remote
root. Never invent a Conda environment or interpreter; record only the user's
explicit choice.

The local project also keeps a generated `.rgpu/server.md` server profile. Read
it first when you need the host mapping, chosen Conda environment, or remote
directory layout. It is refreshed automatically after sync, launch, and
status/stop, and can be refreshed manually:

```bash
python "$SKILL_DIR/scripts/server_profile.py" --project "$PROJECT_ROOT" \
  --host "$SSH_ALIAS" --remote-root "$REMOTE_ROOT" \
  --conda-env "$CONDA_ENV" --python "$PYTHON_PATH"
```

`--conda-env` and `--python` persist in `.rgpu/config.json`; without them the
script uses the existing config. `--tree-depth` (default 4), `--max-entries`
(default 300), `--output`, and `--quiet` are optional. The tree is a
depth-limited remote snapshot. If the remote query fails, the previous profile
is left unchanged.

## 2. Sync the project

The required `scripts/sync.py` copies regular files from the local project root
to remote `source/`. It selects transport by client OS:

- Linux client: use local and remote `rsync` over SSH. Rsync sends changed
  files incrementally; the helper keeps marker checks, inventory, conflict
  handling, and deletion policy around that transfer. A temporary OpenSSH
  control connection reuses authentication across these steps and is closed
  when sync ends. Local `rsync` is required. If remote `rsync` is missing, the
  helper installs only that package using the remote Linux package manager
  when root or non-interactive sudo is available, then verifies it.
- Windows client: use Python's standard-library writer to stream gzip tar over
  Windows OpenSSH; remote GNU `tar` extracts it. If GNU tar is missing, the
  helper installs its package using the remote package manager when authorized.
  This path does not need Git Bash, WSL, or remote `rsync`.

The dependency bootstrap does not upgrade the system or install Python
environments, GPU drivers, or unrelated tools. If remote root/sudo access is
unavailable, stop and ask for the required access rather than attempting a
manual build or silently switching transport.

The helper excludes local `.rgpu/`, root
`data/`, root `logs/`, common caches, and likely credentials. It does not
exclude project-specific `runs/`, `outputs/`, model files, or other names by
default. Add only project-confirmed exclusions to `.rgpuignore`.

Preview and review the paths before applying a sync:

```bash
python "$SKILL_DIR/scripts/sync.py" --project "$PROJECT_ROOT" \
  --host "$SSH_ALIAS" --remote-root "$REMOTE_ROOT" --dry-run
```

From Windows PowerShell, invoke the same Python entry point with native paths:

```powershell
python "$SkillDir\scripts\sync.py" --project "$ProjectRoot" `
  --host "$SshAlias" --remote-root "$RemoteRoot" --dry-run
```

Apply after any removals are authorized. Reuse prior approval for this project
and scope; do not add confirmation steps for reads, previews, or an already
authorized sync:

```bash
python "$SKILL_DIR/scripts/sync.py" --project "$PROJECT_ROOT" \
  --host "$SSH_ALIAS" --remote-root "$REMOTE_ROOT"
```

The script creates `source/`, `data/`, `logs/`, `.rgpu/jobs/`, and the hidden
`.rgpu-remote.json` marker. It removes stale files only under `source/`; it
never syncs or prunes remote `data/` or `logs/`. An unmarked non-empty target
requires `--adopt` only after confirming ownership. After a successful
non-dry-run sync it refreshes `.rgpu/server.md`; pass `--no-profile` to skip
that local refresh.

Linux rsync compares and transfers only changed files; the Windows tar path
sends the full regular-file snapshot. Neither path transfers symlinks or empty
directories. Excluded remote paths are protected from deletion. The remaining
files under `source/` mirror the local project's relative structure. The
preview prints at most 20 sample paths per category; if removals need approval,
inspect the full remote/local difference before applying a larger deletion
list.

Put datasets in `data/`, logs in `logs/`, and
generated artifacts in a project-chosen location outside `source/` or exclude
their exact paths with `.rgpuignore`. Do not sync while a running job is using
`source/` because files may be replaced beneath it.

## 3. Select runtime and GPU

For Python workloads:

- Use an environment explicitly chosen by the user.
- Otherwise inspect `conda env list` and show the available environments;
  ask which one to use before launch.
- If Conda is absent, ask before installing Miniconda. After approval, choose a
  user-writable install path and the installer matching the server
  architecture. Do not install into a shared system path.
- A project manifest can identify a suitable environment, but do not silently
  create or switch environments. Compare its declared environment name and
  dependencies with the available environments; do not infer compatibility
  merely because an environment is not `base` or has a similar name. If the
  match is unclear, show the options without ranking them and ask the user.
  Never default to `base` or `myenv`.
- Pass the chosen absolute Python interpreter as `--python`, or activate the
  chosen runtime in the generated project runner. If the user chose a
  container, generate a container-aware runner rather than treating an image
  name as a Python executable path.
- Record the chosen `conda_env` and remote `python` in `.rgpu/config.json` (or
  with `server_profile.py --conda-env/--python`) so `.rgpu/server.md` shows
  them. `launch_job.sh` uses `--python` when given and otherwise falls back to
  the config's `python`.

For GPU work, use the GPU index named by the user. Otherwise inspect
`nvidia-smi` and choose a card with enough free memory. Do not claim a GPU is
available if the command is missing or fails; omit `CUDA_VISIBLE_DEVICES` when
no NVIDIA GPU selection is possible. For CPU or non-NVIDIA workloads, do not
add a GPU selection step.

## 4. Launch a detached job

Inspect project instructions and identify the command, working directory,
runtime, expected output location, and a log path selected for this job. Do not
assume a training filename or artifact layout. Generate a small project-side
runner when activation or quoting makes an inline command fragile.

For the optional launcher, provide all project-specific paths explicitly. It
is a Bash client helper: Linux can run it directly; Windows users need Git Bash
(or a deliberately configured WSL environment). The commands it sends run on
the remote Linux host:

```bash
bash "$SKILL_DIR/examples/launch_job.sh" \
  --project "$PROJECT_ROOT" --host "$SSH_ALIAS" --root "$REMOTE_ROOT" \
  --name "$JOB_NAME" --script "$RUNNER" --log "$LOG_PATH" \
  --python "$PYTHON_PATH" --gpu "$GPU_INDEX"
```

Omit `--python` for non-Python work. Use `--gpu none` for a CPU job. Choose
`$LOG_PATH` under the reserved remote `logs/` directory, using whatever
substructure fits this project.

The remote launcher should `cd` to the project's `source/`, create only the
selected log parent and required hidden control directory, and start the job
with `setsid nohup` when available. Redirect stdin from `/dev/null`, capture
stdout and stderr at the chosen log, and return promptly. Record `.rgpu/jobs/<job>.json`
with the PID returned by the launcher, the observed PGID/process-group flag,
script, log, start time, and GPU when selected. Quick jobs may exit before
metadata is written; do not use a later liveness check as proof of launch
failure. A successful launcher means the job was submitted, not that the job
finished successfully. The helper records the actual exit code atomically in
`.rgpu/jobs/<job>.exit`, and `job_status.sh` distinguishes finished and failed
jobs from that record. It keeps a stable wrapper PID even if the runner uses
`exec`, so stopping the job does not depend on the runner's final process name.

The optional launcher expects a Bash runner; `--python` exports `PYTHON` for
that runner and does not turn a Python source file into a shell script. If
`--python` is omitted, the launcher reads `python` from `.rgpu/config.json`;
it records `conda_env` in job metadata when configured. A successful launch
refreshes `.rgpu/server.md`.
On Linux clients, `launch_job.sh` and `job_status.sh` open one temporary SSH
control connection for their multiple remote commands. `pick_gpu.sh` reuses it
when called by the launcher; when run alone it makes only one SSH call and
does not start a master connection. The status helper groups exit-code, process,
GPU, and log-tail queries into one remote command; its metadata read remains a
separate command. `job_status.sh` refreshes `.rgpu/server.md` on exit, including
after `--stop`. Windows Git Bash keeps normal SSH behavior.
`examples/run_exp.sh` is a Python-only invocation pattern. It requires an
explicit `PYTHON` and command; it does not select an environment or assume a
particular project entry point.

## 5. Status, stop, and pull

Read `.rgpu/jobs/<job>.json` and use its recorded log path; never reconstruct a
log path from the job name. `examples/job_status.sh` can show process, GPU, and
log-tail information. Do not parse JSON with `grep`.

The client-side transfer route depends on the local OS; the remote workload and
inspection commands still run on Linux:

| Operation | Linux client | Windows client |
|---|---|---|
| Code sync | `rsync` over SSH, sending changed files | Python standard-library tar stream over Windows OpenSSH |
| Dataset fallback upload | `rsync -avP` over SSH; keep partial files for retry | available `rsync`, otherwise Windows OpenSSH `scp` in the PowerShell worker |
| Pull requested results | `rsync -avP` over SSH; omit `--delete` | Windows OpenSSH `scp` from PowerShell |
| Remote command | OpenSSH; share a temporary control connection across multi-command operations | Windows OpenSSH; Bash helpers require Git Bash or configured WSL |

When Linux transfer needs remote `rsync` and it is absent, install and verify
that package before transferring. Dataset downloads should run on the remote
host whenever the source is reachable, regardless of client OS. Never use
`--delete` when uploading datasets or pulling results.

Before stopping a job, verify the PID still matches its recorded script and
check its PGID. Send `TERM` to that process group, allow a short grace period,
then recheck before `KILL`. If the leader is gone but its group remains, inspect
the group first. Ask before stopping an unidentified process or another user's
work.

Pull only requested results, using the actual path discovered in the project.
Do not assume `outputs/`, `runs/`, metrics files, or checkpoint names, and do
not pull datasets unless asked.
