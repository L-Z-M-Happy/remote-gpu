#!/usr/bin/env python3
"""Code and artifact transport for the remote-gpu skill.

Two transports are supported:
  * rsync  - incremental, resumable, preferred on Linux/macOS
  * tar    - zero-dependency streaming over ssh, default on Windows

The caller chooses the transport (see rgpu_core.choose_transport); this module
only implements the mechanics.
"""

from __future__ import annotations

import os
import posixpath
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import rgpu_core as core


class TransportError(core.RgpuError):
    pass


def _ssh_e(config: dict) -> str:
    return " ".join(shlex.quote(part) for part in core.ssh_base(config))


def write_exclude_file(project: Path, patterns: list[str]) -> Path:
    paths = core.ensure_state_dir(project)
    path = paths["exclude"]
    path.write_text("\n".join(patterns) + "\n", encoding="utf-8")
    return path


def push(
    project: Path,
    config: dict,
    transport: str,
    dry_run: bool = False,
    prune: bool = False,
) -> dict:
    project = Path(project).resolve()
    patterns = core.read_ignore(project)
    if transport == "rsync":
        return _push_rsync(project, config, patterns, dry_run, prune)
    if transport == "tar":
        return _push_tar(project, config, patterns, dry_run)
    raise TransportError(f"unknown transport: {transport}")


