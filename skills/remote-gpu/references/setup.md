# Setup

## Prerequisites

- Local: Python 3.9+, OpenSSH client, `tar` (Windows 10+ ships `C:\Windows\System32\tar.exe`).
- Remote: Linux with `bash`, `base64`, `tar`, `tmux`; `rsync` is recommended.
- `paramiko` in the local Python is optional, only for password bootstrap:
  `python -m pip install paramiko`.
- SSH key auth must work non-interactively, or the agent must configure it:

```powershell
ssh -o BatchMode=yes <alias> true
```

If this fails, read `hosts.md`. Do not ask for a password in chat; use the
agent's private secret input, `RGPU_PASSWORD`, or a terminal prompt.

## 1. Choose the host

Nothing is hardcoded. List and test known hosts:

```powershell
python $R host list --test
```

If the host works passwordless:

```powershell
python $R use <alias>
python $R setup --host <alias> --remote-root <path> --yes
```

If it does not, configure it first (details + password via the secret tool, or
an existing key):

```powershell
# password route: set RGPU_PASSWORD in the agent's private input,
# or run this in a terminal and let rgpu prompt.
python $R host add --alias <alias> --hostname <host> --port <port> `
  --user <user> --remote-root <path>

# existing key route
python $R host add --alias <alias> --hostname <host> --port <port> `
  --user <user> --identity-file <key> --remote-root <path>
```

See `hosts.md` for the full flow.

## 2. Configure the project

```powershell
python $R setup --host <alias> --remote-root /root/work --yes --gitignore
```

This writes `.rgpu/config.json`:

```json
{
  "host": "<alias>",
  "remote_root": "/root/work",
  "transport": "auto"
}
```

`project_name` and `remote_dir` are derived at runtime. The remote
folder name is **always** the local project root folder name; it cannot be
overridden.

If `--remote-root` is omitted, `setup` uses the host entry's value, then the
global default, then the detected `$HOME/work`. For a project-specific root,
pass `--remote-root`; it does not rewrite the host's default.

## 3. Environment

`rgpu` does not activate conda, uv, venv or docker for you. Put the activation
where the project expects it:

- once in the persistent shell (`rgpu run "source ... && conda activate ..."`),
  then later `rgpu run` calls inherit it;
- in the job command: `rgpu job --name x -- "source ... && conda activate ... && python train.py"`;
- in a project script launched with `rgpu job --name x --script run.sh`.

See `examples.md` for conda, uv and venv patterns.

`rgpu run` / `rgpu job` commands start in `source/`; use `../data` and
`../logs` for the sibling directories, or absolute paths.

## 4. First-run checks

```powershell
python $R doctor
python $R ensure
python $R open
```

`doctor` checks:

- local `ssh`, `tar`, optional `rsync`
- remote host/OS, `tmux`, `rsync`, `conda`, Python
- GPU count and free memory (if `nvidia-smi` exists)
- `df -h` / `df -i`
- whether the remote project dir, `source/`, `data/`, `logs/` and marker exist
- It does **not** require CUDA, PyTorch or any project-specific runtime.

`ensure` creates:

```text
<remote_root>/<project>/
├── source/              # code, shell/job cwd
├── data/                # datasets
├── logs/<job>.log       # job logs
├── .rgpu/jobs/<job>.sh  # hidden job wrapper
└── .rgpu-remote.json
```

No `runs/` or output layout is created. The project decides where checkpoints,
metrics, images or other artifacts go.

If the directory exists, is non-empty and has no marker, `ensure` refuses.
Use `--adopt` only after confirming it is yours. If the marker points to a
different local project, resolve the collision (rename one of the local
folders); do not reuse or merge the remote directory.

Existing projects from the old “code at project root” layout get a `source/`
on the next `ensure`, but old root files are not moved automatically. Re-run
`rgpu push` to populate `source/`, then remove the old root files after
confirming they are no longer needed.

## 5. Multiple hosts and projects

- One `.rgpu/config.json` per project; it can select a different host with
  `rgpu use <alias>`.
- Hosts live in the global registry and/or `~/.ssh/config`.
- For all projects, write a global default once:

```powershell
python $R setup --global --host <alias> --remote-root <path> --yes
```

This writes the global registry; project config wins if present.
The global config never carries a project name.

## 6. Moving the skill

The skill is a directory. Copy it to your agent's skill folder, for example
`~/.agents/skills/remote-gpu/` (Codex, Cursor, Gemini, OpenCode) or
`~/.claude/skills/remote-gpu/` (Claude Code), or to a project-local
`.agents/skills/` / `.claude/skills/`. The repository's `install.py` does this
for every detected agent. The commands above assume `$R` points at the
installed `scripts/rgpu.py`; resolve the absolute path if needed.
