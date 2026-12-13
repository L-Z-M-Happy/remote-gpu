# Host profile example (template)

> This is an optional template, not a default and not read by the code. It shows
> the kind of host facts worth recording after a first connection. Replace every
> value with your own. Never commit real credentials, private keys or internal
> addresses to a public repository.

Measured on `<date>`. Re-run `rgpu doctor` after changes; do not treat these
values as permanent.

## Connection

| Field | Value |
|---|---|
| SSH alias | `<alias>` (aliases are case-sensitive) |
| HostName | `203.0.113.10` (documentation address) |
| Port | `22` |
| User | `<user>` |
| Identity | `~/.ssh/id_ed25519_rgpu_<alias>` |
| Auth | key, `BatchMode=yes` works |

## Remote layout

| Field | Value |
|---|---|
| Work root | `/data/work` |
| Existing projects | `<project-a>`, `<project-b>` |
| Project dir rule | `/data/work/<local project root folder name>`, exact 1:1; created automatically when missing |
| Marker | `.rgpu-remote.json` in each project dir; mismatch means stop |

## Hardware and OS

| Item | Value |
|---|---|
| Hostname | `<hostname>` |
| OS | Ubuntu `<version>`, kernel `<version>`, x86_64 |
| GPU | `<count>`× `<model>`, `<memory>` MiB each |
| GPU sharing | shared / exclusive; check free memory before launching |
| Disk | `<mount>`, `<total>` total, `<free>` free, `<percent>` used |
| Inodes | `<percent>` used |

## Software

| Tool | Value |
|---|---|
| conda | `<path>` (optional) |
| Python | `<path>`, `<version>` |
| Framework | `<name/version>` (optional) |
| tmux | `<version>` |
| rsync | `<version>` |
| git / curl / wget | available / missing |

## Quirks

- **Alias case**: use the exact `Host` entry.
- **Clock skew**: local and server clocks may differ; do not compare
  `started_at` with the server `START` line as if they shared a clock.
- **`head -5` / `tail -5`**: some minimal images reject the short form. Use
  `head -n 5` / `tail -n 5`.
- **`conda run`**: unreliable on some hosts; prefer
  `source .../conda.sh && conda activate`.
- **Shared machine**: other users may run jobs. Do not kill processes that are
  not yours, and clean up only your own directories.
- **Disk pressure**: check `df -h` and `df -i` before large downloads.
- **Containers**: container-local paths may not survive a restart. Keep code
  and results under the configured remote root.
