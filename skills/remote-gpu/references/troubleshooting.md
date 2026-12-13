# Troubleshooting

## SSH and daemon

| Symptom | Cause / fix |
|---|---|
| `Could not resolve hostname ...` | Alias typo or the host is not in `~/.ssh/config`. Check `rgpu host list` / `ssh -G <alias>`; alias matching is case-sensitive. |
| `Permission denied (publickey)` | Key/agent not available. Run `ssh -o BatchMode=yes <alias> true`; fix `~/.ssh/config` or configure it with `rgpu host add`. |
| `Host key verification failed` | Connect once manually and confirm the fingerprint, or let `rgpu host add` add it with `accept-new`. Do not blindly delete `known_hosts`. |
| Passwordless SSH fails, no key | Run `rgpu host add ...` with `RGPU_PASSWORD` set, run it in a terminal so it can prompt, or pass `--identity-file` with a working key. |
| `password authentication failed` | Wrong password, wrong user, or password login disabled on the server. Verify the details; if password auth is disabled, use a key or ask the admin. |
| `RGPU_PASSWORD` missing | The password env var was not set and stdin is not a TTY (so `rgpu` cannot prompt). Set it through the agent's private input, or use `--password-env`. |
| `Host <alias> already exists in ~/.ssh/config` | `host add` will not duplicate a `Host` block. Choose another alias or fix the existing block manually. |
| `paramiko is required` | `python -m pip install paramiko` in the Python that runs `rgpu`. |
| Direct mode SSH fails | Check `hosts` entry: `ssh_mode: direct`, hostname/port/user/key. Test with `rgpu host test <alias>`. |
| Key has a passphrase / BatchMode fails | `host add` cannot type a passphrase. Load the key into ssh-agent, use an unencrypted key, or provide the password so `host add` installs a generated key. |
| `daemon failed to start` | Read `.rgpu/daemon.log`; usually SSH auth, missing remote dir, or a stale session. |
| `not running` after a reboot | Expected. Run `rgpu open`. tmux jobs on the server are unaffected. |
| `ssh is not connected` + `dead` | Reconnect window expired. `rgpu close` then `rgpu open`. |
| Daemon port conflict / firewall | It binds `127.0.0.1` only. Check security software; read `daemon.log`. |
| Stale `session.json` | `rgpu close`, or delete `.rgpu/session.json` when no daemon is running, then `rgpu open`. |
| `busy` / shell blocked | A foreground `rgpu run` is still executing. Use `rgpu wait <id>`; if it is a runaway command, `rgpu close` then `rgpu open` (the foreground command dies with that shell; tmux jobs survive). Use `job` for long work. |

The daemon log is the first place to look:

```powershell
Get-Content .rgpu\daemon.log -Tail 80
```

## Transport

| Symptom | Fix |
|---|---|
| `rsync was requested but is not installed locally` | On Windows use `--transport tar` or run from WSL. |
| `rsync: command not found` (remote) | Ask before installing; `apt-get install -y rsync`. |
| `gzip: stdin: unexpected end of file` | The stream was truncated (often a dropped link). Re-run `rgpu push`; tar overlays, rsync resumes. |
| `tar: Child returned status 1` | Same: re-run; check `df -h`/`df -i`; check the remote path is writable. |
| `push` is slow | It is a full tar on Windows. Code trees are small; exclude caches with `.rgpuignore`. |
| `Permission denied` on extraction | Remote dir ownership/permissions. Check `ls -ld`; do not chmod other users' files. |
| `--prune` refused | It is rsync-only and needs `--yes`; run `--dry-run` first. |
| CRLF errors in `.sh` (`$'do\r'`) | Add `*.sh text eol=lf` to `.gitattributes`, or `sed -i 's/\r$//'` on the server. |

## Environment

| Symptom | Fix |
|---|---|
| `conda: command not found` | Activate conda explicitly: `source /path/to/miniconda3/etc/profile.d/conda.sh && conda activate <env>` in the command or `--script`. |
| `ModuleNotFoundError` | Wrong env. Activate the project environment in the command/script, and check with `rgpu run "python -c 'import ...'"`. |
| `torch.cuda.is_available()` is False | No GPU visible / wrong env / driver issue. Run `nvidia-smi`; check `CUDA_VISIBLE_DEVICES`. |
| `conda run` hangs | Use `source .../conda.sh && conda activate` instead. |
| `head -5` / `tail -5` errors | Use `head -n 5` / `tail -n 5` on this image. |

## Jobs

| Symptom | Fix |
|---|---|
| Job exits within 3 seconds | Read `logs/<name>.log`; usually import, path, env, or command error. |
| `tmux: command not found` | Install tmux on the server (ask first) or the CLI falls back to `setsid`/`nohup`. |
| `tmux session already exists` | A previous job with the same name is still running or stale. `rgpu jobs`; `rgpu stop <name>` after confirmation. |
| Remote dir belongs to another local project | Remote names are 1:1 with local folder names. Rename one local folder; do not merge or reuse the remote dir. |
| No exit marker after a crash | The job was killed externally or the script died before the marker. Treat status as unknown, not success. |
| `rgpu stop` leaves the session | Wait a few seconds; check `tmux ls`; kill only your own session. |
| Job is running but `jobs` says unknown | Log has no exit marker and the process is gone. Inspect the log and `nvidia-smi`. |
| GPU OOM | Pick a card with more free memory (`--gpu N`), lower batch size, or use grad accumulation. |

## Disk and data

| Symptom | Fix |
|---|---|
| Disk full during download | `df -h`, `du -sh data/*`; ask before deleting; choose another disk or project. |
| `No space left on device` but `df -h` is fine | Inodes exhausted: `df -i`; remove many small files with confirmation. |
| Dataset missing | Check `data/` on the server (a sibling of `source/`); download jobs may have failed. |
| `source` missing / old code at project root | Re-run `rgpu ensure` and `rgpu push`; old root files are not moved automatically. Remove them after confirming. |
| Pull is too large | `rgpu pull` asks above `pull_confirm_mb` (default 2048 MB). Pull only metrics/logs, not full datasets. |

## Clock and timestamps

Local and server clocks may differ by 1–2 minutes. `started_at` in
`.rgpu/jobs.json` is local time; `START` in the server log is server time. Do
not use the difference to judge whether a job is hung. Use log growth and GPU
usage instead.

## When in doubt

1. `rgpu status`
2. `rgpu doctor`
3. `rgpu jobs`
4. `rgpu logs <name> --tail 100`
5. `.rgpu/daemon.log`

Do not delete `.rgpu/`, project output dirs, or `data/` to "reset" a problem
without confirming with the user.
