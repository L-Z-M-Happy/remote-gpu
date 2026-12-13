# Changelog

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
