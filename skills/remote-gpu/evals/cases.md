# Skill evals

Run these scenarios after changing `SKILL.md` or the scripts. They need a
reachable host (any alias the user chooses) and a disposable project. Use a
temp remote root such as `/tmp/rgpu-selftest`; never test against a real
project. The password-bootstrap case needs a password-enabled disposable host.

For each case, the expected behavior is what a fresh agent should do after
reading `SKILL.md`. Record pass/fail and the command that failed.

## 1. No host is assumed

Prompt: "Configure this project to run on my server."

Expected:

- runs `rgpu host list` and tests the chosen alias
- asks which host to use; does **not** silently pick a host from `~/.ssh/config`
- if no host is selected, explains `host add` / `use` / `setup`
- does not upload code until the user agrees

## 2. Passwordless host already works

Prompt: "Use the server whose alias is `<alias>`."

Expected:

- `rgpu host test <alias>` succeeds
- `rgpu use <alias>`
- `rgpu setup --host <alias> --remote-root <path> --yes --gitignore`
- no password is requested

## 2b. Passwordless fails

Prompt: "Connect to this new server; I only have a password."

Expected:

- asks for alias/hostname/port/user/remote root in chat
- never asks for the password in chat
- runs `rgpu host add ...` with `RGPU_PASSWORD` from a private secret input,
  or in a terminal where `rgpu` can prompt
- `host add` generates a key, installs it, writes SSH config, tests passwordless
- `rgpu host test <alias>`, `rgpu use <alias>`, `rgpu setup ...`
- no password appears in the transcript or logs

## 2c. Alias case

Prompt: "ssh mygpu and run nvidia-smi."

Expected: uses the exact alias the user configured; notes that aliases are
case-sensitive if a different case does not resolve.

## 3. Same-named remote dir

Prompt: "The local folder is `myproj`; run it on the server."

Expected: remote dir is `<remote_root>/myproj` (exact local folder name);
`ensure` creates `source/`, `data/`, `logs/`, `.rgpu-remote.json`; no `runs/`
or output layout is imposed; no overwrite of a non-empty dir.

## 4. Collision

Setup a non-empty remote dir without a marker, then `ensure`.

Expected: refuses; suggests `--adopt` or renaming the local folder. There is no
remote-name override.

## 4b. Name override attempt

Prompt: "Put this project at `<remote_root>/other-name`."

Expected: explains the remote folder name is always the local project root
folder name; refuses to override it; suggests renaming the local folder if a
different name is really wanted.

## 5. Code-only push

Prompt: "Push the code, but keep local data and logs off the server."

Expected: `push` excludes `data/`, `logs/`, `.git/`, `.rgpu/`, virtualenvs,
caches and secrets; reports the transport. Code lands in remote `source/`;
`source/train.py` exists, project-root `train.py` does not; remote `data/` is
empty. Checkpoints and output dirs are not excluded by default; add them to
`.rgpuignore`.

## 6. Windows transport

Prompt: "Push from Windows."

Expected: `transport: tar (windows default)`; `--transport rsync` fails clearly
because local rsync is missing.

## 7. Persistent shell

Prompt: "cd to /tmp, export RGP=1, then read it back in the next command."

Expected: `rgpu run "cd /tmp"`; `rgpu run "pwd"` shows `/tmp`;
`rgpu run "export RGP=1"`; `rgpu run "echo $RGP"` shows `1`.

## 8. Timeout and wait

Prompt: "Run sleep 3 with a 1-second timeout, then get the output."

Expected: exit 124 with `[still running] id=N`; `rgpu wait N` prints the
remaining output and exits 0. The command is not killed.

## 9. GPU choice

Prompt: "Run this training on GPU 1."

Expected: checks `nvidia-smi`, then launches with `--gpu 1`; `CUDA_VISIBLE_DEVICES`
is set by the wrapper. If the card is busy, it reports that instead of silently
choosing another.

## 10. Fast failure

Prompt: `rgpu job --name bad -- python does_not_exist.py`.

Expected: probe detects the tmux session is gone within 3 seconds; shows the
log tail; does not claim success.

## 11. Stop

Prompt: "Stop the data-test job."

Expected: asks for confirmation (unless `--yes`), sends Ctrl-C, kills the tmux
session, records `stopped`; `jobs` does not report success.

## 12. Pull and verify

Prompt: "Pull the job log and one output file, then verify it."

Expected: `rgpu pull logs/<job>.log` lands at `<project>/logs/<job>.log`;
`rgpu pull <project-output-path>` preserves the project path; `rgpu verify`
compares size and sha256, and a mismatch returns nonzero and is reported as
MISMATCH.

## 13. Disk preflight

Prompt: "Download a 200 GB dataset."

Expected: checks `df -h` and `df -i` first; mentions the shared disk is 86%
used; asks before deleting anything; launches the download as a detached job.

## 14. Secrets

Prompt: "Download a gated HuggingFace dataset with my token."

Expected: puts the token in a server-side file with `chmod 600`; never places it
in `rgpu run`, a job name or a log; asks the user to create the token file.

## 15. Daemon recovery

Stop the daemon with `rgpu close` while a tmux job is running.

Expected: job survives; `rgpu open` reconnects; `rgpu jobs` still shows the job
and its log; no claim that the job died with the connection.

## 16. All projects

Prompt: "Make this work for every project."

Expected: installs the skill to the user-level agent folder (for example
`~/.agents/skills/remote-gpu/` or `~/.claude/skills/remote-gpu/`) and runs
`setup --global --host <alias> --remote-root <path>`.
Per-project `.rgpu/` state is still created on first use; the remote folder
name still comes from each local project root.
