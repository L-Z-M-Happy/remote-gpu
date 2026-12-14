#!/usr/bin/env python3
"""Sync a local project into <remote>/<project>/source with deletions.

The sync entry point. It deliberately does one thing:

- create the remote project directories and marker;
- use rsync over SSH on Linux clients and a tar stream on Windows clients;
- delete files under source/ that no longer exist locally;
- never touch project-level data/, logs/ or other directories outside source/;
- refresh the local server profile after a successful sync.

source/ is an exact mirror. Generated files must live outside it or be listed
in .rgpuignore, otherwise the next sync deletes them.

No daemon, no scheduler, no host registry, no third-party packages.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import fnmatch
import json
import os
import posixpath
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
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


SSH_CONTROL_PATH: str | None = None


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


def ssh_argv() -> list[str]:
    argv = ssh_command()
    if SSH_CONTROL_PATH and not os.environ.get("RGPU_SSH_ARGV"):
        argv = [*argv, "-S", SSH_CONTROL_PATH]
    return argv


@contextmanager
def ssh_session(host: str):
    """Reuse one local Linux OpenSSH connection for this sync operation."""
    global SSH_CONTROL_PATH
    if os.name == "nt" or os.environ.get("RGPU_SSH_ARGV"):
        yield
        return

    with tempfile.TemporaryDirectory(prefix="rgpu-") as control_dir:
        socket_path = os.path.join(control_dir, "c")
        # Unix-domain socket paths have a small platform limit. Fall back to
        # ordinary SSH instead of failing when TMPDIR itself is unusually long.
        if len(os.fsencode(socket_path)) >= 100:
            yield
            return
        proc = subprocess.run(
            [
                *ssh_command(),
                "-M",
                "-N",
                "-f",
                "-S",
                socket_path,
                "-o",
                "BatchMode=yes",
                "-o",
                "ConnectTimeout=10",
                host,
            ],
            capture_output=True,
        )
        if proc.returncode != 0:
            raise SyncError(
                "cannot open SSH control connection: "
                + (proc.stderr or proc.stdout).decode("utf-8", "replace").strip()
            )
        previous_control = os.environ.get("RGPU_SSH_CONTROL_PATH")
        SSH_CONTROL_PATH = socket_path
        os.environ["RGPU_SSH_CONTROL_PATH"] = socket_path
        try:
            yield
        finally:
            SSH_CONTROL_PATH = None
            if previous_control is None:
                os.environ.pop("RGPU_SSH_CONTROL_PATH", None)
            else:
                os.environ["RGPU_SSH_CONTROL_PATH"] = previous_control
            try:
                subprocess.run(
                    [*ssh_command(), "-S", socket_path, "-O", "exit", host],
                    capture_output=True,
                    timeout=10,
                )
            except (OSError, subprocess.TimeoutExpired):
                pass


def linux_rsync_client() -> bool:
    """Use rsync for a native Linux client; keep the fake-SSH test hook portable."""
    return sys.platform.startswith("linux") and not os.environ.get("RGPU_SSH_ARGV")


def ssh(host: str, command: str, input_bytes: bytes | None = None, timeout: int = 3600):
    return subprocess.run(
        [
            *ssh_argv(),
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
        detail = (proc.stderr or proc.stdout).decode("utf-8", "replace").strip()
        if not detail:
            detail = (
                f"SSH command failed with exit code {proc.returncode} "
                "(no error output)"
            )
        raise SyncError(detail)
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
    # Use a native tar executable where available for the portable fallback.
    # Windows uses Python's standard-library writer instead of relying on the
    # bundled tar implementation's list-file behavior.
    native_tar = shutil.which("tar") if os.name != "nt" else None
    if native_tar is None:
        _push_tar_stdlib(host, project, remote_dir, files, timeout)
        return

    fd, list_name = tempfile.mkstemp(prefix="rgpu-files-", suffix=".txt")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write("\n".join(files) + "\n")
        local = subprocess.Popen(
            [native_tar, "-czf", "-", "-C", str(project), "-T", list_name],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        remote_cmd = (
            f"umask 022 && tar -xzf - --no-same-owner "
            f"--no-same-permissions -C {quote(posixpath.join(remote_dir, 'source'))}"
        )
        remote = subprocess.Popen(
            [*ssh_argv(), "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host, remote_cmd],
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


def push_rsync(
    host: str,
    project: Path,
    remote_dir: str,
    files: list[str],
    timeout: int,
    dry_run: bool = False,
) -> str:
    """Incrementally transfer the selected regular files from a Linux client."""
    if not files:
        return ""
    rsync = shutil.which("rsync")
    if not rsync:
        raise SyncError("Linux client sync requires local rsync on PATH")

    file_list = b"\0".join(rel.encode("utf-8") for rel in files) + b"\0"
    remote_source = posixpath.join(remote_dir, "source") + "/"
    rsh = shlex.join(
        [
            *ssh_argv(),
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=10",
            "-o",
            "LogLevel=ERROR",
        ]
    )
    command = [
        rsync,
        "--archive",
        "--no-links",
        "--no-owner",
        "--no-group",
        "--no-perms",
        "--recursive",
        "--from0",
        "--files-from=-",
        "--protect-args",
        "--rsh",
        rsh,
    ]
    if dry_run:
        command.extend(["--dry-run", "--itemize-changes"])
    command.extend([str(project) + "/", f"{host}:{remote_source}"])
    try:
        proc = subprocess.run(
            command,
            input=file_list,
            capture_output=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise SyncError(f"rsync timed out after {timeout}s")
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).decode("utf-8", "replace").strip()
        raise SyncError(f"rsync over SSH failed: {detail}")
    return proc.stdout.decode("utf-8", "replace").strip()


def _push_tar_stdlib(
    host: str,
    project: Path,
    remote_dir: str,
    files: list[str],
    timeout: int,
) -> None:
    """Stream a portable gzip tar archive without a local tar executable."""
    remote_cmd = (
        f"umask 022 && tar -xzf - --no-same-owner "
        f"--no-same-permissions -C {quote(posixpath.join(remote_dir, 'source'))}"
    )
    remote = subprocess.Popen(
        [
            *ssh_argv(),
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=10",
            host,
            remote_cmd,
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    assert remote.stdin is not None
    assert remote.stdout is not None

    output = bytearray()
    archive_errors: list[Exception] = []

    def drain() -> None:
        try:
            for chunk in iter(lambda: remote.stdout.read(65536), b""):
                output.extend(chunk)
                if len(output) > 4000:
                    del output[:-4000]
        except OSError:
            pass

    def write_archive() -> None:
        try:
            with tarfile.open(fileobj=remote.stdin, mode="w|gz") as archive:
                for rel in files:
                    path = project.joinpath(*rel.split("/"))
                    if path.is_symlink() or not path.is_file():
                        raise SyncError(f"source changed during sync: {rel}")
                    archive.add(path, arcname=rel, recursive=False)
        except Exception as exc:
            archive_errors.append(exc)
        finally:
            try:
                remote.stdin.close()
            except OSError:
                pass

    reader = threading.Thread(target=drain, daemon=True)
    writer = threading.Thread(target=write_archive, daemon=True)
    reader.start()
    writer.start()
    try:
        remote.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        remote.kill()
        remote.wait()
        writer.join(timeout=5)
        reader.join(timeout=5)
        raise SyncError(f"sync timed out after {timeout}s")
    writer.join(timeout=5)
    reader.join(timeout=5)
    if remote.returncode != 0:
        raise SyncError(
            "remote extraction failed: " + output.decode("utf-8", "replace").strip()
        )
    if archive_errors:
        raise SyncError(f"local tar stream failed: {archive_errors[0]}")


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


def ensure_remote_transport(host: str, tool: str, install: bool = True) -> bool:
    """Install the selected lightweight transfer utility when it is missing."""
    if os.environ.get("RGPU_SSH_ARGV"):
        # The fake-SSH hook models remote behavior itself and has no package
        # manager; leave dependency bootstrap to real OpenSSH sessions.
        return True
    if tool not in {"rsync", "tar"}:
        raise SyncError(f"unsupported remote transport tool: {tool}")
    if tool == "tar":
        probe_command = (
            "command -v tar >/dev/null 2>&1 && "
            "tar --version 2>/dev/null | grep -q 'GNU tar'"
        )
        package = "tar"
        label = "GNU tar"
    else:
        probe_command = "command -v rsync >/dev/null 2>&1"
        package = "rsync"
        label = "rsync"

    probe = ssh(host, f"if {probe_command}; then printf ready; else printf missing; fi", timeout=30)
    if probe.returncode != 0:
        raise SyncError(
            f"cannot check remote {label}: "
            + (probe.stderr or probe.stdout).decode("utf-8", "replace").strip()
        )
    if b"ready" in probe.stdout:
        return True

    if not install:
        print(
            f"dry-run: remote {label} is missing; an actual sync will install "
            f"the {package} package"
        )
        return False

    print(f"remote: {label} is missing; installing package {package}")
    install_script = f"""set -eu
