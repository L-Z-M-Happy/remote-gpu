#!/usr/bin/env python3
"""Code and artifact transport for rgpu.

The transport layer is deliberately independent of the scheduler. It only knows
how to push the local project into ``source/`` and how to pull a remote path
back, using rsync when both sides have it and tar over SSH otherwise.
"""

from __future__ import annotations

import hashlib
import os
import posixpath
import shlex
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import rgpu_core as core


class TransportError(core.RgpuError):
    pass


def _ssh_e(config: dict) -> str:
    """The rsync remote-shell command must contain options, not the host."""
    return " ".join(shlex.quote(part) for part in core.ssh_opts(config))


def _ssh_target(config: dict) -> str:
    return core.ssh_dest(config)


def write_exclude_file(project: Path, patterns: list[str]) -> Path:
    paths = core.ensure_state_dir(project)
    path = paths["exclude"]
    path.write_text("\n".join(patterns) + "\n", encoding="utf-8")
    return path


def _drain(stream, sink: list[bytes]) -> None:
    try:
        for chunk in iter(lambda: stream.read(65536), b""):
            sink.append(chunk)
    except Exception:
        pass
    finally:
        try:
            stream.close()
        except Exception:
            pass


def _tail_bytes(chunks: list[bytes], limit: int = 4000) -> bytes:
    data = b"".join(chunks)
    return data[-limit:]


def push(
    project: Path,
    config: dict,
    transport: str,
    dry_run: bool = False,
    prune: bool = False,
    timeout: int = 3600,
) -> dict:
    project = Path(project).resolve()
    patterns = core.read_ignore(project)
    if transport == "rsync":
        return _push_rsync(project, config, patterns, dry_run, prune, timeout)
    if transport == "tar":
        return _push_tar(project, config, patterns, dry_run, prune, timeout)
    raise TransportError(f"unknown transport: {transport}")