def _push_rsync(
    project: Path,
    config: dict,
    patterns: list[str],
    dry_run: bool,
    prune: bool,
) -> dict:
    if not shutil.which("rsync"):
        raise TransportError(
            "rsync was requested but is not installed locally. "
            "Use --transport tar, or install rsync / run from WSL."
        )
    source = core.source_dir(config)
    if not dry_run:
        pre = (
            f"mkdir -p {core.quote(source)} && "
            f"{core.cleanup_source_links_command(config)}"
        )
        pre_proc = core.ssh_run(config, pre, timeout=20)
        if pre_proc.returncode != 0:
            raise TransportError(
                "cannot prepare remote source directory: "
                + (pre_proc.stderr or pre_proc.stdout).strip()
            )
    exclude_file = write_exclude_file(project, patterns)
    args = [
        "rsync",
        "-az",
        "--partial",
        "--progress",
        "--exclude-from",
        str(exclude_file),
        "-e",
        _ssh_e(config),
    ]
    if dry_run:
        args.append("-n")
    if prune:
        args.append("--delete")
    args += [str(project) + os.sep, f"{config['host']}:{source}/"]
    proc = subprocess.run(
        args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return {
        "transport": "rsync",
        "rc": proc.returncode,
        "stdout": proc.stdout,
        "stderr": proc.stderr,
        "dry_run": dry_run,
    }


def _push_tar(
    project: Path, config: dict, patterns: list[str], dry_run: bool
) -> dict:
    tar = shutil.which("tar")
    if not tar:
        raise TransportError(
            "tar was not found locally. On Windows 10+ it is C:\\Windows\\System32\\tar.exe; "
            "otherwise use WSL with --transport rsync."
        )
    excludes = [f"--exclude={value}" for value in core.tar_excludes(patterns)]
    base = [
        tar,
        "-cf" if dry_run else "-czf",
        "-",
        "-C",
        str(project),
    ] + excludes + ["."]

    if dry_run:
        proc = subprocess.run(base, capture_output=True)
        if proc.returncode != 0:
            raise TransportError(
                "tar failed: " + proc.stderr.decode("utf-8", "replace")
            )
        listing = subprocess.run(
            [tar, "-tf", "-"], input=proc.stdout, capture_output=True
        )
        return {
            "transport": "tar",
            "rc": listing.returncode,
            "stdout": listing.stdout.decode("utf-8", "replace"),
            "stderr": listing.stderr.decode("utf-8", "replace"),
            "dry_run": True,
        }

    local = subprocess.Popen(base, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    source = core.source_dir(config)
    remote_cmd = (
        f"umask 022 && mkdir -p {core.quote(source)} && "
        f"{core.cleanup_source_links_command(config)} && "
        f"tar -xzf - --no-same-permissions -C {core.quote(source)}"
    )
    remote = subprocess.Popen(
        core.ssh_base(config) + [remote_cmd],
        stdin=local.stdout,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    assert local.stdout is not None
    local.stdout.close()
    remote_out, _ = remote.communicate()
    local_err = local.stderr.read() if local.stderr else b""
    local.wait()
    if local.returncode != 0:
        raise TransportError(
            "local tar failed: " + local_err.decode("utf-8", "replace")
        )
    if remote.returncode != 0:
        raise TransportError(
            "remote extraction failed: "
            + remote_out.decode("utf-8", "replace")
        )
    return {
        "transport": "tar",
        "rc": 0,
        "stdout": remote_out.decode("utf-8", "replace"),
        "stderr": local_err.decode("utf-8", "replace"),
        "dry_run": False,
    }


def remote_kind(config: dict, remote_path: str) -> str:
    target = core.remote_abs(config, remote_path)
    proc = core.ssh_run(
        config,
        f"if [ -d {core.quote(target)} ]; then echo dir; "
        f"elif [ -f {core.quote(target)} ]; then echo file; else echo missing; fi",
        timeout=20,
    )
    return proc.stdout.strip() or "missing"


def remote_size(config: dict, remote_path: str) -> int:
    target = core.remote_abs(config, remote_path)
    cmd = (
        f"if [ -d {core.quote(target)} ]; then du -sb {core.quote(target)} | awk '{{print $1}}'; "
        f"elif [ -f {core.quote(target)} ]; then stat -c %s {core.quote(target)}; "
        f"else exit 3; fi"
    )
    proc = core.ssh_run(config, cmd, timeout=30)
    if proc.returncode != 0:
        raise TransportError(f"cannot stat remote path: {target}")
    try:
        return int(proc.stdout.strip().splitlines()[-1])
    except Exception as exc:
        raise TransportError(f"cannot parse remote size for {target}: {proc.stdout!r}") from exc


def pull(
    config: dict,
    remote_path: str,
    local_path: str | None,
    transport: str,
) -> dict:
    target = core.remote_abs(config, remote_path)
    kind = remote_kind(config, target)
    if kind == "missing":
        raise TransportError(f"remote path does not exist: {target}")

    local = _resolve_local_target(target, local_path, kind)
    local.parent.mkdir(parents=True, exist_ok=True)

    if transport == "rsync":
        return _pull_rsync(config, target, local, kind)
    if transport == "tar":
        return _pull_tar(config, target, local, kind)
    raise TransportError(f"unknown transport: {transport}")


def _resolve_local_target(
    remote_path: str, local_path: str | None, kind: str
) -> Path:
    basename = posixpath.basename(remote_path.rstrip("/")) or "artifact"
    if not local_path:
        return (Path.cwd() / basename).resolve()

    target = Path(str(local_path)).expanduser()
    # A file pulled into an existing directory keeps its remote name.
    if kind == "file" and target.exists() and target.is_dir():
        return (target / basename).resolve()
    return target.resolve()


def _pull_rsync(config: dict, remote: str, local: Path, kind: str) -> dict:
    if not shutil.which("rsync"):
        raise TransportError(
            "rsync was requested but is not installed locally. "
            "Use --transport tar, or install rsync / run from WSL."
        )
    if kind == "dir":
        local.mkdir(parents=True, exist_ok=True)
        src = f"{config['host']}:{remote}/"
        dst = str(local) + os.sep
    else:
        src = f"{config['host']}:{remote}"
        dst = str(local)
    proc = subprocess.run(
        [
            "rsync",
            "-az",
            "--partial",
            "--progress",
            "-e",
            _ssh_e(config),
            src,
            dst,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        raise TransportError(
            "rsync pull failed: " + (proc.stderr or proc.stdout).strip()
        )
    return {"transport": "rsync", "rc": 0, "target": str(local), "kind": kind}


def _pull_tar(config: dict, remote: str, local: Path, kind: str) -> dict:
    tar = shutil.which("tar")
    if not tar:
        raise TransportError("tar was not found locally")
    if kind == "file":
        local.parent.mkdir(parents=True, exist_ok=True)
        part = local.with_name(local.name + ".part")
        with open(part, "wb") as handle:
            proc = subprocess.run(
                core.ssh_base(config) + [f"cat {core.quote(remote)}"],
                stdout=handle,
                stderr=subprocess.PIPE,
            )
        if proc.returncode != 0:
            try:
                part.unlink()
            except Exception:
                pass
            raise TransportError(
                "remote cat failed: " + proc.stderr.decode("utf-8", "replace")
            )
        os.replace(part, local)
        return {"transport": "tar", "rc": 0, "target": str(local), "kind": kind}

    parent = posixpath.dirname(remote.rstrip("/"))
    base = posixpath.basename(remote.rstrip("/"))
    local.parent.mkdir(parents=True, exist_ok=True)
    remote_cmd = (
        f"tar -czf - -C {core.quote(parent)} {core.quote(base)}"
    )
    remote_proc = subprocess.Popen(
        core.ssh_base(config) + [remote_cmd],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    local_proc = subprocess.Popen(
        [tar, "-xzf", "-", "-C", str(local.parent)],
        stdin=remote_proc.stdout,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    assert remote_proc.stdout is not None
    remote_proc.stdout.close()
    local_out, _ = local_proc.communicate()
    remote_err = remote_proc.stderr.read() if remote_proc.stderr else b""
    remote_proc.wait()
    if remote_proc.returncode != 0:
        raise TransportError(
            "remote tar failed: " + remote_err.decode("utf-8", "replace")
        )
    if local_proc.returncode != 0:
        raise TransportError(
            "local extraction failed: " + local_out.decode("utf-8", "replace")
        )
    extracted = local.parent / base
    if extracted.resolve() != local.resolve():
        if local.exists() and local.is_dir():
            raise TransportError(
                f"local target {local} already exists; choose a different local path "
                "instead of overwriting a directory"
            )
        os.replace(extracted, local)
    return {"transport": "tar", "rc": 0, "target": str(local), "kind": kind}


def remote_sha256(config: dict, remote_path: str) -> str:
    target = core.remote_abs(config, remote_path)
    proc = core.ssh_run(
        config, f"sha256sum {core.quote(target)} | awk '{{print $1}}'", timeout=120
    )
    if proc.returncode != 0:
        raise TransportError(f"sha256 failed: {proc.stderr.strip()}")
    return proc.stdout.strip().splitlines()[-1]


def remote_tree_stats(config: dict, remote_path: str) -> tuple[int, int]:
    target = core.remote_abs(config, remote_path)
    cmd = (
        f"find {core.quote(target)} -type f -printf '%s\\n' "
        "| awk '{n++; s+=$1} END {print n+0, s+0}'"
    )
    proc = core.ssh_run(config, cmd, timeout=60)
    if proc.returncode != 0:
        raise TransportError(f"remote find failed: {proc.stderr.strip()}")
    parts = proc.stdout.strip().split()
    return int(parts[0]), int(parts[1])


def local_tree_stats(path: Path) -> tuple[int, int]:
    count = 0
    size = 0
    for item in path.rglob("*"):
        if item.is_file():
            count += 1
            size += item.stat().st_size
    return count, size


def verify(
    config: dict,
    remote_path: str,
    local_path: str | None = None,
) -> dict:
    target = core.remote_abs(config, remote_path)
    kind = remote_kind(config, target)
    if kind == "missing":
        raise TransportError(f"remote path does not exist: {target}")
    result: dict = {"remote": target, "kind": kind}
    if kind == "file":
        result["remote_size"] = remote_size(config, target)
        result["remote_sha256"] = remote_sha256(config, target)
        local = Path(local_path).expanduser() if local_path else None
        if local and local.exists() and local.is_file():
            result["local_path"] = str(local)
            result["local_size"] = local.stat().st_size
            result["local_sha256"] = core.sha256_file(local)
            result["match"] = (
                result["remote_size"] == result["local_size"]
                and result["remote_sha256"] == result["local_sha256"]
            )
    else:
        count, size = remote_tree_stats(config, target)
        result["remote_files"] = count
        result["remote_bytes"] = size
    return result


def print_result(result: dict) -> None:
    for key, value in result.items():
        if key in ("stdout", "stderr") and not value:
            continue
        print(f"{key}: {value}")
