# Setup

## Prerequisites

- Local: Python 3.9+, OpenSSH client, `tar` (Windows 10+ ships
  `C:\Windows\System32\tar.exe`).
- Remote: Linux with `bash`, `base64`, `tar`, `sha256sum`, `find`, `stat`.
  `tmux` or Slurm (`sbatch`) for long jobs; `rsync` optional.
- `paramiko` in the local Python is optional, only for password bootstrap:
  `python -m pip install paramiko`.
- For Kubernetes, local `kubectl` and a working kubeconfig.

SSH key auth must work non-interactively, or the agent must configure it:

```powershell
ssh -o BatchMode=yes <alias> true
```

If this fails, read `hosts.md`. Do not ask for a password in chat; use the
agent's private secret input, `RGPU_PASSWORD`, or a terminal prompt.

## 1. Choose the host

Nothing is hardcoded. List and test known hosts:

```powershell
python $R host list
python $R host test <alias>
```

If the host works passwordless:

```powershell
python $R use <alias>
python $R setup --host <alias> --remote-root <path> --yes
```

If it does not, configure it first:

```powershell
# password route: set RGPU_PASSWORD in a private input, or let rgpu prompt.
# A new host key must be accepted explicitly.
python $R host add --alias <alias> --hostname <host> --port <port> `
  --user <user> --remote-root <path> --accept-new-host-key

# existing key route
python $R host add --alias <alias> --hostname <host> --port <port> `
  --user <user> --identity-file <key> --remote-root <path>
```

For a known fingerprint, use `--trust-host-key SHA256:...` instead of
`--accept-new-host-key`. The password is sent only after the host key is
trusted.

## 2. Configure the project

```powershell
python $R setup --host <alias> --remote-root /data/work --yes --gitignore
```

This writes `.rgpu/config.json`:

```json
{
  "host": "<alias>",
  "remote_root": "/data/work",
  "transport": "auto",
  "scheduler": "auto",
  "project_id": "<uuid>"
}
```

Optional keys:

- `scheduler`: `auto`, `tmux`, `sbatch`, `k8s`.
- `env_setup`: a shell snippet run before every `run`/`job`, for example
  `source /opt/conda/etc/profile.d/conda.sh && conda activate train`.
- `transport`: `auto`, `rsync`, `tar`.
- `pull_confirm_mb`: size threshold for pull confirmation.

`project_name` and `remote_dir` are derived at runtime. The remote folder name
is **always** the local project root folder name; it cannot be overridden.

If `--remote-root` is omitted, `setup` uses the host entry's value, then the
global default, then the detected `$HOME/work`. For a project-specific root,
pass `--remote-root`; it does not rewrite the host's default.

## 3. Environment activation

There is no persistent shell. Choose one:

- set `env_setup` in `.rgpu/config.json`;
- pass `--env-setup "source ... && conda activate ..."` to `run`/`job`;
- write the activation into the job script (`rgpu job --script run.sh`);
- use a self-contained command: `rgpu run "source ... && conda activate ... && python ..."`.

`rgpu` never assumes conda, uv, venv or docker.

## 4. First-run checks

```powershell
python $R status
python $R doctor
python $R ensure
python $R preflight
```

`status` reports host, remote dir, SSH and scheduler. `doctor` checks:

- local `ssh`, `tar`, optional `rsync`, `ssh-keygen`, `kubectl`, `paramiko`
- remote OS, `bash`, `tmux`, `sbatch`, `kubectl`, `rsync`, `conda`, Python
- `nvidia-smi` (if present)
- `df -h` / `df -i`
- `source/`, `data/`, `logs/` and the project marker

It does **not** require CUDA, PyTorch or any project-specific runtime.

`preflight --smoke "python train.py --limit 1"` launches a small job and waits
for its exit marker; use it before a long run.

`ensure` creates:

```text
<remote_root>/<project>/
├── source/              # code, shell/job cwd
├── data/                # datasets
├── logs/<job>.log       # job logs
├── .rgpu/jobs/<job>.sh  # hidden job wrapper
├── .rgpu/jobs/<job>.sbatch
└── .rgpu-remote.json
```

No `runs/` or output layout is created. The project decides where checkpoints,
metrics, images or other artifacts go.

If the directory exists, is non-empty and has no marker, `ensure` refuses.
Use `--adopt` only after confirming it is yours. If the marker belongs to
another project ID, resolve the collision; do not merge.

## 5. Multiple hosts and projects

- One `.rgpu/config.json` per project; it can select a different host with
  `rgpu use <alias>`.
- Hosts live in the global registry and/or `~/.ssh/config`.
- For all projects, write a global default once:

```powershell
python $R setup --global --host <alias> --remote-root <path> --yes
```

This writes the global registry; project config wins if present. The global
config never carries a project name.

## 6. Moving the skill

The skill is a directory. Copy it to your agent's skill folder, for example
`~/.agents/skills/remote-gpu/` (Codex, Cursor, Gemini, OpenCode) or
`~/.claude/skills/remote-gpu/` (Claude Code), or to a project-local
`.agents/skills/` / `.claude/skills/`. The repository's `install.py` does this
for every detected agent.
