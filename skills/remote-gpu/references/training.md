# Long jobs and training

## Preflight

Before a long run:

1. `rgpu doctor` — host, tools, disks, GPUs, `source/`/`data/`/`logs/`.
2. Code pushed: `rgpu push` exits 0.
3. Data exists on the server under `data/`; check free space.
4. The project environment works (`rgpu run "python -c 'import ...'"` or the
   project's own check).
5. A smoke run completes: tiny data, 1–2 iterations, logger off.

Cheap checks first. A missing import or a path error should not be discovered
after 30 minutes of compute.

## Job wrapper

`rgpu job` writes a small wrapper:

```text
<remote_root>/<project>/.rgpu/jobs/<name>.sh
```

It:

1. `cd` to `<remote_root>/<project>/source`.
2. Exports `CUDA_VISIBLE_DEVICES` if `--gpu` was passed.
3. Runs the command, or the script passed with `--script`.
4. Appends `__RGP_EXIT__ <code>` and exits with that code.

stdout/stderr go to `logs/<name>.log`. Environment activation is yours: put it
in the command or in `--script`. Do not edit the wrapper while the job is
running; launch a new name instead.

## Output layout

**`rgpu` does not prescribe an output layout.** There is no required `runs/`,
`metrics.json` or `best.pth`. Decide with the project, for example:

```text
outputs/<name>/        # generic outputs
checkpoints/<name>/    # model checkpoints
results/<name>/        # metrics, tables, images
source/...             # if the project expects outputs next to the code
```

Pull only what you need:

```powershell
rgpu pull logs/<name>.log --yes
rgpu pull outputs/<name> --yes
rgpu pull checkpoints/<name>/latest.pt --yes
```

Paths passed to `pull`/`verify` are relative to the project root, not `source/`.

## Checkpoints and resume (if applicable)

- Save to a durable project directory, not `/tmp`.
- Keep a `latest` checkpoint for resume and a `best` checkpoint for selection;
  avoid an unbounded per-iteration checkpoint tree.
- Make the command load the latest checkpoint unconditionally on startup if the
  project supports resume.
- Test resume once: stop the job, relaunch with the same name/config, confirm
  the step counter continues.
- `rgpu verify <path>` checks size + sha256. For a real PyTorch load test, run
  it as a project command (see `examples.md`); for multi-GB checkpoints use
  size/sha256 only or verify on a machine with enough RAM.

## Monitoring

- `rgpu jobs` — live state from tmux and the log's exit marker.
- `rgpu logs <name> --tail 100`.
- `rgpu logs <name> --follow --timeout 120` for a bounded stream.
- The exit marker is authoritative: `__RGP_EXIT__ 0` = success.
- A tmux session that disappears without an exit marker was killed externally;
  treat the result as unknown, not success.
- `rgpu stop <name>` sends Ctrl-C, then kills the session. Use it only for your
  own jobs.

## Common failures

| Symptom | Check |
|---|---|
| dies within seconds | log tail: missing env, bad path, import error, command typo |
| out of memory | host/GPU memory, batch/worker size, `--gpu` choice |
| no progress / stalled | process list, log mtime, CPU/GPU usage |
| output missing | disk full, wrong output path, script crashed before save |
| loss NaN / divergence (DL) | precision, LR, warmup, data ranges |
| DDP/FSDP hang (DL) | rank logs, `torchrun` args, one-rank divergence |

Keep the log and the hidden wrapper with the job. They are the evidence for
what was actually executed.
