<div align="center">

# remote-gpu

**Keep code local. Run GPU experiments on a remote Linux server.**

A small Agent Skill: one Markdown contract, one sync helper, no daemon.

</div>

---

## What it does

- Syncs local code into `<remote_root>/<project>/source/`.
- **Local deletions propagate** to the remote `source/`.
- Keeps `data/`, `logs/` and project-defined outputs on the server.
- Runs long experiments with `nohup`, records the PID and log path.
- Lets the agent inspect `ps`, `tail`, `nvidia-smi` and output files directly.
- Defaults to the GPU with the most free memory.
- Includes passwordless SSH setup instructions, including Windows.

It does **not** include a daemon, a scheduler abstraction, a host registry, a
manifest system, or a CLI. The only required script is `scripts/sync.py`;
`examples/` contains optional helper scripts.

## Remote layout

```text
<remote_root>/<project>/
├── source/              # code, sync target
├── data/                # datasets, never synced
├── logs/                # log tree, never synced
├── .rgpu/jobs/          # job metadata: PID, log path, GPU
└── .rgpu-remote.json    # project marker
```

`outputs/`, `checkpoints/`, `runs/`, `eval/`, etc. are project-defined. The
skill does not create or assume them.

## Optional helper examples

- `examples/pick_gpu.sh` — print the GPU with the most free memory.
- `examples/launch_job.sh` — pick a GPU, start `nohup`, write job metadata.
- `examples/job_status.sh` — show status/logs, or stop a job.
- `examples/run_exp.sh` — project-side experiment template.

They are reference helpers for bash/WSL/Git Bash; the agent can also use the
inline commands in `SKILL.md`.

## Install

```bash
npx skills add L-Z-M-Happy/remote-gpu
```

Or copy this repository's `SKILL.md`, `scripts/` and `examples/` into your
agent's skill folder.

## Quick start

Set `SKILL_DIR` to the folder containing this repository's `SKILL.md`.
Run the commands from the project root, or pass `--project <path>` to
`sync.py`.

```bash
# 1. Configure the host once
#    See SKILL.md for ssh-keygen / ssh-copy-id / ~/.ssh/config.

# 2. Tell sync.py where the project goes
mkdir -p .rgpu && cat > .rgpu/config.json <<'EOF'
{"host": "gpu2", "remote_root": "/data/work"}
EOF

# 3. Preview and sync
python "$SKILL_DIR/scripts/sync.py" --dry-run
python "$SKILL_DIR/scripts/sync.py"

# 4. Pick the GPU with the most free memory
ssh gpu2 "nvidia-smi --query-gpu=index,memory.free --format=csv,noheader,nounits"

# 5. Launch a background experiment
ssh gpu2 'cd /data/work/<project>/source && \
  mkdir -p ../logs/exp1 && \
  CUDA_VISIBLE_DEVICES=<index> nohup bash run_exp.sh \
  > ../logs/exp1/train.log 2>&1 & \
  pid=$!; \
  printf "{\"job\":\"exp1\",\"pid\":%s,\"log\":\"logs/exp1/train.log\",\"gpu\":\"<index>\"}\n" \
    "$pid" > ../.rgpu/jobs/exp1.json'
```

## What the agent does

The agent reads `SKILL.md` and executes normal SSH commands:

- asks for host/port/user/password when passwordless SSH is missing;
- runs `scripts/sync.py` before an experiment;
- checks `nvidia-smi` and chooses the card with the most free memory;
- launches `nohup`, writes `.rgpu/jobs/<job>.json`;
- checks `ps`, `tail`, `nvidia-smi`, `ls`;
- stops with `kill`;
- pulls only the outputs the user needs.

## Requirements

- Local: Python 3.9+, OpenSSH, `tar` (Windows 10+ ships it).
- Remote: Linux, `bash`, `tar`, `nvidia-smi` for NVIDIA GPUs.
- No third-party Python packages.

## Tests

```bash
python -m unittest discover -s tests
```

The shell syntax check runs on Linux/macOS; on Windows it is skipped (run
`bash -n examples/*.sh` in WSL/Git Bash manually).

## License

MIT — see [LICENSE](LICENSE).

