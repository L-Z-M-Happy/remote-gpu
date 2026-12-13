# Datasets

## Location and disk

```text
<remote_dir>/data/<dataset-name>/
```

`rgpu run` and `rgpu job` start in `<remote_dir>/source`; `data/` is its
sibling at `<remote_dir>/data`, so use `../data` or an absolute path. Keep
caches there too:

```bash
export HF_HOME="$PWD/../data/.hf"
export TORCH_HOME="$PWD/../data/.torch"
```

Check:

```bash
df -h .
df -i .
du -sh ../data/*
```

Inodes matter as much as bytes. A shared disk may be nearly full.

## Download as a job

A download is a long task; run it under a scheduler:

```powershell
rgpu job --name data-<name> --gpu none -- `
  "export HF_HOME=$PWD/../data/.hf && `
   python -m pip install -U huggingface_hub && `
   hf download <repo> --local-dir ../data/<name>"
```

Or use the project's own downloader:

```powershell
rgpu job --name data-<name> -- "python scripts/download.py --root ../data/<name>"
```

For Slurm/Kubernetes, use the same command with `--scheduler sbatch` or
`--scheduler k8s` and the scheduler's options. The dataset must land on the
shared filesystem/PVC that the job can see.

## Never sync datasets

`data/` is excluded from `push` and never pulled by default. Do not copy a
dataset from local. If the server has no direct internet access, download on a
machine that does and copy it to the server out of band; `rgpu` is not a
dataset transfer tool.

## Tokens and gated datasets

Keep the token in a server-side file with `chmod 600`, not in the command line.
Ask the user to enter it through a private prompt, or run this interactively so
the value is not echoed into the transcript:

```bash
mkdir -p ~/.config/<project>
read -r -s -p "Token: " TOKEN
printf '%s\n' "$TOKEN" > ~/.config/<project>/env
unset TOKEN
chmod 600 ~/.config/<project>/env
```

Source it in the job command or in the `--script`:

```bash
source ~/.config/<project>/env
```

Never put the token in `rgpu run`, a job name, a log line or the repository.
`rgpu run` archives command text.

## Cache hygiene

- Point `HF_HOME`, `TORCH_HOME`, `TRANSFORMERS_CACHE`, `PIP_CACHE_DIR` at
  `../data/.cache` if the project supports it.
- Delete only your own stale caches; ask before removing anything shared.
- A failed download can leave a partial directory. Re-run with the tool's
  resume flag rather than starting from zero.
