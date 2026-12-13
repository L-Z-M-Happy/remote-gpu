#!/usr/bin/env python3
"""Shared helpers for the remote-gpu skill.

This module intentionally uses only the Python standard library so the skill
works with the user's existing Python (no pip install required).
"""

from __future__ import annotations

import base64
import contextlib
import datetime as _dt
import hashlib
import json
import os
import posixpath
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

VERSION = "0.3.1"
STATE_DIRNAME = ".rgpu"

DEFAULT_IGNORE = [
    ".git/",
    ".rgpu/",
    "data/",
    "logs/",
    "node_modules/",
    ".venv/",
    "venv/",
    "__pycache__/",
    "*.pyc",
    "*.pyo",
    ".pytest_cache/",
    ".mypy_cache/",
    ".ipynb_checkpoints/",
    ".DS_Store",
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
]

DEFAULT_SSH_ARGS = [
    "-T",
    "-o",
    "BatchMode=yes",
    "-o",
    "ConnectTimeout=10",
    "-o",
    "ServerAliveInterval=20",
    "-o",
    "ServerAliveCountMax=6",
    "-o",
    "LogLevel=ERROR",
]

DEFAULT_CONFIG = {
    "host": "",
    "hosts": {},
    "default_host": "",
    "remote_root": "",
    "project_name": "",
    "remote_dir": "",
    "project_id": "",
    "transport": "auto",
    "scheduler": "auto",
    "env_setup": "",
    "pull_confirm_mb": 2048,
    "ssh_args": list(DEFAULT_SSH_ARGS),
}

SAFE_PROJECT_KEYS = {
    "host",
    "remote_root",
    "transport",
    "scheduler",
    "env_setup",
    "project_id",
    "pull_confirm_mb",
}
SCHEDULERS = ("auto", "tmux", "sbatch", "k8s")


class RgpuError(RuntimeError):
    """A user-facing error."""


class ConfigError(RgpuError):
    """Configuration is missing or invalid."""


def is_windows() -> bool:
    return os.name == "nt"


def iso_now() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def which(cmd: str) -> str | None:
    return shutil.which(cmd)


def slugify(value: str, fallback: str = "job") -> str:
    value = re.sub(r"[^A-Za-z0-9_.-]+", "-", value or "").strip("-._")
    return value or fallback


def b64_text(value: str) -> str:
    return base64.b64encode(value.encode("utf-8")).decode("ascii")


def b64_bytes(value: bytes) -> str:
    return base64.b64encode(value).decode("ascii")


def quote(value: str) -> str:
    """Quote for a POSIX shell (the remote side is always POSIX bash)."""
    return shlex.quote(str(value))


def read_json(path: Path, default, strict: bool = False):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except Exception as exc:
        if strict:
            raise ConfigError(f"{path} is not valid JSON: {exc}")
        try:
            backup = path.with_name(
                f"{path.name}.corrupt-{int(time.time())}"
            )
            path.rename(backup)
            stderr(f"warning: ignored corrupt {path}; moved to {backup}")
        except Exception:
            stderr(f"warning: ignored corrupt {path}")
        return default


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=path.name + ".", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


