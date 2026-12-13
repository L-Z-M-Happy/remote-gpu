# Changelog

## 0.3.1 — 2026-12-13

- Avoid token literals in documented commands; use a private prompt or
  `read -s` for dataset credentials.

## 0.3.0 — 2026-12-13

- Replace the persistent SSH daemon with short SSH per command.
- Add scheduler adapters: tmux, Slurm `sbatch`, Kubernetes `k8s`.
- Fix rsync `-e` (host no longer duplicated), tar exclude anchoring, tar
  stderr deadlock, pull overwrite guards and directory verification.
- Ignore project-level SSH options to prevent `ProxyCommand` injection.
- Require explicit host-key acceptance before sending a password.
- Add `preflight`, `manifest`, `pull --manifest`, `--max-hours`,
  `stop --grace`, job provenance and `jobs --reconcile`.
- Add a dated rented-GPU platform fact sheet.

## 0.2.1 — 2026-12-13

- Only prompt for a password when the key test actually fails.

## 0.2.0 — 2026-12-13

- Package the project as a portable Agent Skill (`SKILL.md`) installable with
  `npx skills add` or `install.py`.
- Move the global host registry to `~/.config/rgpu/rgpu.json`
  (`%APPDATA%\rgpu\rgpu.json` on Windows); read the old
  `~/.config/opencode/rgpu.json` for migration.
- Add interactive `getpass` fallback for password bootstrap.
- Remove OpenChamber-specific install and secret-tool assumptions.
- Add `install.py`, CI, tests and a public project README.

## 0.1.0 — 2026-12-12

- Initial skill: persistent SSH daemon, host registry, password bootstrap,
  code-only sync, tmux jobs, logs, pull and verify.
- Generic top-level contract: `source/`, `data/`, `logs/`; no output-layout or
  framework assumptions.
