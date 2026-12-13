# Datasets on the server

## Rule

Datasets are downloaded **on the server**, into the project's `data/`
directory. They are never downloaded locally or uploaded from local. Check the
host's free space and inodes before every large download; shared disks can be
nearly full.

## Location and disk

```text
<remote_dir>/data/<dataset-name>/
```

`rgpu job` commands run in `<remote_dir>/source`; `data/` is its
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

`df -i` matters: the disk can run out of inodes before bytes.

## Download as a detached job

Downloads often take longer than the 2-minute control timeout. Use a job:

```powershell
python $R job --name data-<name> --gpu none -- `
  "export HF_HOME=$PWD/../data/.hf && \
   python -m pip install -U huggingface_hub && \
   hf download <repo> --local-dir ../data/<name>"
```

Or, if the project already has the tool:

```powershell
python $R job --name data-<name> --gpu none -- `
  "git clone <url> ../data/<name>"
```

Monitor:

```powershell
python $R logs data-<name> --tail 80
python $R logs data-<name> --follow --timeout 120
```

Prefer resumable tools:

- `hf download` (or `huggingface-cli download`) resumes partial files.
- `git clone --depth 1` for code/dataset repos when history is not needed.
- `wget -c` / `curl -C -` for direct files.
- Verify checksums when the source publishes one.

Do not `cat` a huge file into the control channel. Use `tail`, `head`, `wc`,
`du`, or `sha256sum`.

## Authentication

Some datasets need a HuggingFace or cloud token. Put it in a server-side file:

```bash
mkdir -p ~/.config/<project>
printf '%s\n' '<token>' > ~/.config/<project>/env
chmod 600 ~/.config/<project>/env
```

Source it in the job command or in the `--script`:

```bash
source ~/.config/<project>/env
```

Never put the token in `rgpu run`, a job name, a log line or the repository.
`rgpu run` archives command text.

## Avoid duplicate copies

- One canonical copy under `data/`; symlink it into other projects if needed.
- Do not copy a dataset into every experiment/output directory.
- Do not pull a dataset to local for inspection. Run `du`, `find`, `head`, or a
  small Python script on the server instead.
- Ask before deleting a dataset or an old run directory; it may belong to
  another user or another project.