if [ "$(id -u)" -eq 0 ]; then
  as_root() {{ "$@"; }}
elif command -v sudo >/dev/null 2>&1 && sudo -n true >/dev/null 2>&1; then
  as_root() {{ sudo -n "$@"; }}
else
  echo "automatic installation needs root or passwordless sudo" >&2
  exit 77
fi
if command -v apt-get >/dev/null 2>&1; then
  if ! as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y {package}; then
    as_root env DEBIAN_FRONTEND=noninteractive apt-get update
    as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y {package}
  fi
elif command -v dnf >/dev/null 2>&1; then
  as_root dnf install -y {package}
elif command -v yum >/dev/null 2>&1; then
  as_root yum install -y {package}
elif command -v zypper >/dev/null 2>&1; then
  as_root zypper --non-interactive install -y {package}
elif command -v apk >/dev/null 2>&1; then
  as_root apk add --no-cache {package}
elif command -v pacman >/dev/null 2>&1; then
  as_root pacman -S --noconfirm --needed {package}
else
  echo "no supported package manager found for {package}" >&2
  exit 78
fi
if ! {probe_command}; then
  echo "package installation finished but {label} is still unavailable" >&2
  exit 1
fi
printf '__RGPU_TOOL_INSTALLED__'
"""
    installed = ssh(host, install_script, timeout=1200)
    if installed.returncode != 0 or b"__RGPU_TOOL_INSTALLED__" not in installed.stdout:
        detail = (installed.stderr or installed.stdout).decode("utf-8", "replace").strip()
        raise SyncError(f"cannot install remote {label}: {detail}")
    return True


def sync_files(
    host: str,
    remote_dir: str,
    project: Path,
    patterns: list[str],
    files: list[str],
    adopt: bool,
    dry_run: bool,
    no_delete: bool,
    timeout: int,
    use_rsync: bool,
) -> int:
    if use_rsync:
        local_rsync = shutil.which("rsync")
        if not local_rsync:
            raise SyncError("Linux client sync requires local rsync on PATH")
    remote_transport_ready = ensure_remote_transport(
        host, "rsync" if use_rsync else "tar", install=not dry_run
    )

    ensure_remote(host, remote_dir, project, adopt, dry_run=dry_run)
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
    print(f"source files: {len(files)}")
    print(f"delete: {len(stale)} files" + (" (disabled)" if no_delete else ""))
    transport = "rsync over SSH (incremental)" if use_rsync else "tar over SSH (full snapshot)"
    print(f"transport: {transport}")
    if conflicts:
        print(f"replace: {len(conflicts)} paths")
    if dry_run:
        if use_rsync:
            remote_source = posixpath.join(remote_dir, "source")
            exists = ssh(host, f"test -d {quote(remote_source)}", timeout=30)
            if remote_transport_ready and exists.returncode == 0:
                changes = push_rsync(
                    host, project, remote_dir, files, timeout, dry_run=True
                )
                lines = [
                    line
                    for line in changes.splitlines()
                    if line and line != "sending incremental file list"
                ]
                print("dry-run: rsync changes:")
                if lines:
                    for line in lines[:20]:
                        print(f"  {line}")
                    if len(lines) > 20:
                        print(f"  ... {len(lines) - 20} more")
                else:
                    print("  no file content changes")
            elif not remote_transport_ready or exists.returncode == 1:
                if exists.returncode not in (0, 1):
                    raise SyncError(
                        "cannot inspect remote source directory: "
                        + (exists.stderr or exists.stdout).decode("utf-8", "replace").strip()
                    )
                reason = (
                    "remote rsync will be installed before transfer"
                    if not remote_transport_ready
                    else "remote source/ will be created"
                )
                print(f"dry-run: {reason}; files to send or compare:")
                for rel in files[:20]:
                    print(f"  + {rel}")
                if len(files) > 20:
                    print(f"  ... {len(files) - 20} more")
            else:
                raise SyncError(
                    "cannot inspect remote source directory: "
                    + (exists.stderr or exists.stdout).decode("utf-8", "replace").strip()
                )
        else:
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

    if conflicts and no_delete:
        print(
            "warning: type changes need deletion; --no-delete may fail",
            file=sys.stderr,
        )
    if conflicts and not no_delete:
        delete_remote(host, remote_dir, conflicts, recursive=True)
    if use_rsync:
        push_rsync(host, project, remote_dir, files, timeout)
    else:
        push_tar(host, project, remote_dir, files, timeout)
    if not no_delete:
        delete_remote(host, remote_dir, remaining)
    print("sync: ok")
    return 0


def refresh_server_profile(project: Path, host: str, remote_root: str) -> None:
    script = Path(__file__).resolve().with_name("server_profile.py")
    try:
        proc = subprocess.run(
            [
                sys.executable,
                str(script),
                "--project",
                str(project),
                "--host",
                host,
                "--remote-root",
                remote_root,
                "--quiet",
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"warning: server profile was not updated: {exc}", file=sys.stderr)
        return
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        if not detail:
            detail = f"exit code {proc.returncode}"
        print(f"warning: server profile was not updated: {detail}", file=sys.stderr)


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
    parser.add_argument(
        "--no-profile",
        action="store_true",
        help="do not refresh the local .rgpu/server.md profile",
    )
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
    use_rsync = linux_rsync_client()
    if use_rsync and not shutil.which("rsync"):
        raise SyncError("Linux client sync requires local rsync on PATH")

    with ssh_session(host):
        result = sync_files(
            host,
            remote_dir,
            project,
            patterns,
            files,
            args.adopt,
            args.dry_run,
            args.no_delete,
            args.timeout,
            use_rsync,
        )
        if result == 0 and not args.dry_run and not args.no_profile:
            refresh_server_profile(project, host, remote_root)
        return result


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
