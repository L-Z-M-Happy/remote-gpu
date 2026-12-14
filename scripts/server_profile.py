#!/usr/bin/env python3
"""Write a local Markdown profile of the remote project and selected Conda env.

Default output: <local-project>/.rgpu/server.md

The profile is written atomically and is refreshed automatically after a
successful sync, job launch, status query, or stop. Run this script directly
after remote-side changes or to record the chosen Conda environment and Python
path in .rgpu/config.json.
"""

from __future__ import annotations

import argparse
import json
import os
import posixpath
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

import sync as rgpu_sync

STATE_DIR = rgpu_sync.STATE_DIR
DEFAULT_PROFILE = "server.md"
MARKER_BEGIN = b"__RGPU_PROFILE_BEGIN__\x00"
MARKER_END = b"__RGPU_PROFILE_END__\x00"


class ProfileError(RuntimeError):
    pass


def validate_conda_env(value: str) -> str:
    value = str(value or "").strip()
    if not value:
        raise ProfileError("conda_env must not be empty")
    if any(ch in value for ch in "\x00\r\n"):
        raise ProfileError("conda_env contains a control character")
    return value


def validate_remote_python(value: str) -> str:
    value = str(value or "").strip()
    if not value.startswith("/"):
        raise ProfileError("python must be an absolute POSIX path on the remote host")
    if any(ch in value for ch in "\x00\r\n"):
        raise ProfileError("python contains a control character")
    if ".." in value.split("/"):
        raise ProfileError("python must not contain ..")
    return posixpath.normpath(value)


def load_config(project: Path) -> dict:
    path = project / STATE_DIR / "config.json"
    data = rgpu_sync.read_json(path, {})
    if not isinstance(data, dict):
        raise ProfileError(f"{path} must contain a JSON object")
    return data


