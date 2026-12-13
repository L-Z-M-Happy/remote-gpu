<div align="center">

# remote-gpu

**Keep code local. Run GPU experiments on a remote Linux server.**

A small Agent Skill: one Markdown contract, one sync helper, no daemon.

</div>

---

## What it does

- Syncs local code into `<remote_root>/<project>/source/`.
- **Local deletions propagate** to the remote `source/`.
- Keeps `data/`, `logs/` and project-defined outputs on the server, outside
  the mirrored `source/`.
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

`source/` is an exact mirror. Anything created there that does not exist
locally is deleted by the next sync; write results to `../outputs` or list the
path in `.rgpuignore`.

`.rgpu/jobs/<job>.json` records `job`, `pid`, `pgid`, `process_group`,
`script`, `log`, `gpu` and `started_at`. `SKILL.md` defines the schema; read it
with `cat` instead of grepping for `"pid"`.

## Optional helper examples

- `examples/pick_gpu.sh` — print the GPU with the most free memory.
- `examples/launch_job.sh` — pick a GPU, start `setsid nohup`, write job metadata.
- `examples/job_status.sh` — show status/logs, or stop a job.
- `examples/run_exp.sh` — project-side experiment template.

These are reference templates, not a fixed workflow. The agent generates the
launcher and status commands that fit the project; the metadata schema and
safety rules in `SKILL.md` still apply.

## Install

```bash
npx skills add L-Z-M-Happy/remote-gpu
```

Or copy this repository's `SKILL.md`, `scripts/`, `examples/` and `tests/` into
your agent's skill folder.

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

# 5. Choose the Python environment
#    If you did not name one, the agent lists `conda env list` or offers to
#    install Miniconda. Do not default to base/myenv.

# 6. Launch a background experiment
ssh gpu2 'cd /data/work/<project>/source && \
  mkdir -p ../logs/exp1 && \
  PYTHON=<absolute-python> CUDA_VISIBLE_DEVICES=<index> setsid nohup bash run_exp.sh \
  > ../logs/exp1/train.log 2>&1 < /dev/null & \
  echo $!'
```

Record the returned PID, its PGID, `process_group`, `script`, `log`, `gpu` and
start time in `.rgpu/jobs/exp1.json` (schema in `SKILL.md`). Or use
`examples/launch_job.sh`, which does that in one step.

## What the agent does

The agent reads `SKILL.md` and executes normal SSH commands:

- asks for host/port/user/password when passwordless SSH is missing;
- runs `scripts/sync.py` before an experiment;
- checks `nvidia-smi` and chooses the card with the most free memory;
- asks which Python environment to use, listing conda environments or offering
  Miniconda when none exists;
- launches `nohup`, writes `.rgpu/jobs/<job>.json`;
- checks `ps`, `tail`, `nvidia-smi`, `ls`;
- stops with `kill`;
- pulls only the outputs the user needs.

## Requirements

- Local: Python 3.9+, OpenSSH, `tar` (Windows 10+ ships it).
- Remote: Linux, `bash`, `tar`, `nvidia-smi` for NVIDIA GPUs. `conda` is
  optional; Miniconda can be installed after asking.
- No third-party Python packages.

## Tests

```bash
python -m unittest discover -s tests
```

- `tests/test_skill.py` — sync validation, exclude rules, marker/adopt, dry-run.
- `tests/test_helpers.py` — helper execution against `tests/fake_ssh.py`:
  CRLF metadata, PGID mismatch, orphan groups, duplicate jobs, launch.
- `tests/test_sync_e2e.py` — real filesystem plus fake ssh: deletion
  propagation, dry-run, file↔directory changes.

The helper tests need Git Bash on Windows and are skipped when no usable bash
is found. `tests/fake_ssh.py` is a test double, not part of the skill.

## License

MIT — see [LICENSE](LICENSE).

