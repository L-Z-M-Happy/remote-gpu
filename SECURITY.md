# Security

## Reporting

Open a private security advisory on GitHub, or email the maintainer listed in
the repository profile. Do not open a public issue for a vulnerability that
could expose credentials or a host.

## Threat model

`rgpu` is a convenience layer around `ssh`, `tar`/`rsync`, `tmux` and Python.
It runs commands that you or your agent write, on a server you choose. It is not
a sandbox and does not try to be one.

- **Review commands before running them on a shared machine.** The skill can
  delete remote files if the agent writes such a command.
- **The SSH password is one-time.** It is read from `RGPU_PASSWORD` or an
  interactive `getpass` prompt, used to append a public key to
  `authorized_keys`, and never written to the host registry, a log or the
  transcript.
- **The host key is accepted on first use.** The SHA256 fingerprint is printed.
  Verify it against the provider console when renting a machine.
- **Secrets in the project are excluded from sync by default** (`.env*`,
  `*.pem`, `*.key`), but `.rgpuignore` is the final authority. Check it before
  pushing a repository that contains credentials.
- **Remote job logs can contain secrets** if your training script prints them.
  Treat `logs/` and pulled artifacts as sensitive.

## Supported versions

The `main` branch is the supported version. There are no maintained release
branches.
