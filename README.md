<div align="center">

# rgpu

### Keep the code local. Send the GPU job far away.

A portable **Agent Skill** that turns Claude Code, Codex, Cursor, Gemini CLI or
OpenCode into a remote GPU operator: one persistent SSH session, durable tmux
jobs, code-only sync, and logs you can actually read.

<p align="center">
  <img src="assets/banner.svg" alt="rgpu — code local, GPU remote" width="100%">
</p>

[![CI](https://github.com/L-Z-M-Happy/remote-gpu/actions/workflows/ci.yml/badge.svg)](https://github.com/L-Z-M-Happy/remote-gpu/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-2ea44f.svg)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-3776AB.svg?logo=python&logoColor=white)](https://www.python.org/)
[![Agent Skills](https://img.shields.io/badge/Agent%20Skills-SKILL.md-6f42c1.svg)](https://agentskills.io)

[Install](#install) · [How it works](#how-it-works) · [Commands](#commands) · [中文文档](README.zh-CN.md)

</div>

---

## The problem

Your laptop has the editor, the agent and the code. The GPU is on a Linux box
somewhere else. The usual workflow is a pile of `scp`, `ssh`, `nohup`, `tmux`
and `tail -f` — and an agent that forgets its working directory between every
command.

`rgpu` is a small, opinionated bridge:

- the **code stays local** and is pushed on demand;
- the **datasets and checkpoints stay remote**;
- the agent gets **one persistent shell** and **durable jobs**, not one-off SSH
  calls;
- the project keeps **its own environment, GPU choice and output layout**.

## What it looks like

```text
You:  "Set this project up on gpu2 under /data/work, then train on GPU 0."

Agent: rgpu host test gpu2              ✓ passwordless
       rgpu setup --remote-root /data/work
       rgpu push                        ✓ 42 files, tar over ssh
       rgpu job --name exp1 --gpu 0 -- "python train.py"
       rgpu logs exp1 --follow --timeout 120
       ... 12 min later: __RGP_EXIT__ 0
       rgpu pull outputs/exp1 --yes
```

## Why it feels different

| | Typical remote workflow | With `rgpu` |
|---|---|---|
| Shell state | every `ssh` starts fresh | one SSH child keeps `cd`, exports and activations |
| Long jobs | `nohup` + hope | detached tmux, log file, authoritative exit code |
| Code sync | `scp -r` everything | code-only push, `.rgpuignore`, tar or rsync |
| Disconnects | job dies with the laptop | tmux survives; the daemon reconnects |
| Project semantics | hardcoded by the tool | conda/uv/venv, GPU and outputs are yours |
| Agent integration | copy-paste commands | a standard `SKILL.md` the agent can load |

## Architecture

```mermaid
flowchart LR
    A["Your agent<br/>Claude Code · Codex · Cursor · OpenCode"] --> B["rgpu CLI"]
    B --> C["Local project<br/>source of truth"]

    B <-->|"one persistent SSH connection<br/>keep-alive + auto-reconnect"| D["Remote Linux server"]

    subgraph R["Remote project"]
        E["source/<br/>synced code"] --- F["data/<br/>datasets"]
        E --- G["logs/&lt;job&gt;.log"]
        H["tmux job"] --> G
    end

    D --- R
```

Only three top-level directories are prescribed. Everything below them belongs
to the project.

```text
<remote_root>/<project>/
├── source/              # synced code; shell and job cwd
├── data/                # datasets, remote-only
├── logs/<job>.log       # stdout/stderr + __RGP_EXIT__
├── .rgpu/jobs/<job>.sh  # hidden job wrapper
└── .rgpu-remote.json    # marker: one local root ↔ one remote folder
```

## Install

### Option 1 — the universal skills CLI

Requires Node.js 22.20+.

```bash
npx skills add L-Z-M-Happy/remote-gpu
```

It detects the agents on your machine and installs the skill into the right
folders.

### Option 2 — clone and install

Requires Python 3.9+.

```bash
git clone https://github.com/L-Z-M-Happy/remote-gpu.git
cd remote-gpu

python install.py --global            # auto-detect installed agents
python install.py --global --agent all
python install.py --project .         # project-local install
python install.py --global --dry-run  # see what would happen
```

### Option 3 — copy one folder

```bash
# Codex, Cursor, Gemini CLI, OpenCode, GitHub Copilot
cp -r skills/remote-gpu ~/.agents/skills/remote-gpu

# Claude Code
cp -r skills/remote-gpu ~/.claude/skills/remote-gpu
```

After installing, restart the agent if it does not discover the skill
automatically.

## Quick start

Ask your agent to use the skill, or run the CLI yourself:

```powershell
$R = "<skill-dir>/scripts/rgpu.py"

# 1. Pick a host (nothing is hardcoded)
python $R host list
python $R host test gpu2
python $R use gpu2
python $R setup --host gpu2 --remote-root /data/work --yes --gitignore

# 2. Verify and open the persistent shell
python $R doctor
python $R ensure
python $R open

# 3. Push code, run a job
python $R push
python $R job --name exp1 --gpu 0 -- "python train.py --config configs/exp1.yaml"

# 4. Watch, pull, verify
python $R jobs
python $R logs exp1 --follow --timeout 120
python $R pull outputs/exp1 --yes
python $R verify outputs/exp1/metrics.json
```

If passwordless SSH is not configured yet:

```powershell
# Set RGPU_PASSWORD in your agent's private secret input, or run this
# in a terminal and let rgpu prompt with getpass.
python $R host add --alias gpu2 --hostname 203.0.113.10 --port 22 `
  --user root --remote-root /data/work
```

`host add` generates a key, installs it once, writes a marked `~/.ssh/config`
block, and tests passwordless login. The password is never stored.

## Commands

| Command | What it does |
|---|---|
| `rgpu host list` | list registered and `~/.ssh/config` hosts |
| `rgpu host test <alias>` | test passwordless SSH for one host |
| `rgpu host add ...` | register a host; optionally install a key from a password |
| `rgpu use <alias>` | select a host for this project |
| `rgpu setup` | write `.rgpu/config.json` (host, remote root, transport) |
| `rgpu doctor` | report SSH, tools, GPU, disk and the three top-level dirs |
| `rgpu ensure` | create the same-named remote workdir |
| `rgpu push` | sync code into `source/` (tar or rsync) |
| `rgpu run "cmd"` | short command in the persistent shell |
| `rgpu job --name x -- "cmd"` | detached tmux job |
| `rgpu job --name x --script run.sh` | run a project script in tmux |
| `rgpu jobs` / `rgpu logs x` | list jobs / read or follow a log |
| `rgpu stop x` / `rgpu attach x` | stop a job / print the SSH attach command |
| `rgpu pull <path>` / `rgpu verify <path>` | fetch an artifact / check size + sha256 |
| `rgpu close` | close the control connection; tmux jobs keep running |

`rgpu job --gpu 0` (or `0,1`) only sets `CUDA_VISIBLE_DEVICES`. It does not
choose a card for you — inspect `nvidia-smi` and decide.

## Project semantics stay yours

`rgpu` deliberately does **not** assume a framework, an environment manager, a
GPU vendor, or an output layout.

| The skill does not decide | You decide |
|---|---|
| conda vs uv vs venv vs docker | put the activation in the command or `--script` |
| which GPU is free | read `nvidia-smi`, then pass `--gpu` |
| where checkpoints go | `outputs/`, `runs/`, `checkpoints/`, anything |
| what a checkpoint means | run your own `torch.load` / validation command |
| dataset download tool | `hf`, `git`, `curl`, the project's script |
| scheduler | direct SSH; submit to Slurm with `rgpu run "sbatch ..."` |

## Supported agents

| Agent | Project folder | User folder |
|---|---|---|
| Claude Code | `.claude/skills/` | `~/.claude/skills/` |
| Codex | `.agents/skills/` | `~/.agents/skills/` |
| Cursor | `.agents/skills/` or `.cursor/skills/` | `~/.cursor/skills/` |
| Gemini CLI | `.agents/skills/` or `.gemini/skills/` | `~/.gemini/skills/` |
| OpenCode | `.agents/skills/`, `.claude/skills/`, `.opencode/skills/` | `~/.config/opencode/skills/` |
| GitHub Copilot | `.github/skills/` or `.agents/skills/` | `~/.copilot/skills/` |

`npx skills add` and `install.py --agent auto` handle these paths for you.

## Security

- The SSH password is used **once** to install a key. It is read from
  `RGPU_PASSWORD` or an interactive `getpass` prompt, and is never written to
  the registry, a log or the transcript.
- The first connection prints the server host-key fingerprint. Verify it against
  the provider console when renting a machine.
- `data/`, `logs/`, `.git/`, `.rgpu/`, virtualenvs, caches, `.env*`, `*.pem` and
  `*.key` are excluded from `push` by default.
- `stop`, `push --prune`, deleting remote files and large pulls ask for
  confirmation.
- The skill runs commands that your agent writes. Review them before running on
  a shared machine.

## FAQ

**Does it require NVIDIA / CUDA / PyTorch?**
No. `doctor` reports a GPU only if `nvidia-smi` exists. `--gpu` is optional and
only sets `CUDA_VISIBLE_DEVICES`; CPU-only and AMD hosts work too.

**Does it support Slurm?**
It is a direct-SSH runner, not a scheduler. Submit through Slurm with
`rgpu run "sbatch train.sbatch"`, then monitor with `rgpu run "squeue -u $USER"`.
Do not run training on a Slurm login node.

**Does it work on Windows?**
Yes. Windows uses `tar` over SSH; Linux/macOS/WSL use `rsync` when available.

**Can I use several servers?**
Yes. Hosts live in a global registry; each project selects one with
`rgpu use <alias>` or `.rgpu/config.json`.

**Where do datasets live?**
On the server, under the project's `data/`. They are never pushed or pulled by
default.

**How is this different from `remote-gpu-trainer`?**
That project targets rented cloud GPUs (billing, spot, teardown). `rgpu` targets
a server you already have. The resume/smoke/log principles were inspired by it.

**Can I use the CLI without an agent?**
Yes. `scripts/rgpu.py` is a standalone Python CLI with no required third-party
packages.

## Development

```bash
python -m py_compile skills/remote-gpu/scripts/*.py
python -m unittest discover -s tests
python install.py --global --dry-run
```

Manual regression scenarios live in
[`skills/remote-gpu/evals/cases.md`](skills/remote-gpu/evals/cases.md).

## Credits

- The Agent Skill format follows the open [Agent Skills](https://agentskills.io)
  standard and the [`skills`](https://github.com/vercel-labs/skills) CLI.
- Resume, smoke-test and artifact-verification ideas were inspired by
  [Hanyuyuan6/remote-gpu-trainer](https://github.com/Hanyuyuan6/remote-gpu-trainer)
  (MIT).

## License

MIT — see [LICENSE](LICENSE).