@contextlib.contextmanager
def file_lock(path: Path):
    """Best-effort cross-process lock for a small state file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+", encoding="utf-8")
    try:
        handle.seek(0)
        if not handle.read(1):
            handle.write("0")
            handle.flush()
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        try:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        handle.close()


def state_paths(project: Path) -> dict[str, Path]:
    root = Path(project).resolve() / STATE_DIRNAME
    return {
        "dir": root,
        "config": root / "config.json",
        "jobs": root / "jobs.json",
        "cache": root / "cache.json",
        "lock": root / "lock",
        "logs": root / "logs",
        "manifests": root / "manifests",
        "artifacts": root / "artifacts",
        "exclude": root / "rsync-exclude.txt",
    }


def ensure_state_dir(project: Path) -> dict[str, Path]:
    paths = state_paths(project)
    paths["dir"].mkdir(parents=True, exist_ok=True)
    paths["logs"].mkdir(parents=True, exist_ok=True)
    paths["manifests"].mkdir(parents=True, exist_ok=True)
    paths["artifacts"].mkdir(parents=True, exist_ok=True)
    return paths


def global_config_path() -> Path:
    """Cross-agent global registry: XDG on Unix, APPDATA on Windows."""
    if os.name == "nt":
        base = os.environ.get("APPDATA") or str(
            Path.home() / "AppData" / "Roaming"
        )
        return Path(base) / "rgpu" / "rgpu.json"
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "rgpu" / "rgpu.json"


def legacy_global_config_paths() -> list[Path]:
    """Old locations read for migration; new writes never go here."""
    return [
        Path.home() / ".config" / "opencode" / "rgpu.json",
        Path.home() / ".rgpu" / "rgpu.json",
    ]


def read_password(
    env_name: str = "RGPU_PASSWORD", prompt: str = "SSH password: "
) -> str:
    """Read a password from the environment, or prompt when a TTY is present."""
    value = os.environ.get(env_name, "")
    if value:
        return value
    if not sys.stdin.isatty():
        return ""
    import getpass

    try:
        return getpass.getpass(prompt)
    except (EOFError, KeyboardInterrupt):
        return ""


def load_global_config() -> dict:
    path = global_config_path()
    if path.exists():
        data = read_json(path, {})
        return data if isinstance(data, dict) else {}
    for legacy in legacy_global_config_paths():
        if legacy.exists():
            data = read_json(legacy, {})
            if isinstance(data, dict):
                return data
    return {}


def save_global_config(data: dict) -> Path:
    path = global_config_path()
    write_json(path, data)
    return path


def migrate_global_config(data: dict) -> dict:
    """Upgrade the old flat {host, remote_root, ...} schema to a host registry."""
    if not isinstance(data, dict):
        data = {}
    hosts = data.get("hosts")
    if not isinstance(hosts, dict):
        hosts = {}
    legacy_host = data.get("host") or ""
    if legacy_host and legacy_host not in hosts:
        hosts[legacy_host] = {
            "alias": legacy_host,
            "ssh_mode": "alias",
            "remote_root": data.get("remote_root", ""),
        }
    data["hosts"] = hosts
    data["default_host"] = data.get("default_host") or legacy_host
    data.pop("host", None)
    return data


def load_config(project: Path) -> dict:
    project = Path(project).resolve()
    paths = state_paths(project)
    global_data = migrate_global_config(load_global_config())
    project_data = read_json(paths["config"], {}, strict=True)
    if not isinstance(project_data, dict):
        raise ConfigError(f"{paths['config']} must contain a JSON object")

    hosts: dict[str, dict] = {}
    if isinstance(global_data.get("hosts"), dict):
        hosts.update(global_data["hosts"])

    selected = (
        project_data.get("host")
        or global_data.get("default_host")
        or ""
    )
    if selected and selected not in hosts:
        # An alias that already exists in ~/.ssh/config is a valid implicit host.
        hosts[selected] = {
            "alias": selected,
            "ssh_mode": "alias",
            "remote_root": global_data.get("remote_root", ""),
        }
    entry = hosts.get(selected, {}) if selected else {}

    config = dict(DEFAULT_CONFIG)
    config["ssh_args"] = list(DEFAULT_SSH_ARGS)
    config["hosts"] = hosts
    config["default_host"] = global_data.get("default_host", "")

    # Global top-level defaults. SSH options here are user-controlled and trusted.
    for key, value in global_data.items():
        if key in ("hosts", "default_host", "host", "project_name", "remote_dir"):
            continue
        if key in ("ssh_args", "ssh_extra_args") and isinstance(value, list):
            config[key] = list(value)
        elif key in SAFE_PROJECT_KEYS or key == "ssh_extra_args":
            config[key] = value

    # Host entry overrides global defaults; this is also trusted user config.
    for key, value in entry.items():
        if key == "alias":
            continue
        if key in ("ssh_args", "ssh_extra_args") and isinstance(value, list):
            config[key] = list(value)
        else:
            config[key] = value

    # Project config is repository-controlled: only safe, non-executable keys.
    for key, value in project_data.items():
        if key in SAFE_PROJECT_KEYS:
            config[key] = value

    config["host"] = selected
    config["host_entry"] = entry

    # The remote project name is always the local project root folder name.
    # Config overrides are deliberately ignored so the mapping is one-to-one.
    local_name = project.name
    if not local_name:
        raise ConfigError("project root has no directory name")
    config["project_name"] = local_name
    config["remote_root"] = (config.get("remote_root") or "").rstrip("/")
    config["remote_dir"] = (
        posixpath.join(config["remote_root"], local_name)
        if config["remote_root"]
        else ""
    )
    return config


def validate_config(config: dict) -> None:
    host = str(config.get("host") or "")
    if not host:
        raise ConfigError(
            "no host selected. Run `rgpu host add ...` then `rgpu use <alias>`, "
            "or `rgpu setup --host <alias> --remote-root <path>`."
        )
    if host.startswith("-") or any(ch.isspace() for ch in host):
        raise ConfigError(f"invalid host alias: {host!r}")
    root = str(config.get("remote_root") or "")
    if not root:
        raise ConfigError(
            "remote_root is empty. Run `rgpu setup --host <alias> "
            "--remote-root <path>`."
        )
    if not root.startswith("/"):
        raise ConfigError("remote_root must be an absolute POSIX path")
    if not config.get("project_name"):
        raise ConfigError("project_name is empty")
    if config.get("transport") not in ("auto", "rsync", "tar"):
        raise ConfigError("transport must be auto, rsync or tar")
    if config.get("scheduler") not in SCHEDULERS:
        raise ConfigError("scheduler must be auto, tmux, sbatch or k8s")
    entry = config.get("host_entry") or {}
    port = entry.get("port")
    if port not in (None, ""):
        try:
            port_value = int(port)
        except (TypeError, ValueError):
            raise ConfigError(f"invalid SSH port: {port!r}")
        if not (1 <= port_value <= 65535):
            raise ConfigError(f"invalid SSH port: {port}")
    if not isinstance(config.get("env_setup", ""), str):
        raise ConfigError("env_setup must be a string")


def save_project_config(project: Path, data: dict) -> Path:
    paths = ensure_state_dir(project)
    write_json(paths["config"], data)
    return paths["config"]


def ssh_opts(config: dict) -> list[str]:
    """SSH options only; the destination is appended by ssh_dest()."""
    args = list(config.get("ssh_args") or DEFAULT_SSH_ARGS)
    if "-T" not in args:
        args.insert(0, "-T")
    if config.get("ssh_extra_args"):
        args += list(config["ssh_extra_args"])
    entry = config.get("host_entry") or {}
    mode = str(entry.get("ssh_mode") or "alias").lower()
    if mode == "direct" and entry.get("hostname"):
        if entry.get("port"):
            args += ["-p", str(entry["port"])]
        if entry.get("identity_file"):
            args += ["-i", str(entry["identity_file"]), "-o", "IdentitiesOnly=yes"]
    return args


def ssh_dest(config: dict) -> str:
    entry = config.get("host_entry") or {}
    mode = str(entry.get("ssh_mode") or "alias").lower()
    if mode == "direct" and entry.get("hostname"):
        user = entry.get("user") or ""
        host = str(entry["hostname"])
        return f"{user}@{host}" if user else host
    return str(config["host"])


def ssh_base(config: dict, tty: bool = False) -> list[str]:
    args = ssh_opts(config)
    if tty:
        args = [value for value in args if value != "-T"]
        args.insert(0, "-t")
    return ["ssh"] + args + [ssh_dest(config)]


def remote_command(
    config: dict,
    command: str,
    cwd: str | None = None,
    env_setup: str = "",
) -> str:
    """Build one self-contained remote bash command (short SSH model)."""
    parts = []
    if cwd:
        parts.append(f"cd {quote(cwd)}")
    if str(env_setup or "").strip():
        parts.append(str(env_setup).strip())
    parts.append(command)
    return " && ".join(parts)


def ssh_run(
    config: dict,
    command: str,
    timeout: int = 60,
    input_text: str | None = None,
    cwd: str | None = None,
    env_setup: str = "",
) -> subprocess.CompletedProcess:
    remote = remote_command(config, command, cwd=cwd, env_setup=env_setup)
    return subprocess.run(
        ssh_base(config) + [f"bash -lc {quote(remote)}"],
        input=input_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def remote_has(config: dict, command: str, cache_path: Path, ttl: int = 3600) -> bool:
    cache = read_json(cache_path, {})
    key = f"has:{command}"
    entry = cache.get(key)
    if isinstance(entry, dict) and time.time() - entry.get("ts", 0) < ttl:
        return bool(entry.get("value"))
    try:
        proc = ssh_run(
            config,
            f"command -v {quote(command)} >/dev/null 2>&1 && echo yes || echo no",
            timeout=15,
        )
        value = proc.stdout.strip() == "yes"
    except Exception:
        return False
    cache[key] = {"value": value, "ts": time.time()}
    write_json(cache_path, cache)
    return value


def choose_transport(
    config: dict,
    cache_path: Path,
    requested: str | None = None,
) -> tuple[str, str]:
    """Return (transport, reason)."""
    mode = (requested or config.get("transport") or "auto").lower()
    if mode in ("rsync", "tar"):
        return mode, f"explicit {mode}"
    if mode != "auto":
        raise ConfigError(f"unknown transport: {mode!r} (use auto, rsync or tar)")

    if is_windows():
        return "tar", "windows default (tar over ssh)"

    local_rsync = bool(which("rsync"))
    remote_rsync = remote_has(config, "rsync", cache_path) if local_rsync else False
    if local_rsync and remote_rsync:
        return "rsync", "posix default (local + remote rsync found)"
    missing = []
    if not local_rsync:
        missing.append("local rsync")
    if local_rsync and not remote_rsync:
        missing.append("remote rsync")
    return "tar", "fallback tar (" + ", ".join(missing) + " missing)"


def remote_join(root: str, *parts: str) -> str:
    return posixpath.normpath(posixpath.join(root, *parts))


def remote_abs(config: dict, path: str) -> str:
    path = (path or "").replace("\\", "/")
    if path.startswith("/"):
        return posixpath.normpath(path)
    return remote_join(config["remote_dir"], path)


def remote_rel(config: dict, path: str) -> str:
    path = (path or "").replace("\\", "/")
    if path.startswith("/"):
        return posixpath.normpath(path)
    return posixpath.normpath(posixpath.join(config["remote_dir"], path))


def source_dir(config: dict) -> str:
    return posixpath.join(config["remote_dir"], "source")


def cleanup_source_links_command(config: dict) -> str:
    """Remove the legacy source/{data,runs,logs} -> ../* symlinks only."""
    src = quote(source_dir(config))
    return (
        "for d in data runs logs; do "
        f"if [ -L {src}/$d ] && "
        f"[ \"$(readlink {src}/$d)\" = \"../$d\" ]; then "
        f"rm -f {src}/$d; fi; done"
    )


def same_local_root(a: str, b: str) -> bool:
    def norm(value: str) -> str:
        value = os.path.normpath(os.path.abspath(str(value)))
        return os.path.normcase(value) if is_windows() else value

    return norm(a) == norm(b)


def read_ignore(project: Path) -> list[str]:
    patterns = list(DEFAULT_IGNORE)
    ignore_file = Path(project) / ".rgpuignore"
    if ignore_file.exists():
        for raw in ignore_file.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            patterns.append(line)
    # Keep order, drop duplicates.
    seen = set()
    result = []
    for item in patterns:
        if item not in seen:
            seen.add(item)
            result.append(item)
    return result


def tar_excludes(patterns: list[str]) -> list[str]:
    result = []
    for pattern in patterns:
        if pattern.startswith("!"):
            continue
        anchored = pattern.startswith("/") or pattern.startswith("./")
        p = pattern.lstrip("/")
        if p.startswith("./"):
            p = p[2:]
        if p.endswith("/"):
            p = p.rstrip("/")
        if not p:
            continue
        # GNU tar treats a bare pattern as a basename match at any depth.
        # Only anchor patterns that the user explicitly rooted.
        if anchored and not any(ch in p for ch in "*?[]"):
            p = "./" + p
        result.append(p)
    return result


def git_info(project: Path) -> dict:
    try:
        commit = subprocess.check_output(
            ["git", "-C", str(project), "rev-parse", "--short", "HEAD"],
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        dirty = bool(
            subprocess.check_output(
                ["git", "-C", str(project), "status", "--porcelain"],
                stderr=subprocess.DEVNULL,
                text=True,
            ).strip()
        )
        return {"commit": commit, "dirty": dirty}
    except Exception:
        return {}


def human_size(num: int | float) -> str:
    value = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024.0
    return f"{value:.1f} TB"


def format_table(headers: list[str], rows: list[list[str]]) -> str:
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(str(cell)))
    lines = []
    lines.append("  ".join(h.ljust(widths[i]) for i, h in enumerate(headers)))
    lines.append("  ".join("-" * widths[i] for i in range(len(headers))))
    for row in rows:
        lines.append(
            "  ".join(str(cell).ljust(widths[i]) for i, cell in enumerate(row))
        )
    return "\n".join(lines)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def list_ssh_hosts() -> list[str]:
    hosts: list[str] = []
    config = Path.home() / ".ssh" / "config"
    if not config.exists():
        return hosts
    for raw in config.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = re.match(r"(?i)^host\s+(.+)$", line)
        if not match:
            continue
        for host in shlex.split(match.group(1).split("#", 1)[0]):
            if host and "*" not in host and "?" not in host and "!" not in host:
                if host not in hosts:
                    hosts.append(host)
    return hosts


def normalize_host_spec(spec: str) -> dict:
    """Parse user@host:port, host:port, [ipv6]:port, or a plain alias."""
    spec = (spec or "").strip()
    if not spec:
        return {}
    user = ""
    rest = spec
    if "@" in spec:
        user, rest = spec.split("@", 1)
    port = None
    hostname = rest
    if rest.startswith("[") and "]" in rest:
        hostname, _, tail = rest[1:].partition("]")
        if tail.startswith(":") and tail[1:].isdigit():
            port = int(tail[1:])
    elif rest.count(":") > 1:
        # Bare IPv6 (no port). Require brackets when a port is needed.
        hostname = rest
    else:
        host, sep, maybe_port = rest.rpartition(":")
        if sep and maybe_port.isdigit():
            hostname, port = host, int(maybe_port)
    return {"user": user, "hostname": hostname, "port": port}


def alias_from_host(hostname: str, user: str = "", port: int | None = None) -> str:
    base = (hostname or "").replace(".", "-").replace(":", "-").strip("-")
    if not base:
        base = "server"
    prefix = "" if base.startswith(("gpu-", "srv-")) else "gpu-"
    name = f"{prefix}{base}"
    if user and user != "root":
        name = f"{user}-{name}"
    return slugify(name, fallback="gpu-server")[:64]


def ssh_test(config: dict, command: str = "true", timeout: int = 15) -> tuple[bool, str]:
    try:
        proc = ssh_run(config, command, timeout=timeout)
        output = (proc.stderr or proc.stdout or "").strip()
        return proc.returncode == 0, output
    except Exception as exc:
        return False, str(exc)


def ensure_gitignore(project: Path) -> bool:
    path = Path(project) / ".gitignore"
    line = f"{STATE_DIRNAME}/"
    if path.exists():
        text = path.read_text(encoding="utf-8", errors="replace")
        if line in text.splitlines():
            return False
    else:
        text = ""
    if text and not text.endswith("\n"):
        text += "\n"
    path.write_text(text + line + "\n", encoding="utf-8")
    return True


def default_config_example() -> dict:
    return {
        "hosts": {},
        "default_host": "",
        "transport": "auto",
        "scheduler": "auto",
    }


def tail_text(path: Path, lines: int = 40) -> str:
    try:
        content = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(content[-lines:])
    except Exception:
        return ""


def print_json(data) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False))


def stderr(message: str) -> None:
    print(message, file=sys.stderr)