def write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(temp_name, path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def update_config(project: Path, updates: dict) -> dict:
    config = load_config(project)
    if updates:
        config = dict(config)
        config.update(updates)
        path = project / STATE_DIR / "config.json"
        write_text_atomic(path, json.dumps(config, ensure_ascii=False, indent=2) + "\n")
    return config


def ssh_argv() -> list[str]:
    override = os.environ.get("RGPU_SSH_ARGV")
    if override:
        return json.loads(override)
    executable = os.environ.get("RGPU_SSH")
    argv = [executable] if executable else ["ssh"]
    control_path = os.environ.get("RGPU_SSH_CONTROL_PATH")
    if control_path:
        argv = [*argv, "-S", control_path]
    return argv


def fetch_tree(
    host: str,
    remote_dir: str,
    depth: int,
    max_entries: int,
    timeout: int,
) -> tuple[list[tuple[str, str]], bool]:
    limit = max_entries + 1
    command = (
        f"cd {rgpu_sync.quote(remote_dir)} || exit 1; "
        "printf '__RGPU_PROFILE_BEGIN__\\0'; "
        f"find . -maxdepth {depth} -mindepth 1 -printf '%y\\t%p\\0' 2>/dev/null "
        f"| head -z -n {limit}; "
        "printf '__RGPU_PROFILE_END__\\0'"
    )
    argv = [
        *ssh_argv(),
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=10",
        "-o",
        "LogLevel=ERROR",
        host,
        command,
    ]
    try:
        proc = subprocess.run(argv, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ProfileError(f"reading remote project timed out after {timeout}s")
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).decode("utf-8", "replace").strip()
        if not detail:
            detail = f"SSH command failed with exit code {proc.returncode}"
        raise ProfileError(f"cannot read remote project {remote_dir}: {detail}")

    data = proc.stdout
    begin = data.find(MARKER_BEGIN)
    if begin < 0:
        raise ProfileError("remote profile output is missing the begin marker")
    body_start = begin + len(MARKER_BEGIN)
    end = data.find(MARKER_END, body_start)
    if end < 0:
        raise ProfileError("remote profile output is incomplete")

    entries: list[tuple[str, str]] = []
    for record in data[body_start:end].split(b"\0"):
        if not record or b"\t" not in record:
            continue
        kind_raw, path_raw = record.split(b"\t", 1)
        kind = kind_raw.decode("ascii", "replace")[:1] or "?"
        rel = path_raw.decode("utf-8", "replace")
        if rel.startswith("./"):
            rel = rel[2:]
        if not rel or rel == ".":
            continue
        entries.append((kind, rel))

    truncated = len(entries) > max_entries
    return entries[:max_entries], truncated


def build_tree(entries: list[tuple[str, str]]) -> dict:
    root: dict = {}
    for kind, rel in entries:
        parts = [part for part in rel.split("/") if part]
        if not parts:
            continue
        node = root
        for index, part in enumerate(parts):
            last = index == len(parts) - 1
            child = node.get(part)
            if child is None:
                child = {
                    "kind": kind if last else "d",
                    "children": {},
                }
                node[part] = child
            elif last:
                child["kind"] = kind
            elif child["kind"] != "d":
                child["kind"] = "d"
            node = child["children"]
    return root


def render_tree(entries: list[tuple[str, str]], root_name: str) -> str:
    if not entries:
        return f"{root_name}/\n(empty)"
    lines = [f"{root_name}/"]
    tree = build_tree(entries)

    def walk(node: dict, prefix: str) -> None:
        names = sorted(node, key=lambda name: (name.lower(), name))
        for index, name in enumerate(names):
            info = node[name]
            last = index == len(names) - 1
            connector = "└── " if last else "├── "
            suffix = "/" if info["kind"] == "d" else ""
            safe_name = name.replace("\n", "\\n").replace("\t", "\\t")
            lines.append(f"{prefix}{connector}{safe_name}{suffix}")
            if info["children"]:
                walk(info["children"], prefix + ("    " if last else "│   "))

    walk(tree, "")
    return "\n".join(lines)


def render_profile(
    *,
    project: Path,
    host: str,
    remote_root: str,
    remote_dir: str,
    conda_env: str,
    python: str,
    entries: list[tuple[str, str]],
    truncated: bool,
    tree_depth: int,
    updated: str,
) -> str:
    lines = [
        "# Remote Server Profile",
        "",
        "Generated by `remote-gpu`. Read this file for the current project/server",
        "mapping, selected Conda environment, and remote directory snapshot.",
        "Refresh it with `scripts/server_profile.py` after remote-side changes.",
        "",
        f"- Last updated: `{updated}`",
        f"- Local project: `{project}`",
        f"- SSH host: `{host}`",
        f"- Remote root: `{remote_root}`",
        f"- Remote project: `{remote_dir}`",
        "",
        "## Conda Environment",
        "",
    ]
    if conda_env:
        lines.append(f"- Conda environment: `{conda_env}`")
    else:
        lines.append("- Conda environment: *not recorded*")
    if python:
        lines.append(f"- Python: `{python}`")
    else:
        lines.append("- Python: *not recorded*")
    if not conda_env or not python:
        lines.extend(
            [
                "",
                "Record the chosen environment and interpreter with:",
                "`python scripts/server_profile.py --project <local-project> "
                "--conda-env <env> --python <remote-python>`",
            ]
        )

    lines.extend(
        [
            "",
            "## Remote Directory Structure",
            "",
            f"- Snapshot depth: {tree_depth}",
            f"- Entries shown: {len(entries)}"
            + (" (truncated; increase --max-entries or --tree-depth)" if truncated else ""),
            "",
            "```text",
            render_tree(entries, project.name),
            "```",
            "",
            "## Paths",
            "",
            f"- Source mirror: `{remote_dir}/source/`",
            f"- Datasets: `{remote_dir}/data/`",
            f"- Logs: `{remote_dir}/logs/`",
            f"- Control state: `{remote_dir}/.rgpu/`",
            f"- Sync marker: `{remote_dir}/.rgpu-remote.json`",
            "",
        ]
    )
    return "\n".join(lines)


def refresh_profile(
    project: Path,
    host: str,
    remote_root: str,
    *,
    conda_env: str | None = None,
    python: str | None = None,
    output: str | None = None,
    tree_depth: int = 4,
    max_entries: int = 300,
    timeout: int = 60,
) -> Path:
    project = project.resolve()
    if not project.is_dir():
        raise ProfileError(f"project is not a directory: {project}")
    if not project.name:
        raise ProfileError("project path has no folder name")
    if not 1 <= tree_depth <= 10:
        raise ProfileError("tree-depth must be between 1 and 10")
    if not 1 <= max_entries <= 5000:
        raise ProfileError("max-entries must be between 1 and 5000")
    if timeout <= 0:
        raise ProfileError("timeout must be positive")

    host = rgpu_sync.validate_host(host)
    remote_root = rgpu_sync.validate_remote_root(remote_root)

    updates: dict[str, str] = {}
    if conda_env is not None:
        updates["conda_env"] = validate_conda_env(conda_env)
    if python is not None:
        updates["python"] = validate_remote_python(python)
    config = update_config(project, updates)

    conda_value = config.get("conda_env") or ""
    python_value = config.get("python") or ""
    if not isinstance(conda_value, str) or not isinstance(python_value, str):
        raise ProfileError("conda_env and python in .rgpu/config.json must be strings")

    remote_dir = posixpath.join(remote_root, project.name)
    entries, truncated = fetch_tree(
        host, remote_dir, tree_depth, max_entries, timeout
    )
    text = render_profile(
        project=project,
        host=host,
        remote_root=remote_root,
        remote_dir=remote_dir,
        conda_env=conda_value,
        python=python_value,
        entries=entries,
        truncated=truncated,
        tree_depth=tree_depth,
        updated=datetime.now().astimezone().isoformat(timespec="seconds"),
    )

    if output:
        path = Path(output)
        if not path.is_absolute():
            path = project / path
    else:
        path = project / STATE_DIR / DEFAULT_PROFILE
    write_text_atomic(path, text)
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="server_profile.py",
        description=(
            "Write a local Markdown snapshot of the remote project paths, "
            "selected Conda environment, and remote directory structure."
        ),
    )
    parser.add_argument("--project", default=".", help="local project root")
    parser.add_argument("--host", help="SSH alias or user@host")
    parser.add_argument("--remote-root", help="absolute remote root")
    parser.add_argument(
        "--output",
        help="local output path (default: <project>/.rgpu/server.md)",
    )
    parser.add_argument(
        "--conda-env",
        help="chosen Conda environment; persists in .rgpu/config.json",
    )
    parser.add_argument(
        "--python",
        help="absolute remote Python path; persists in .rgpu/config.json",
    )
    parser.add_argument("--tree-depth", type=int, default=4)
    parser.add_argument("--max-entries", type=int, default=300)
    parser.add_argument("--timeout", type=int, default=60)
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    project = Path(args.project).resolve()
    if not project.is_dir():
        raise ProfileError(f"project is not a directory: {project}")
    config = load_config(project)
    host = args.host or config.get("host") or ""
    remote_root = args.remote_root or config.get("remote_root") or ""
    if not host:
        raise ProfileError("no host; pass --host or write .rgpu/config.json")
    if not remote_root:
        raise ProfileError(
            "no remote root; pass --remote-root or write .rgpu/config.json"
        )

    path = refresh_profile(
        project,
        host,
        remote_root,
        conda_env=args.conda_env,
        python=args.python,
        output=args.output,
        tree_depth=args.tree_depth,
        max_entries=args.max_entries,
        timeout=args.timeout,
    )
    if not args.quiet:
        print(f"server profile: {path}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ProfileError, rgpu_sync.SyncError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
    except subprocess.TimeoutExpired as exc:
        print(f"ERROR: timed out: {exc}", file=sys.stderr)
        raise SystemExit(124)
