# remote-gpu skill

A portable Agent Skill for keeping code local while running GPU jobs and dataset
downloads on a remote Linux server. The full project introduction, install
options and architecture are in the
[repository README](https://github.com/L-Z-M-Happy/remote-gpu#readme).

## What it gives an agent

- short SSH commands with explicit `env_setup` (no daemon, no hidden shell)
- long jobs on `tmux`, Slurm `sbatch` or a Kubernetes `Job`
- code-only sync: tar over SSH on Windows, rsync on Linux/macOS
- a host registry with explicit host-key acceptance
- preflight checks, job provenance, logs, manifests and artifact verification
- a small, generic contract: `source/`, `data/`, `logs/`; no CUDA/PyTorch or
  output-layout assumptions

## Install

Universal installer (detects your agents):

```bash
npx skills add L-Z-M-Happy/remote-gpu
```

From a clone:

```bash
python install.py --global          # auto-detect agents
python install.py --agent all       # every known agent folder
python install.py --project .       # project-local
```

Manual copy:

```bash
cp -r skills/remote-gpu ~/.agents/skills/remote-gpu   # Codex, Cursor, Gemini, OpenCode
cp -r skills/remote-gpu ~/.claude/skills/remote-gpu   # Claude Code
```

## Quick start

```powershell
$R = "<skill-dir>/scripts/rgpu.py"

python $R host list
python $R host test <alias>
python $R use <alias>
python $R setup --host <alias> --remote-root <path> --yes --gitignore

python $R status
python $R doctor
python $R push
python $R job --name exp1 --scheduler tmux --gpu 0 -- "python train.py"
python $R logs exp1 --follow --timeout 120
python $R pull outputs/exp1 --manifest --yes
```

If passwordless SSH is not configured:

```powershell
# Set RGPU_PASSWORD in a private input, or run in a terminal and let rgpu prompt.
# A new host key must be accepted explicitly.
python $R host add --alias <alias> --hostname <host> --port 22 `
  --user <user> --remote-root <path> --accept-new-host-key
```

## Layout

```text
<remote_root>/<project>/
├── source/              # synced code; shell/job cwd
├── data/                # datasets (remote only)
├── logs/<job>.log       # stdout/stderr + __RGP_EXIT__
├── .rgpu/jobs/<job>.sh  # hidden job wrapper
└── .rgpu-remote.json
```

## Requirements

- Local: Python 3.9+, OpenSSH, `tar`; `paramiko` optional for password bootstrap;
  `kubectl` only for the Kubernetes scheduler.
- Remote: Linux, `bash`, `base64`, `tar`, `sha256sum`, `find`, `stat`; `tmux`
  or Slurm for long jobs; `rsync` optional.

## Docs

- `SKILL.md` — the agent-facing contract and workflow.
- `references/` — hosts, setup, examples, execution, training, datasets,
  troubleshooting, platforms.
- `evals/cases.md` — manual regression scenarios.

## License

MIT. See the
[LICENSE](https://github.com/L-Z-M-Happy/remote-gpu/blob/main/LICENSE).
