#!/usr/bin/env python3
"""Sync a local project into <remote>/<project>/source with deletions.

This is the only script in the skill. It deliberately does one thing:

- create the remote project directories and marker;
- upload non-excluded files with tar over SSH;
- delete files under source/ that no longer exist locally;
- never touch project-level data/, logs/ or other directories outside source/.

source/ is an exact mirror. Generated files must live outside it or be listed
in .rgpuignore, otherwise the next sync deletes them.

No daemon, no scheduler, no host registry, no third-party packages.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import posixpath
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import time
from functools import lru_cache
from pathlib import Path

STATE_DIR = ".rgpu"
DEFAULT_EXCLUDES = [
    ".git/",
    "/.rgpu/",
    "/data/",
    "/logs/",
    "__pycache__/",
    "*.pyc",
    ".pytest_cache/",
    ".mypy_cache/",
    ".ipynb_checkpoints/",
    ".venv/",
    "venv/",
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
]


class SyncError(RuntimeError):
    pass


def quote(value: str) -> str:
    return shlex.quote(str(value))


def validate_host(host: str) -> str:
    host = str(host or "").strip()
    if not host:
        raise SyncError("host is empty")
    if host.startswith("-") or any(ch.isspace() for ch in host):
        raise SyncError(f"invalid host: {host!r}")
    if not re.fullmatch(r"[A-Za-z0-9_.@:%\[\]-]+", host):
        raise SyncError(f"invalid host: {host!r}")
    depth = 0
    for char in host:
        if char == "[":
            depth += 1
        elif char == "]":
            depth = max(0, depth - 1)
        elif char == ":" and depth == 0:
            raise SyncError(
                "host must not include a port; set Port in ~/.ssh/config"
            )
    return host


def validate_remote_root(root: str) -> str:
    root = str(root or "").strip()
    if not root.startswith("/"):
        raise SyncError("remote_root must be an absolute POSIX path")
    if "\x00" in root or "\n" in root or "\r" in root:
        raise SyncError("remote_root contains a control character")
    if ".." in root.split("/"):
        raise SyncError("remote_root must not contain ..")
    normalized = posixpath.normpath(root)
    if normalized == "/":
        raise SyncError("remote_root must not be /")
    return normalized


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except Exception as exc:
        raise SyncError(f"{path} is not valid JSON: {exc}")


def ssh_command() -> list[str]:
    """Return the ssh argv prefix; RGPU_SSH_ARGV is a test hook."""
    override = os.environ.get("RGPU_SSH_ARGV")
    if override:
        return json.loads(override)
    return ["ssh"]


def ssh(host: str, command: str, input_bytes: bytes | None = None, timeout: int = 3600):
    return subprocess.run(
        [
            *ssh_command(),
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=10",
            "-o",
            "LogLevel=ERROR",
            host,
            command,
        ],
        input=input_bytes,
        capture_output=True,
        timeout=timeout,
    )


def remote_text(host: str, command: str, timeout: int = 60) -> str:
    proc = ssh(host, command, timeout=timeout)
    if proc.returncode != 0:
        raise SyncError(
            (proc.stderr or proc.stdout).decode("utf-8", "replace").strip()
        )
    return proc.stdout.decode("utf-8", "replace")


def load_patterns(project: Path, extra: list[str]) -> list[str]:
    patterns = list(DEFAULT_EXCLUDES)
    ignore = project / ".rgpuignore"
    if ignore.exists():
        for raw in ignore.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("!"):
                raise SyncError(
                    "negation (!) is not supported in .rgpuignore; "
                    "list only paths to exclude"
                )
            patterns.append(line)
    for pattern in extra:
        if pattern.strip().startswith("!"):
            raise SyncError(
                "negation (!) is not supported; list only paths to exclude"
            )
    patterns.extend(extra)
    return patterns


@lru_cache(maxsize=None)
def match_parts(path: tuple[str, ...], pattern: tuple[str, ...]) -> bool:
    """Match path segments against pattern segments.

    ``*`` stays inside one segment; ``**`` matches any number of segments.
    """
    if not pattern:
        return not path
    head = pattern[0]
    if head == "**":
        if len(pattern) == 1:
            return True
        return any(
            match_parts(path[index:], pattern[1:]) for index in range(len(path) + 1)
        )
    if not path or not fnmatch.fnmatchcase(path[0], head):
        return False
    return match_parts(path[1:], pattern[1:])


def matches(rel: str, pattern: str) -> bool:
    rel = rel.replace("\\", "/")
    if rel.startswith("./"):
        rel = rel[2:]
    pattern = pattern.replace("\\", "/")
    if pattern.startswith("/"):
        pattern = pattern[1:]
        anchored = True
    else:
        anchored = False
    directory = pattern.endswith("/")
    pattern = pattern.rstrip("/")
    if not pattern:
        return False

    parts = tuple(part for part in rel.split("/") if part)
    wanted = tuple(part for part in pattern.split("/") if part)

    if directory:
        # A directory pattern matches a path prefix: "outputs/" matches
        # "outputs/x" and, when unanchored, "src/outputs/x".
        starts = [0] if anchored else range(len(parts))
        for start in starts:
            sub = parts[start:]
            for end in range(1, len(sub) + 1):
                if match_parts(sub[:end], wanted):
                    return True
        return False

    if anchored:
        return match_parts(parts, wanted)
    if "/" in pattern:
        # Unanchored path pattern: match at any depth.
        return any(match_parts(parts[index:], wanted) for index in range(len(parts)))
    # A slashless pattern matches a file or directory name at any depth.
    return any(fnmatch.fnmatchcase(part, wanted[0]) for part in parts)


def excluded(rel: str, patterns: list[str]) -> bool:
    rel = rel.replace("\\", "/")
    if rel.startswith("./"):
        rel = rel[2:]
    return any(matches(rel, pattern) for pattern in patterns)


def collect_files(project: Path, patterns: list[str]) -> list[str]:
    files: list[str] = []

    def onerror(exc: OSError) -> None:
        raise SyncError(
            f"cannot read {exc.filename or project}: {exc.strerror or exc}"
        )

    for root, dirs, names in os.walk(project, followlinks=False, onerror=onerror):
        root_path = Path(root)
        rel_root = root_path.relative_to(project).as_posix()
        keep = []
        for name in sorted(dirs):
            rel = name if rel_root == "." else f"{rel_root}/{name}"
            if "\n" in rel or "\r" in rel:
                raise SyncError(f"file name contains a newline: {rel!r}")
            if (root_path / name).is_symlink():
                print(f"skip symlink dir: {rel}", file=sys.stderr)
                continue
            if not excluded(rel, patterns):
                keep.append(name)
        dirs[:] = keep
        for name in sorted(names):
            rel = name if rel_root == "." else f"{rel_root}/{name}"
            if "\n" in rel or "\r" in rel:
                raise SyncError(f"file name contains a newline: {rel!r}")
            if excluded(rel, patterns):
                continue
            path = root_path / name
            if path.is_symlink():
                print(f"skip symlink: {rel}", file=sys.stderr)
                continue
            if path.is_file():
                files.append(rel)
            else:
                print(f"skip non-regular file: {rel}", file=sys.stderr)
    return files


def marker_path(remote_dir: str) -> str:
    return posixpath.join(remote_dir, ".rgpu-remote.json")


def ensure_remote(
    host: str, remote_dir: str, project: Path, adopt: bool, dry_run: bool = False
) -> None:
    marker = marker_path(remote_dir)
    marker_raw = remote_text(
        host,
        f"printf '\\n__RGP_MARKER__\\n'; "
        f"cat {quote(marker)} 2>/dev/null || true",
    )
    text = marker_raw.split("__RGP_MARKER__", 1)[-1].strip()
    expected = {
        "project": project.name,
        "local_root": str(project),
    }
    if text:
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise SyncError(f"remote marker is not valid JSON: {exc}")
        if not isinstance(data, dict):
            raise SyncError("remote marker is not an object")
        if data.get("project") != project.name:
            raise SyncError(
                f"remote folder belongs to project {data.get('project')!r}, "
                f"not {project.name!r}"
            )
        if data.get("local_root") != str(project) and not adopt:
            raise SyncError(
                f"remote folder was created from {data.get('local_root')!r}; "
                "pass --adopt if you moved this project"
            )
    else:
        probe_raw = remote_text(
            host,
            f"printf '\\n__RGP_PROBE__\\n'; "
            f"test -d {quote(remote_dir)} && "
            f"find {quote(remote_dir)} -mindepth 1 -maxdepth 1 -print -quit "
            "|| true",
        )
        probe = probe_raw.split("__RGP_PROBE__", 1)[-1].strip()
        if probe and not adopt:
            raise SyncError(
                f"{remote_dir} is not empty and has no marker; "
                "pass --adopt only after confirming it is yours"
            )

    if dry_run:
        print("remote: dry-run, directories and marker not changed")
        return

    command = (
        f"mkdir -p {quote(remote_dir)} "
        f"{quote(posixpath.join(remote_dir, 'source'))} "
        f"{quote(posixpath.join(remote_dir, 'data'))} "
        f"{quote(posixpath.join(remote_dir, 'logs'))} "
        f"{quote(posixpath.join(remote_dir, '.rgpu', 'jobs'))}"
    )
    proc = ssh(host, command, timeout=60)
    if proc.returncode != 0:
        raise SyncError(
            "cannot create remote directories: "
            + (proc.stderr or proc.stdout).decode("utf-8", "replace").strip()
        )

    if not text or adopt:
        payload = dict(expected)
        payload["created_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        body = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode(
            "utf-8"
        )
        proc = ssh(host, f"cat > {quote(marker)}", input_bytes=body, timeout=30)
        if proc.returncode != 0:
            raise SyncError(
                "cannot write remote marker: "
                + (proc.stderr or proc.stdout).decode("utf-8", "replace").strip()
            )


def push_tar(
    host: str,
    project: Path,
    remote_dir: str,
    files: list[str],
    timeout: int,
) -> None:
    if not files:
        return
    tar = "tar"
    fd, list_name = tempfile.mkstemp(prefix="rgpu-files-", suffix=".txt")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write("\n".join(files) + "\n")
        local = subprocess.Popen(
            [tar, "-czf", "-", "-C", str(project), "-T", list_name],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        remote_cmd = (
            f"umask 022 && tar -xzf - --no-same-owner "
            f"--no-same-permissions -C {quote(posixpath.join(remote_dir, 'source'))}"
        )
        remote = subprocess.Popen(
            [*ssh_command(), "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host, remote_cmd],
            stdin=local.stdout,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        assert local.stdout is not None
        local.stdout.close()
        err_chunks: list[bytes] = []

        def drain() -> None:
            assert local.stderr is not None
            try:
                for chunk in iter(lambda: local.stderr.read(65536), b""):
                    err_chunks.append(chunk)
            except Exception:
                pass

        thread = threading.Thread(target=drain, daemon=True)
        thread.start()
        try:
            remote_out, _ = remote.communicate(timeout=timeout)
            local.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            local.kill()
            remote.kill()
            raise SyncError(f"sync timed out after {timeout}s")
        finally:
            thread.join(timeout=5)
            if local.stderr is not None:
                local.stderr.close()
        local_err = b"".join(err_chunks)[-4000:]
        # A broken pipe usually means the remote side died first, so report
        # the remote error before the local tar error.
        if remote.returncode != 0:
            raise SyncError(
                "remote extraction failed: "
                + remote_out.decode("utf-8", "replace").strip()
            )
        if local.returncode != 0:
            raise SyncError(
                "local tar failed: " + local_err.decode("utf-8", "replace").strip()
            )
    finally:
        try:
            os.unlink(list_name)
        except OSError:
            pass


def remote_files(host: str, remote_dir: str, patterns: list[str]) -> list[str]:
    proc = ssh(
        host,
        f"printf '\\n__RGP_FILES__\\n'; "
        f"cd {quote(posixpath.join(remote_dir, 'source'))} 2>/dev/null "
        "&& find . -type f -print0 2>/dev/null || true",
        timeout=60,
    )
    if proc.returncode != 0:
        raise SyncError(
            "cannot list remote files: "
            + (proc.stderr or proc.stdout).decode("utf-8", "replace").strip()
        )
    data = proc.stdout.split(b"__RGP_FILES__", 1)[-1].lstrip(b"\r\n")
    result = []
    for chunk in data.split(b"\0"):
        if not chunk:
            continue
        rel = chunk.decode("utf-8", "replace")
        if rel.startswith("./"):
            rel = rel[2:]
        if "\n" in rel or "\r" in rel:
            raise SyncError(f"remote file name contains a newline: {rel!r}")
        if rel and not excluded(rel, patterns):
            result.append(rel)
    return result


def conflict_roots(stale: list[str], incoming: list[str]) -> list[str]:
    """Return stale paths that must be removed before upload.

    A file and a directory cannot occupy the same path. When a local file
    becomes a directory (or the reverse), the old remote entry must go before
    tar extracts the new one.
    """
    incoming_set = set(incoming)
    roots: set[str] = set()
    for path in stale:
        prefix = path + "/"
        if any(item.startswith(prefix) for item in incoming_set):
            roots.add(path)
            continue
        parts = path.split("/")
        for index in range(1, len(parts)):
            ancestor = "/".join(parts[:index])
            if ancestor in incoming_set:
                roots.add(ancestor)
                break
    ordered: list[str] = []
    for root in sorted(roots):
        if not any(root == other or root.startswith(other + "/") for other in ordered):
            ordered.append(root)
    return ordered


def delete_remote(
    host: str, remote_dir: str, paths: list[str], recursive: bool = False
) -> None:
    if not paths:
        return
    payload = b"\0".join(path.encode("utf-8") for path in paths) + b"\0"
    flag = "-rf" if recursive else "-f"
    command = (
        f"cd {quote(posixpath.join(remote_dir, 'source'))} && "
        f"xargs -0 rm {flag} --"
    )
    proc = ssh(host, command, input_bytes=payload, timeout=120)
    if proc.returncode != 0:
        raise SyncError(
            "remote delete failed: "
            + (proc.stderr or proc.stdout).decode("utf-8", "replace").strip()
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="sync.py",
        description="Sync local code into <remote>/<project>/source with deletions.",
    )
    parser.add_argument(
        "--project",
        default=".",
        help="local project root; its folder name names the remote folder",
    )
    parser.add_argument("--host", help="SSH alias or user@host")
    parser.add_argument("--remote-root", help="remote root, e.g. /data/work")
    parser.add_argument("--exclude", action="append", default=[], help="extra exclude pattern")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="list the files that would be uploaded or deleted",
    )
    parser.add_argument("--no-delete", action="store_true", help="do not delete remote files")
    parser.add_argument("--adopt", action="store_true", help="adopt a non-empty remote dir")
    parser.add_argument("--timeout", type=int, default=3600)
    args = parser.parse_args(argv)

    project = Path(args.project).resolve()
    if not project.is_dir():
        raise SyncError(f"project is not a directory: {project}")
    if not project.name:
        raise SyncError(f"project path has no folder name: {project}")
    config = read_json(project / STATE_DIR / "config.json", {})
    if not isinstance(config, dict):
        raise SyncError(
            f"{project / STATE_DIR / 'config.json'} must contain a JSON object"
        )
    host = args.host or config.get("host") or ""
    remote_root = args.remote_root or config.get("remote_root") or ""
    if not host:
        raise SyncError("no host; pass --host <alias> or write .rgpu/config.json")
    if not remote_root:
        raise SyncError(
            "no remote root; pass --remote-root /path or write .rgpu/config.json"
        )
    host = validate_host(host)
    remote_root = validate_remote_root(remote_root)

    remote_dir = posixpath.join(remote_root, project.name)
    patterns = load_patterns(project, args.exclude)
    files = collect_files(project, patterns)

    ensure_remote(host, remote_dir, project, args.adopt, dry_run=args.dry_run)
    remote = remote_files(host, remote_dir, patterns)
    local_set = set(files)
    stale = sorted(set(remote) - local_set)
    conflicts = conflict_roots(stale, files)
    remaining = [
        path
        for path in stale
        if not any(path == root or path.startswith(root + "/") for root in conflicts)
    ]

    print(f"host: {host}")
    print(f"remote: {remote_dir}")
    print(f"upload: {len(files)} files")
    print(f"delete: {len(stale)} files" + (" (disabled)" if args.no_delete else ""))
    if conflicts:
        print(f"replace: {len(conflicts)} paths")
    if args.dry_run:
        print("dry-run: upload is a full snapshot, not a diff")
        for rel in files[:20]:
            print(f"  + {rel}")
        if len(files) > 20:
            print(f"  ... {len(files) - 20} more")
        for rel in conflicts[:20]:
            print(f"  ! {rel}")
        if len(conflicts) > 20:
            print(f"  ... {len(conflicts) - 20} more")
        for rel in remaining[:20]:
            print(f"  - {rel}")
        if len(remaining) > 20:
            print(f"  ... {len(remaining) - 20} more")
        print("dry-run: no changes made")
        return 0

    if conflicts and args.no_delete:
        print(
            "warning: type changes need deletion; --no-delete may fail",
            file=sys.stderr,
        )
    if conflicts and not args.no_delete:
        delete_remote(host, remote_dir, conflicts, recursive=True)
    push_tar(host, project, remote_dir, files, args.timeout)
    if not args.no_delete:
        delete_remote(host, remote_dir, remaining)
    print("sync: ok")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SyncError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
    except subprocess.TimeoutExpired as exc:
        print(f"ERROR: timed out: {exc}", file=sys.stderr)
        raise SystemExit(124)
    except KeyboardInterrupt:
        raise SystemExit(130)
