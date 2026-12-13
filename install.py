#!/usr/bin/env python3
"""Install the remote-gpu Agent Skill into one or more agent skill folders.

Examples:
    python install.py --global
    python install.py --global --agent all
    python install.py --project . --agent claude
    python install.py --dest ~/.agents/skills
    python install.py --global --dry-run
    python install.py --global --uninstall
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SKILL_NAME = "remote-gpu"
SOURCE = ROOT / "skills" / SKILL_NAME

# agent key -> (project parent, global parent), both relative to their root
AGENTS = {
    "agents": (".agents/skills", "~/.agents/skills"),
    "codex": (".agents/skills", "~/.agents/skills"),
    "claude": (".claude/skills", "~/.claude/skills"),
    "opencode": (".opencode/skills", "~/.config/opencode/skills"),
    "cursor": (".agents/skills", "~/.cursor/skills"),
    "gemini": (".agents/skills", "~/.gemini/skills"),
    "copilot": (".github/skills", "~/.copilot/skills"),
}

# Directories that indicate an agent is present on this machine.
DETECT_GLOBAL = [
    ("claude", "~/.claude"),
    ("opencode", "~/.config/opencode"),
    ("cursor", "~/.cursor"),
    ("gemini", "~/.gemini"),
    ("copilot", "~/.copilot"),
    ("agents", "~/.agents"),
]
DETECT_PROJECT = [
    ("claude", ".claude"),
    ("opencode", ".opencode"),
    ("cursor", ".cursor"),
    ("gemini", ".gemini"),
    ("copilot", ".github"),
    ("agents", ".agents"),
]


def expand(path: str) -> Path:
    return Path(path).expanduser()


def resolve_targets(args) -> list[Path]:
    if args.dest:
        return [expand(args.dest) / SKILL_NAME]

    names: list[str] = []
    if args.agent == "all":
        names = list(AGENTS)
    elif args.agent == "auto":
        if args.project is None:
            for name, marker in DETECT_GLOBAL:
                if expand(marker).exists():
                    names.append(name)
        else:
            project = Path(args.project).resolve()
            for name, marker in DETECT_PROJECT:
                if (project / marker).exists():
                    names.append(name)
        if not names:
            names = ["agents"]
    else:
        names = [args.agent]

    targets: list[Path] = []
    seen: set[Path] = set()
    for name in names:
        project_parent, global_parent = AGENTS[name]
        if args.project is None:
            target = expand(global_parent) / SKILL_NAME
        else:
            target = Path(args.project).resolve() / project_parent / SKILL_NAME
        resolved = target.resolve() if target.exists() else target
        if resolved not in seen:
            seen.add(resolved)
            targets.append(target)
    return targets


def remove_path(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    else:
        shutil.rmtree(path)


def install_one(target: Path, args) -> None:
    if target.exists() or target.is_symlink():
        if not args.force:
            if args.dry_run:
                print(f"  exists         {target} (use --force)")
                return
            raise SystemExit(
                f"target already exists: {target}\n"
                "Re-run with --force to replace it."
            )
        if (
            not target.is_symlink()
            and target.is_dir()
            and not (target / "SKILL.md").exists()
        ):
            raise SystemExit(
                f"refusing to replace {target}: no SKILL.md found"
            )
        if not args.dry_run:
            remove_path(target)

    if args.dry_run:
        print(f"  would install  {target}")
        return

    target.parent.mkdir(parents=True, exist_ok=True)
    if args.link:
        try:
            os.symlink(SOURCE, target, target_is_directory=True)
            print(f"  linked         {target} -> {SOURCE}")
            return
        except OSError as exc:
            print(f"  link failed ({exc}); copying instead")
    shutil.copytree(
        SOURCE,
        target,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".git"),
    )
    if not (target / "SKILL.md").exists():
        raise SystemExit(f"install failed: {target / 'SKILL.md'} is missing")
    print(f"  installed      {target}")


def uninstall_one(target: Path, args) -> None:
    if not (target.exists() or target.is_symlink()):
        print(f"  not installed  {target}")
        return
    if not target.is_symlink() and not (target / "SKILL.md").exists():
        raise SystemExit(f"refusing to remove {target}: no SKILL.md found")
    if args.dry_run:
        print(f"  would remove   {target}")
        return
    remove_path(target)
    print(f"  removed        {target}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="install.py",
        description="Install the remote-gpu Agent Skill.",
    )
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument(
        "--global",
        dest="global_scope",
        action="store_true",
        help="install for the current user (default)",
    )
    scope.add_argument(
        "--project",
        metavar="DIR",
        help="install into a project's skill folder",
    )
    parser.add_argument(
        "--agent",
        default="auto",
        choices=["auto", "all", *AGENTS],
        help="which agent folder to use (default: auto)",
    )
    parser.add_argument(
        "--dest",
        metavar="DIR",
        help="custom skills parent directory; installs DIR/remote-gpu",
    )
    parser.add_argument("--link", action="store_true", help="symlink instead of copy")
    parser.add_argument("--force", action="store_true", help="replace an existing install")
    parser.add_argument("--dry-run", action="store_true", help="print actions only")
    parser.add_argument("--uninstall", action="store_true", help="remove the skill")
    args = parser.parse_args(argv)

    if not SOURCE.is_dir() or not (SOURCE / "SKILL.md").exists():
        print(f"error: skill source not found at {SOURCE}", file=sys.stderr)
        return 2

    targets = resolve_targets(args)
    scope_name = "project" if args.project else "global"
    print(f"remote-gpu installer")
    print(f"  source: {SOURCE}")
    print(f"  scope:  {scope_name}")
    print(f"  action: {'uninstall' if args.uninstall else 'install'}")
    for target in targets:
        if args.uninstall:
            uninstall_one(target, args)
        else:
            install_one(target, args)
    if not args.dry_run and not args.uninstall:
        print("done. Restart the agent if it does not discover the skill automatically.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
