# Persistent SSH protocol

## Why a daemon

Windows OpenSSH 9.5 does not support `ControlMaster` connection multiplexing.
Calling `ssh host "cmd"` for every step also loses `cd`, exported variables and
the activated conda environment. `rgpu` therefore keeps one local daemon per
project. The daemon owns exactly one `ssh` child and one remote `bash`; the CLI
talks to the daemon over a localhost socket.

```text
rgpu CLI  --JSON/127.0.0.1-->  daemon  --stdin/stdout-->  ssh  -->  bash
```

## Host selection

- The project config selects an alias (`host`); otherwise the global
  `default_host` is used.
- Connection details come from the `hosts` registry in the global config
  (`~/.config/rgpu/rgpu.json`, or `%APPDATA%\rgpu\rgpu.json` on Windows)
  and/or `~/.ssh/config`.
- `ssh_mode: alias` uses `ssh <alias>`; `ssh_mode: direct` builds
  `ssh -p <port> -i <key> <user>@<hostname>`. Both use the same keepalive args.
- The daemon starts in `<remote_dir>/source` and stores the resolved
  host/remote_dir in `.rgpu/session.json`.
- `rgpu host add` can install a key with a password (via `paramiko`) and write
  an SSH config block; see `references/hosts.md`.

## Startup

The daemon runs:

```text
ssh -T -o BatchMode=yes -o ConnectTimeout=10 \
    -o ServerAliveInterval=20 -o ServerAliveCountMax=6 \
    -o LogLevel=ERROR <host> bash --noprofile --norc
```

Preamble:

```bash
export LANG=C.UTF-8
export LC_ALL=C.UTF-8
export TERM=dumb
umask 022
cd <remote_dir>/source || echo __RGP_CD_FAIL__
echo __RGP_READY_<nonce>__
```

Everything before `READY` is treated as connection noise. A `cd` failure is
reported by `rgpu open` / `rgpu status`.

## Command framing

Each command is base64-encoded and sent as one shell line:

```bash
printf '\n__RGP_<nonce>_<seq>_BEGIN__\n'
eval "$(printf %s '<base64>' | base64 -d)" </dev/null
printf '\n__RGP_<nonce>_<seq>_END__ %s\t%s\n' "$?" "$PWD"
```

- The same bash runs every command, so `cd`, `export` and `conda activate`
  persist across CLI calls.
- `</dev/null` prevents a command from consuming the next command's bytes.
  Commands that need input must use a here-doc inside the command string.
- The END line carries the exit code and the new `$PWD`; the daemon restores
  the working directory after a reconnect.
- The nonce makes accidental marker collisions practically impossible.

## Timeout and `wait`

`rgpu run` sends a timeout (default 120s). On timeout the daemon stops
streaming but keeps reading the command. The CLI prints `[still running] id=N`;
`rgpu wait N --timeout S` attaches to the same command and prints the remaining
output. The command is not killed.

For anything longer than a couple of minutes use `job` instead. Those
launch tmux and return immediately.

## Reconnect

- `ServerAliveInterval=20`, `ServerAliveCountMax=6` detects a dead link in
  about two minutes.
- On EOF the daemon marks the connection lost, fails the active command with
  `lost`, and retries for `reconnect_minutes` (default 10) with exponential
  backoff.
- On success it restores the last `$PWD` if it still exists. tmux jobs are
  unaffected because they are owned by the remote tmux server.
- After the reconnect window expires, `status` reports `dead`; run
  `rgpu open` to start a fresh connection.

## Socket API

The daemon binds `127.0.0.1:<random>` and writes `.rgpu/session.json`:

```json
{
  "pid": 1234,
  "port": 54321,
  "token": "...",
  "nonce": "...",
  "host": "gpu2",
  "remote_dir": "/data/work/myproj",
  "started_at": "...",
  "version": "0.2.1"
}
```

Requests are one JSON object per line, authenticated with the token. Ops:

| op | Purpose |
|---|---|
| `ping` | liveness |
| `status` | connected, cwd, active command, reconnect count |
| `run` | execute a command; streams `start`, `chunk`, `end` / `timeout` |
| `wait` | attach to a running/timed-out command |
| `put` | write a small file (<2 MB) under the remote project dir |
| `close` | stop the daemon and ssh child |

`put` is used for the job wrapper and similar small control files. It
does not replace `push` for a code tree.

## Limitations

- No PTY. Full-screen programs (`vim`, `top`), password prompts and anything
  requiring a terminal do not work. Use `rgpu attach` from a real terminal.
- Commands must not read from stdin. Use a here-doc inside the command text.
- A command that runs `exit` kills the remote bash; the daemon reconnects.
- One command at a time per project. A second `run` while one is active returns
  `busy`.
- `put` is capped at 2 MB. Large files go through `push`/`pull`.
- Output is capped at 8 MB per command; read large files with `tail`/`head`
  instead of `cat`.

## Security

- The socket binds only to `127.0.0.1` and requires a random token stored in
  `.rgpu/session.json`.
- `.rgpu/` must stay out of git. It contains the token, session paths and logs.
- Commands are logged to `.rgpu/logs/`; never put secrets in `rgpu run`.
- The daemon relies on the user's existing `~/.ssh/config` and key. It does not
  store credentials.
