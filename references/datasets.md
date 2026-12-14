# Dataset transfer

Read this reference when a remote job needs a dataset. `data/` is a reserved
top-level directory; the dataset's name and internal layout come from the
source and project.

## Preferred route: download on the server

Check remote free space and connectivity before a large transfer. Try the
source the user or project specifies. If it fails due to a mirror or endpoint,
try a reasonable alternate source once. When outbound access is unavailable,
stop retrying and use the local fallback. Read-only checks can run directly;
approval is only needed before overwriting or deleting existing data.

Generate a small remote fetch script under hidden control state, such as
`.rgpu/jobs/<job>.sh`. It should:

1. use `set -e`/equivalent so an unsuccessful download cannot be reported as
   complete;
2. write the dataset under `<remote-project>/data/<dataset-name>/` and send
   progress/errors to a chosen path under `logs/`;
3. leave project-defined subdirectories and filenames unchanged unless the
   downloader itself requires a layout.

Start the script as a separate background process. Run `cd`, `mkdir`, and
validation in the foreground before the `&`, so `$!` refers to the downloader
process rather than a backgrounded chain of setup commands:

```bash
cd "$REMOTE_PROJECT" || exit 1
mkdir -p ".rgpu/jobs" "$(dirname "$LOG_PATH")" "data/$DATASET_NAME" || exit 1
process_group=false
pgid=""
if command -v setsid >/dev/null 2>&1; then
  setsid nohup bash ".rgpu/jobs/$JOB_NAME.sh" \
    > "$LOG_PATH" 2>&1 < /dev/null &
  pid=$!
  pgid=$(ps -o pgid= -p "$pid" 2>/dev/null | tr -d ' ')
  if [ "$pgid" = "$pid" ]; then process_group=true; fi
else
  nohup bash ".rgpu/jobs/$JOB_NAME.sh" \
    > "$LOG_PATH" 2>&1 < /dev/null &
  pid=$!
fi
```

Write the PID, verified PGID/process-group flag, and log path to
`.rgpu/jobs/<job>.json` after the launch command returns. Report only a PID
returned by the actual launch command. A script and a proposed command are not
evidence that a job started. Report the job name and log path; do not poll it
from the AI session.

## Fallback: download locally, then upload

Use this when the server cannot access the dataset source. Keep the local
download outside `source/`; `.rgpu/cache/` is excluded from sync. Create one
worker script that performs these steps in order:

1. download to `.rgpu/cache/<dataset-name>/`;
2. stop with a non-zero exit if the downloader fails or the expected payload is
   missing; validate known checksums or the expected manifest rather than merely
   finding a non-empty cache left by an earlier attempt;
3. only after success, upload to a unique staging location under remote `data/`;
4. verify the remote checksum or manifest before publishing it at the intended
   `<remote-project>/data/<dataset-name>/` location. Do not overwrite an existing
   dataset without approval. Stop non-zero on download, upload, or verification
   failure and retain the cache for retry. Do not launch upload as a separate
   job before download completion.

Before starting, check local free space and remote free space. If the remote
destination already contains files, inspect them and preserve them; do not
overwrite or remove them without the user's approval. Do not invent a dataset
URL, downloader, file name, PID, or status. If the source or command is missing
from the project and the user has not supplied it, ask for that specific input.

On a Linux client, prefer `rsync -avP` over SSH. It reports progress and keeps
partial files available for retry. If remote rsync is missing, install its
package with the remote package manager when root/sudo is available, then
verify it. On Windows, use rsync if the worker environment already provides it;
otherwise use Windows OpenSSH `scp` from the PowerShell worker. Use a tar stream
only when the worker runs in a POSIX shell. Do not add `--delete` to a dataset
transfer: remote-only files may be valuable.

Run the entire worker detached on the local machine and capture its stdout and
stderr in a task log. On POSIX:

```bash
nohup bash "$WORKER_SCRIPT" > "$LOCAL_LOG" 2>&1 < /dev/null &
pid=$!
printf 'pid=%s\nlog=%s\n' "$pid" "$LOCAL_LOG"
```

On Windows, use `Start-Process` with `-PassThru` and redirected stdout/stderr
to start the generated PowerShell worker without waiting for it. The worker
must check each downloader and transfer exit code before continuing.
Choose different files for stdout and stderr and create their parent directory
before launching. Persist the returned PID, both log paths, destination, and
worker path in local `.rgpu/` state so a later status request can find them.

```powershell
$shellPath = (Get-Process -Id $PID).Path
$arguments = '-NoProfile -File "' + $WORKER_SCRIPT + '"'
$process = Start-Process -FilePath $shellPath -ArgumentList $arguments `
  -RedirectStandardOutput $LOCAL_LOG -RedirectStandardError $ERROR_LOG -PassThru
"pid=$($process.Id) log=$LOCAL_LOG"
```

Use the PowerShell runtime that prepared the worker, so its commands and
modules are available in the child. Do not assume a separate legacy
`powershell.exe` installation exposes the same commands as `pwsh`.

Tell the user the local PID, local log, and remote destination, then return
control. Do not repeatedly check process state or tail the log. If another
requested step requires the dataset, report that it is waiting and resume only
when the user says the transfer is ready or asks for a status check.

Only report that the worker started after `nohup`/`Start-Process` actually
returns. A planned command does not prove the download or upload completed; say
it is running or pending, and claim completion or verification only after
checking the worker's actual exit/status evidence. An upload that failed or
has not passed verification is partial data; do not start a dependent workload
against it just because a directory exists.

Keep the local cache until the transfer has finished and the remote copy is
verified. For a single archive or file, compare SHA-256 checksums. For a
directory, compare a file manifest or use a checksum-capable sync preview.
Remove the local cache only after successful verification and when the user
asks for cleanup.

Never place a dataset under `source/`, put credentials in a worker or log, or
delete existing remote data to make room without the user's approval.

After a dataset is downloaded or published, refresh the local server profile
with `scripts/server_profile.py` so `.rgpu/server.md` reflects the updated
remote `data/` tree.