def _push_rsync(
    project: Path,
    config: dict,
    patterns: list[str],
    dry_run: bool,
    prune: bool,
    timeout: int,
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
        pre_proc = core.ssh_run(config, pre, timeout=30)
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
    args += [str(project) + os.sep, f"{_ssh_target(config)}:{source}/"]
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise TransportError(f"rsync push timed out after {timeout}s: {exc}")
    return {
        "transport": "rsync",
        "rc": proc.returncode,
        "stdout": proc.stdout,
        "stderr": proc.stderr,
        "dry_run": dry_run,
        "prune": prune,
    }


def _push_tar(
    project: Path,
    config: dict,
    patterns: list[str],
    dry_run: bool,
    prune: bool,
    timeout: int,
) -> dict:
    tar = shutil.which("tar")
    if not tar:
        raise TransportError(
            "tar was not found locally. On Windows 10+ it is C:\\Windows\\System32\\tar.exe; "
            "otherwise use WSL with --transport rsync."
        )
    if prune:
        raise TransportError(
            "tar push is overlay-only and cannot prune safely. "
            "Use --transport rsync --prune, or delete stale files explicitly."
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
        proc = subprocess.run(base, capture_output=True, timeout=timeout)
        if proc.returncode != 0:
            raise TransportError(
                "tar failed: " + proc.stderr.decode("utf-8", "replace")
            )
        listing = subprocess.run(
            [tar, "-tf", "-"],
            input=proc.stdout,
            capture_output=True,
            timeout=timeout,
        )
        return {
            "transport": "tar",
            "rc": listing.returncode,
            "stdout": listing.stdout.decode("utf-8", "replace"),
            "stderr": listing.stderr.decode("utf-8", "replace"),
            "dry_run": True,
            "prune": False,
        }

    local = subprocess.Popen(
        base, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    source = core.source_dir(config)
    remote_cmd = (
        f"umask 077 && mkdir -p {core.quote(source)} && "
        f"{core.cleanup_source_links_command(config)} && "
        f"tar -xzf - --no-same-permissions --no-same-owner "
        f"-C {core.quote(source)}"
    )
    remote = subprocess.Popen(
        core.ssh_base(config) + [remote_cmd],
        stdin=local.stdout,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    assert local.stdout is not None
    local.stdout.close()
    err_chunks: list[bytes] = []
    assert local.stderr is not None
    drain = threading.Thread(
        target=_drain, args=(local.stderr, err_chunks), daemon=True
    )
    drain.start()
    try:
        remote_out, _ = remote.communicate(timeout=timeout)
        local.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        local.kill()
        remote.kill()
        raise TransportError(f"tar push timed out after {timeout}s")
    finally:
        drain.join(timeout=5)
    local_err = _tail_bytes(err_chunks)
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
        "prune": False,
    }


def remote_kind(config: dict, remote_path: str) -> str:
    target = core.remote_abs(config, remote_path)
    proc = core.ssh_run(
        config,
        f"if [ -d {core.quote(target)} ]; then echo dir; "
        f"elif [ -f {core.quote(target)} ]; then echo file; "
        "else echo missing; fi",
        timeout=30,
    )
    value = proc.stdout.strip().splitlines()
    return value[-1] if value else "missing"


def remote_size(config: dict, remote_path: str) -> int:
    target = core.remote_abs(config, remote_path)
    proc = core.ssh_run(
        config,
        f"du -sb {core.quote(target)} 2>/dev/null | awk '{{print $1}}'",
        timeout=120,
    )
    try:
        return int(proc.stdout.strip() or 0)
    except ValueError:
        return 0


def pull(
    config: dict,
    remote_path: str,
    local_path: Path,
    transport: str,
    force: bool = False,
    timeout: int = 3600,
    manifest: bool = False,
) -> dict:
    target = core.remote_abs(config, remote_path)
    kind = remote_kind(config, target)
    if kind == "missing":
        raise TransportError(f"remote path does not exist: {target}")
    if local_path.exists() and not force:
        raise TransportError(
            f"local target already exists: {local_path}\n"
            "Pass --force to replace/merge it, or choose another local path."
        )
    if kind == "file" and local_path.exists() and local_path.is_dir():
        local_path = local_path / posixpath.basename(target.rstrip("/"))
        if local_path.exists() and not force:
            raise TransportError(
                f"local target already exists: {local_path}; pass --force"
            )

    remote_manifest = None
    if manifest:
        remote_manifest = build_manifest(config, target, timeout=timeout)

    if transport == "rsync":
        result = _pull_rsync(config, target, local_path, kind, force, timeout)
    elif transport == "tar":
        result = _pull_tar(config, target, local_path, kind, force, timeout)
    else:
        raise TransportError(f"unknown transport: {transport}")

    if remote_manifest is not None:
        local_manifest = build_local_manifest(local_path)
        comparison = compare_manifests(remote_manifest, local_manifest)
        result["manifest"] = remote_manifest
        result["manifest_comparison"] = comparison
        if not comparison["match"]:
            raise TransportError(
                "pulled artifact does not match the remote manifest: "
                + comparison["summary"]
            )
    return result


def _pull_rsync(
    config: dict,
    remote: str,
    local: Path,
    kind: str,
    force: bool,
    timeout: int,
) -> dict:
    if not shutil.which("rsync"):
        raise TransportError(
            "rsync was requested but is not installed locally. "
            "Use --transport tar, or install rsync / run from WSL."
        )
    if kind == "dir":
        local.mkdir(parents=True, exist_ok=True)
        src = f"{_ssh_target(config)}:{remote}/"
        dst = str(local) + os.sep
    else:
        local.parent.mkdir(parents=True, exist_ok=True)
        src = f"{_ssh_target(config)}:{remote}"
        dst = str(local)
    args = [
        "rsync",
        "-az",
        "--partial",
        "--progress",
        "-e",
        _ssh_e(config),
    ]
    if kind == "dir" and force:
        args.append("--delete")
    args += [src, dst]
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise TransportError(f"rsync pull timed out after {timeout}s: {exc}")
    if proc.returncode != 0:
        raise TransportError(
            "rsync pull failed: " + (proc.stderr or proc.stdout).strip()
        )
    return {"transport": "rsync", "rc": 0, "target": str(local), "kind": kind}


def _pull_tar(
    config: dict,
    remote: str,
    local: Path,
    kind: str,
    force: bool,
    timeout: int,
) -> dict:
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
                timeout=timeout,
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
    tmpdir = Path(tempfile.mkdtemp(prefix=".rgpu-pull-", dir=str(local.parent)))
    local_proc = subprocess.Popen(
        [tar, "-xzf", "-", "-C", str(tmpdir)],
        stdin=remote_proc.stdout,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    assert remote_proc.stdout is not None
    remote_proc.stdout.close()
    err_chunks: list[bytes] = []
    assert remote_proc.stderr is not None
    drain = threading.Thread(
        target=_drain, args=(remote_proc.stderr, err_chunks), daemon=True
    )
    drain.start()
    try:
        local_out, _ = local_proc.communicate(timeout=timeout)
        remote_proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        local_proc.kill()
        remote_proc.kill()
        raise TransportError(f"tar pull timed out after {timeout}s")
    finally:
        drain.join(timeout=5)
    remote_err = _tail_bytes(err_chunks)
    if remote_proc.returncode != 0:
        shutil.rmtree(tmpdir, ignore_errors=True)
        raise TransportError(
            "remote tar failed: " + remote_err.decode("utf-8", "replace")
        )
    if local_proc.returncode != 0:
        shutil.rmtree(tmpdir, ignore_errors=True)
        raise TransportError(
            "local extraction failed: " + local_out.decode("utf-8", "replace")
        )
    extracted = tmpdir / base
    if not extracted.exists():
        shutil.rmtree(tmpdir, ignore_errors=True)
        raise TransportError(f"archive did not contain {base!r}")
    if local.exists() and force:
        shutil.copytree(extracted, local, dirs_exist_ok=True)
        shutil.rmtree(tmpdir, ignore_errors=True)
    else:
        os.replace(extracted, local)
        shutil.rmtree(tmpdir, ignore_errors=True)
    return {"transport": "tar", "rc": 0, "target": str(local), "kind": kind}


def remote_sha256(config: dict, remote_path: str) -> str:
    target = core.remote_abs(config, remote_path)
    proc = core.ssh_run(
        config, f"sha256sum {core.quote(target)} | awk '{{print $1}}'", timeout=300
    )
    return proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else ""


def remote_tree_stats(config: dict, remote_path: str) -> tuple[int, int]:
    target = core.remote_abs(config, remote_path)
    proc = core.ssh_run(
        config,
        f"find {core.quote(target)} -type f -printf '%s\\n' 2>/dev/null "
        "| awk '{{n++; s+=$1}} END {{print n+0, s+0}}'",
        timeout=300,
    )
    parts = proc.stdout.strip().split()
    if len(parts) >= 2:
        try:
            return int(parts[0]), int(parts[1])
        except ValueError:
            pass
    return 0, 0


def local_tree_stats(path: Path) -> tuple[int, int]:
    count = 0
    size = 0
    if path.is_file():
        return 1, path.stat().st_size
    for item in path.rglob("*"):
        if item.is_file():
            count += 1
            try:
                size += item.stat().st_size
            except OSError:
                pass
    return count, size


def verify(
    config: dict,
    remote_path: str,
    local_path: Path | None = None,
) -> dict:
    target = core.remote_abs(config, remote_path)
    kind = remote_kind(config, target)
    if kind == "missing":
        raise TransportError(f"remote path does not exist: {target}")
    if kind == "file":
        remote_size_value = remote_size(config, target)
        result = {
            "remote": target,
            "kind": "file",
            "remote_size": remote_size_value,
            "remote_sha256": remote_sha256(config, target),
        }
        if local_path and local_path.exists():
            result["local_path"] = str(local_path)
            result["local_size"] = local_path.stat().st_size
            result["local_sha256"] = core.sha256_file(local_path)
            result["match"] = (
                result["remote_size"] == result["local_size"]
                and result["remote_sha256"] == result["local_sha256"]
            )
        return result

    remote_count, remote_bytes = remote_tree_stats(config, target)
    result = {
        "remote": target,
        "kind": "dir",
        "remote_files": remote_count,
        "remote_bytes": remote_bytes,
    }
    if local_path and local_path.exists():
        local_count, local_bytes = local_tree_stats(local_path)
        result.update(
            {
                "local_path": str(local_path),
                "local_files": local_count,
                "local_bytes": local_bytes,
                "match": (remote_count, remote_bytes)
                == (local_count, local_bytes),
            }
        )
    else:
        result["match"] = False
        result["reason"] = "no local path; directory content was not compared"
    return result


def build_manifest(
    config: dict, remote_path: str, timeout: int = 3600
) -> dict:
    """Build a path/size/sha256 manifest for a remote file or directory."""
    target = core.remote_abs(config, remote_path)
    kind = remote_kind(config, target)
    if kind == "missing":
        raise TransportError(f"remote path does not exist: {target}")
    if kind == "file":
        proc = core.ssh_run(
            config,
            f"stat -c %s {core.quote(target)}; sha256sum {core.quote(target)}",
            timeout=timeout,
        )
        lines = proc.stdout.strip().splitlines()
        if len(lines) < 2:
            raise TransportError("could not build remote manifest")
        return {
            "root": target,
            "kind": "file",
            "files": {
                posixpath.basename(target): {
                    "size": int(lines[0].strip()),
                    "sha256": lines[1].split()[0],
                }
            },
        }

    cmd = (
        f"cd {core.quote(target)} && "
        "find . -type f -print0 | sort -z | "
        "while IFS= read -r -d '' f; do "
        "printf '%s\\t%s\\t' \"${f#./}\" \"$(stat -c %s \"$f\")\"; "
        "sha256sum \"$f\" | cut -d' ' -f1; done"
    )
    proc = core.ssh_run(config, cmd, timeout=timeout)
    if proc.returncode != 0:
        raise TransportError(
            "remote manifest failed: " + (proc.stderr or proc.stdout).strip()
        )
    files: dict[str, dict] = {}
    for line in proc.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        path, size, digest = parts
        try:
            files[path] = {"size": int(size), "sha256": digest}
        except ValueError:
            continue
    return {"root": target, "kind": "dir", "files": files}


def build_local_manifest(path: Path) -> dict:
    path = Path(path)
    if path.is_file():
        return {
            "root": str(path),
            "kind": "file",
            "files": {
                path.name: {
                    "size": path.stat().st_size,
                    "sha256": core.sha256_file(path),
                }
            },
        }
    files: dict[str, dict] = {}
    for item in sorted(path.rglob("*")):
        if item.is_file():
            rel = item.relative_to(path).as_posix()
            files[rel] = {
                "size": item.stat().st_size,
                "sha256": core.sha256_file(item),
            }
    return {"root": str(path), "kind": "dir", "files": files}


def compare_manifests(remote: dict, local: dict) -> dict:
    remote_files = remote.get("files", {})
    local_files = local.get("files", {})
    missing = sorted(set(remote_files) - set(local_files))
    extra = sorted(set(local_files) - set(remote_files))
    mismatched = []
    for name in sorted(set(remote_files) & set(local_files)):
        if remote_files[name] != local_files[name]:
            mismatched.append(name)
    match = not missing and not extra and not mismatched
    summary_parts = []
    if missing:
        summary_parts.append(f"{len(missing)} missing")
    if extra:
        summary_parts.append(f"{len(extra)} extra")
    if mismatched:
        summary_parts.append(f"{len(mismatched)} mismatched")
    return {
        "match": match,
        "files": len(remote_files),
        "missing": missing[:20],
        "extra": extra[:20],
        "mismatched": mismatched[:20],
        "summary": ", ".join(summary_parts) or "all files match",
    }
