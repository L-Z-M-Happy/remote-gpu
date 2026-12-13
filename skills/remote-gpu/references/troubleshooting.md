# Troubleshooting

## SSH and host keys

| Symptom | Cause / fix |
|---|---|
| `Could not resolve hostname ...` | Alias typo or the host is not in `~/.ssh/config`. Check `rgpu host list` / `ssh -G <alias>`; alias matching is case-sensitive. |
| `Permission denied (publickey)` | Key/agent not available. Run `ssh -o BatchMode=yes <alias> true`; fix `~/.ssh/config` or configure it with `rgpu host add`. |
| `Host key verification failed` | The host key is not trusted. Run `rgpu host add` to scan it, verify the SHA256 fingerprint, then use `--trust-host-key` or `--accept-new-host-key`. |
| `REMOTE HOST IDENTIFICATION HAS CHANGED` | The server was rebuilt or the IP was reused. Confirm with the provider; remove only the stale known_hosts entry after verification. |
| Passwordless SSH fails, no key | Run `rgpu host add ...` with `RGPU_PASSWORD` set, run it in a terminal so it can prompt, or pass `--identity-file` with a working key. |
| `password authentication failed` | Wrong password, wrong user, or password login disabled on the server. Verify the details; if password auth is disabled, use a key or ask the admin. |
| `RGPU_PASSWORD` missing | The password env var was not set and stdin is not a TTY (so `rgpu` cannot prompt). Set it through the agent's private input, or use `--password-env`. |
| `Host <alias> already exists in ~/.ssh/config` | `host add` will not duplicate a `Host` block. Choose another alias or fix the existing block manually. |
| `paramiko is required` | `python -m pip install paramiko` in the Python that runs `rgpu`. |
| Direct mode SSH fails | Check the `hosts` entry: `ssh_mode: direct`, hostname/port/user/key. Test with `rgpu host test <alias>`. |
| Key has a passphrase / BatchMode fails | Load the key into ssh-agent, use an unencrypted key, or provide the password so `host add` installs a generated key. |

## Execution model

| Symptom | Cause / fix |
|---|---|
| `ModuleNotFoundError` in a later `rgpu run` | There is no persistent shell; activation did not carry over. Put it in `env_setup` or make the command self-contained. |
| `cd` did not persist | Same reason. `rgpu run "cd /tmp && ..."` is one command; the next call starts in `source/`. |
| Command timed out | The SSH command is killed locally; the remote process may still run. Use `rgpu job` for long work, or a scheduler. |
| `bash: line 1: ...` | The remote command is malformed or the path is wrong. Quote the command for the remote shell. |

## Schedulers

| Symptom | Cause / fix |
|---|---|
| `no supported scheduler found` | Install `tmux` or Slurm (`sbatch`), or use `--scheduler k8s` with `--image`/`--pvc`. |
| `sbatch: command not found` | Slurm is not on the host. Use `tmux`, or run on a Slurm submit node. |
| `sbatch failed: Invalid partition` | Pass `--partition` or `--sbatch-arg`; check `sinfo`. |
| `kubectl was not found locally` | Install `kubectl` and configure a kubeconfig; `k8s` uses the local client. |
| `kubectl apply` forbidden | Check namespace/RBAC/service account; pass `--namespace`/`--service-account`. |
| `k8s` job pending forever | Check PVC binding, image pull, GPU resource name, and namespace quota. |
| Job exited within 3 seconds | Read `rgpu logs <name> --tail 80`; the job record is kept as `failed` with its rc. |

## Jobs

| Symptom | Cause / fix |
|---|---|
| `job ... is already running` | Use another name, or `rgpu stop <name>` first. |
| `unknown job` | `rgpu jobs` or `rgpu jobs --reconcile`; the local registry may be missing. |
| `stop` leaves the process | tmux sends Ctrl-C and then kills the session; check `tmux ls`. For `sbatch`/`k8s`, check `squeue`/`kubectl get pods`. |
| status `unknown` | No exit marker and the scheduler no longer reports it. Inspect the log and the process; do not assume success. |
| log missing | The wrapper writes it; check the remote path and permissions (`umask 077`). |

## Sync and artifacts

| Symptom | Cause / fix |
|---|---|
| `rsync was requested but is not installed locally` | Use `--transport tar`, or install rsync / run from WSL. |
| `--prune requires --transport rsync` | tar is overlay-only; use rsync for prune. |
| `local target already exists` | Pull refuses to overwrite. Use `--force` or `--into <path>`. |
| `manifest` mismatch | The remote tree changed during/after pull, or the local copy is incomplete. Re-pull with `--force --manifest`. |
| `verify` exits 2 | A directory has no local copy; pass `--local-path` or pull it first. |
| Pull is too large | `rgpu pull` asks above `pull_confirm_mb` (default 2048 MB). Pull metrics/logs, not full datasets. |
| tar push does not delete removed files | tar is overlay-only. Use `--transport rsync --prune` or delete stale files explicitly. |

## Disk and timestamps

- Check `df -h .`, `df -i .`, `du -sh data/*` before downloading.
- Local and server clocks may differ. `started_at` is local; `START` in the log
  is server time. Do not use the difference to judge whether a job is hung.
- A full disk can kill a job without an exit marker; `jobs` reports `unknown`.

## When in doubt

1. `rgpu status`
2. `rgpu doctor`
3. `rgpu jobs`
4. `rgpu logs <name> --tail 100`
5. the remote log and the scheduler state (`tmux ls`, `squeue`, `kubectl get job`)
