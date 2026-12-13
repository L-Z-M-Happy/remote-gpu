# Hosts and passwordless SSH

The server is always chosen by the user. Nothing defaults to a particular alias.

## Where hosts live

Global registry (Linux/macOS): `~/.config/rgpu/rgpu.json`
Global registry (Windows): `%APPDATA%\rgpu\rgpu.json`
Legacy `~/.config/opencode/rgpu.json` is read automatically for migration.

```json
{
  "hosts": {
    "gpu2": {
      "alias": "gpu2",
      "hostname": "203.0.113.12",
      "port": 22,
      "user": "root",
      "identity_file": "C:/Users/me/.ssh/id_ed25519_rgpu_gpu2",
      "ssh_mode": "alias",
      "remote_root": "/root/work"
    }
  },
  "default_host": "gpu2"
}
```

Project selection: `<project>/.rgpu/config.json`

```json
{
  "host": "gpu2",
  "remote_root": "/root/work"
}
```

`host` is the alias. Connection details come from the registry or from
`~/.ssh/config`. The project config only needs `host` if the global
`default_host` is not the one you want.

## First check: list and test

```powershell
python $R host list
python $R host test <alias>
```

`host list --test` (optional) runs `ssh -o BatchMode=yes <alias> true` for
every host; it can be slow with many entries. `host test <alias>` tests only
the chosen one. Statuses:

- `ok` — passwordless SSH works; use it.
- `FAIL` — no working key/agent; configure it (below).
- `ssh-config` — known only from `~/.ssh/config`; test it before use.

If the user already has a working host, select it and configure the project:

```powershell
python $R use <alias>
python $R setup --host <alias> --remote-root <path> --yes
```

## Passwordless already works

Do nothing extra. `rgpu` uses the existing key/agent/config. Select the host:

```powershell
python $R use <alias>
```

or per project:

```powershell
python $R setup --host <alias> --remote-root <path> --yes
```

## Passwordless does not work

Ask the user for these details in chat (never for the password):

- alias (e.g. `gpu2`)
- hostname or IP
- port (default 22)
- username
- remote root (e.g. `/root/work`)

Then:

### Case A: the user has a working private key

```powershell
python $R host add `
  --alias gpu2 `
  --hostname 203.0.113.12 `
  --port 22 `
  --user root `
  --identity-file C:\Users\me\.ssh\my_key `
  --remote-root /root/work
```

The command tests the key, optionally writes a `~/.ssh/config` block, and
stores the host entry.

### Case B: only a password is available

Use the agent's private secret input to set `RGPU_PASSWORD`, or run the
command in a terminal where `rgpu` can prompt with `getpass`. Never paste the
password into chat. Run:

```powershell
python $R host add `
  --alias gpu2 `
  --hostname 203.0.113.12 `
  --port 22 `
  --user root `
  --remote-root /root/work
```

What `host add` does:

1. Generates `~/.ssh/id_ed25519_rgpu_<alias>` if no `--identity-file` is given
   (no passphrase; `ssh-keygen`).
2. Connects with the password via `paramiko` (one time) and appends the public
   key to the remote `~/.ssh/authorized_keys` with `chmod 700/600`.
3. Writes a marked `~/.ssh/config` block (unless `--no-ssh-config` or
   `--ssh-mode direct`), backing up the old config.
4. Tests passwordless SSH.
5. Detects `$HOME` and stores the host entry in `rgpu.json`.

The password is read from the environment and is never written to a file, a
log or the chat. After this, `rgpu` and plain `ssh <alias>` work without a
password.

Agent invocation:

```text
action: secret.run
program: <python that runs rgpu>
args: [<skill>/scripts/rgpu.py, host, add, --alias, <alias>,
       --hostname, <host>, --port, <port>, --user, <user>,
       --remote-root, <path>]
inputs: [{ env: "RGPU_PASSWORD", label: "服务器密码" }]
```

The password goes in the private input, never in `args` or chat.

## Alias vs direct mode

- `ssh_mode: alias` (default): `host add` writes `~/.ssh/config`; `rgpu` uses
  `ssh <alias>`. Best when the user also wants to `ssh <alias>` manually.
- `ssh_mode: direct` / `--no-ssh-config`: no `~/.ssh/config` change; `rgpu`
  uses `ssh -p <port> -i <key> <user>@<hostname>`. Useful when the user does
  not want their SSH config modified.

## Selecting a host per project

```powershell
python $R use gpu2
```

This only writes `"host": "gpu2"` into the project's `.rgpu/config.json`.
Connection details and defaults remain in the global registry. After switching,
run `rgpu setup --host gpu2 --remote-root <path>` to refresh any
project-specific paths that belonged to the old host.

To switch back:

```powershell
python $R use gpu1
```

## Add an existing `~/.ssh/config` alias

If the alias is already in `~/.ssh/config` and works:

```powershell
python $R host add --alias gpu2 --force --remote-root /root/work
```

`host add` reads hostname/user/port/key via `ssh -G <alias>` and tests the
alias. No password is needed.

## Remove a host

```powershell
python $R host remove gpu2 --yes
```

To also remove the marked `~/.ssh/config` block:

```powershell
python $R host remove gpu2 --remove-ssh-config --yes
```

The command backs up `~/.ssh/config` before editing. It will not remove a
`Host` block that was not created by `rgpu` (no `# rgpu:<alias> begin` marker).

## Global default for all projects

```powershell
python $R setup --global --host gpu2 --remote-root /root/work --yes
```

This writes `default_host` and the host entry to the global registry. Each
project still gets its own `.rgpu/` state and its own remote folder name.

## Security notes

- The password is only used for the one-time key install. It is not stored.
- The generated key has no passphrase by default. If the user wants one, they
  should use their own key with `--identity-file` and an ssh-agent.
- The first connection accepts the server host key (paramiko `AutoAddPolicy`,
  then `StrictHostKeyChecking=accept-new`) and prints its SHA256 fingerprint.
  Verify it against the provider/console when the host is rented.
- `~/.ssh/config` is backed up before any edit.
- Do not put the password in a normal `rgpu run` command; it is logged.
