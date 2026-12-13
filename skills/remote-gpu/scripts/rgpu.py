#!/usr/bin/env python3
"""rgpu - keep code local, run GPU work on a remote Linux server.

The CLI is intentionally small. It talks to a per-project daemon that owns one
ssh connection, so `cd`, exports and conda environments persist across calls.
"""

from __future__ import annotations

import argparse
import json
import os
import posixpath
import re
import shlex
import socket
import subprocess
import sys
import time
from pathlib import Path

import rgpu_bootstrap as bootstrap
import rgpu_core as core
import rgpu_sync as sync


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------


def project_path(args) -> Path:
    return Path(getattr(args, "project", ".")).resolve()


def load(args) -> tuple[Path, dict, dict]:
    project = project_path(args)
    config = core.load_config(project)
    core.validate_config(config)
    paths = core.ensure_state_dir(project)
    paths["project"] = project
    return project, config, paths


def read_session(paths: dict) -> dict | None:
    data = core.read_json(paths["session"], {})
    return data if isinstance(data, dict) and data.get("port") else None


def ping_session(data: dict, timeout: float = 2.0) -> bool:
    try:
        with socket.create_connection(
            ("127.0.0.1", int(data["port"])), timeout=timeout
        ) as sock:
            sock.sendall(
                (json.dumps({"token": data["token"], "op": "ping"}) + "\n").encode(
                    "utf-8"
                )
            )
            line = sock.makefile("rb").readline()
            return bool(line) and json.loads(line.decode("utf-8")).get("type") == "pong"
    except Exception:
        return False


def session_stream(data: dict, payload: dict, timeout: float = 30.0):
    sock = socket.create_connection(
        ("127.0.0.1", int(data["port"])), timeout=timeout
    )
    try:
        handle = sock.makefile("rwb")
        request = dict(payload)
        request["token"] = data["token"]
        handle.write((json.dumps(request, ensure_ascii=False) + "\n").encode("utf-8"))
        handle.flush()
        while True:
            line = handle.readline()
            if not line:
                break
            yield json.loads(line.decode("utf-8"))
    finally:
        try:
            sock.close()
        except Exception:
            pass


def session_request(data: dict, payload: dict, timeout: float = 30.0) -> dict:
    try:
        return next(session_stream(data, payload, timeout=timeout))
    except StopIteration:
        raise core.RgpuError("daemon closed the connection without a response")


def session_put(data: dict, path: str, content: str, timeout: float = 30.0) -> None:
    rc = None
    for message in session_stream(
        data,
        {"op": "put", "path": path, "data_b64": core.b64_text(content)},
        timeout=timeout,
    ):
        kind = message.get("type")
        if kind == "end":
            rc = int(message.get("rc") or 0)
            break
        if kind in ("error", "lost"):
            raise core.RgpuError(message.get("message") or "remote put failed")
    if rc is None:
        raise core.RgpuError("remote put did not finish")
    if rc != 0:
        raise core.RgpuError(f"remote put failed with exit code {rc}")


def start_daemon(project: Path, paths: dict) -> dict:
    existing = read_session(paths)
    if existing and ping_session(existing):
        return existing
    if existing:
        try:
            paths["session"].unlink()
        except Exception:
            pass

    daemon = Path(__file__).with_name("rgpu_daemon.py")
    log = open(paths["daemon_log"], "a", encoding="utf-8")
    cmd = [sys.executable, str(daemon), "--project", str(project)]
    kwargs = {
        "cwd": str(project),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": log,
        "close_fds": True,
    }
    if os.name == "nt":
        kwargs["creationflags"] = (
            getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        )
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(cmd, **kwargs)
    log.close()

    deadline = time.time() + 45
    while time.time() < deadline:
        data = read_session(paths)
        if data and ping_session(data):
            return data
        if proc.poll() is not None:
            break
        time.sleep(0.3)
    tail = core.tail_text(paths["daemon_log"], 60)
    raise core.RgpuError(
        "remote-gpu daemon failed to start"
        + (f"\n--- daemon.log tail ---\n{tail}" if tail else "")
    )


def ensure_session(project: Path, config: dict, paths: dict) -> dict:
    data = read_session(paths)
    if data and ping_session(data):
        return data
    if data:
        try:
            paths["session"].unlink()
        except Exception:
            pass
    return start_daemon(project, paths)


def run_capture(data: dict, command: str, timeout: float = 30.0) -> tuple[int, str]:
    chunks: list[str] = []
    rc = None
    for message in session_stream(
        data, {"op": "run", "cmd": command, "timeout": timeout}, timeout=timeout + 10
    ):
        kind = message.get("type")
        if kind == "start":
            continue
        if kind == "chunk":
            chunks.append(message.get("data") or "")
        elif kind == "end":
            rc = int(message.get("rc") or 0)
            break
        elif kind == "timeout":
            raise core.RgpuError(
                f"command timed out while still running: {command!r}"
            )
        elif kind == "busy":
            raise core.RgpuError(
                "the persistent shell is busy with another command; "
                "use `rgpu wait <id>` or `rgpu status`"
            )
        elif kind in ("error", "lost"):
            raise core.RgpuError(message.get("message") or "remote command failed")
    if rc is None:
        raise core.RgpuError("daemon closed the stream before the command finished")
    return rc, "".join(chunks)


def ensure_remote(
    project: Path,
    config: dict,
    adopt: bool = False,
    quiet: bool = False,
) -> dict:
    remote_dir = config["remote_dir"]
    marker_rel = ".rgpu-remote.json"
    marker = posixpath.join(remote_dir, marker_rel)
    script = f"""
d={core.quote(remote_dir)}
if [ -e "$d" ]; then
  if [ -f "$d/{marker_rel}" ]; then
    echo __MARKER_BEGIN__
    cat "$d/{marker_rel}"
    echo
    echo __MARKER_END__
  else
    echo __NO_MARKER__
  fi
  if [ -z "$(ls -A "$d" 2>/dev/null)" ]; then echo __EMPTY__; else echo __NONEMPTY__; fi
else
  echo __MISSING__
fi
"""
    proc = core.ssh_run(config, script, timeout=30)
    if proc.returncode != 0:
        raise core.RgpuError(
            "cannot inspect remote directory:\n" + (proc.stderr or proc.stdout).strip()
        )
    out = proc.stdout
    if "__MISSING__" in out:
        created = True
    elif "__MARKER_BEGIN__" in out:
        created = False
        raw = out.split("__MARKER_BEGIN__", 1)[1].split("__MARKER_END__", 1)[0].strip()
        try:
            existing = json.loads(raw)
        except Exception:
            existing = {}
        local_root = existing.get("local_root")
        if local_root and not core.same_local_root(local_root, str(project)):
            raise core.RgpuError(
                f"remote directory {remote_dir} belongs to another local project:\n"
                f"  remote marker: {local_root}\n  local project: {project}\n"
                "Remote names are 1:1 with local project folder names. "
                "Rename one of the local project folders or resolve the collision; "
                "the remote name cannot be overridden."
            )
    else:
        created = False
        if "__NONEMPTY__" in out and not adopt:
            raise core.RgpuError(
                f"remote directory {remote_dir} exists, is not empty, and has no "
                ".rgpu-remote.json marker.\n"
                "Refusing to touch it. Use `rgpu ensure --adopt` if it is yours; "
                "otherwise rename the local project folder (the remote name is fixed)."
            )

    if created or "__NO_MARKER__" in out:
        need_write = True
    else:
        need_write = False

    source = core.source_dir(config)
    commands = [f"mkdir -p {core.quote(remote_dir)}"]
    data_path = posixpath.join(remote_dir, "data")
    commands.append(f"mkdir -p {core.quote(data_path)}")
    commands.append(
        f"mkdir -p {core.quote(posixpath.join(remote_dir, 'logs'))} "
        f"{core.quote(source)}"
    )
    commands.append(core.cleanup_source_links_command(config))
    if need_write:
        marker_data = {
            "project": config["project_name"],
            "local_root": str(project),
            "host": config["host"],
            "created_at": core.iso_now(),
        }
        payload = core.b64_text(json.dumps(marker_data, ensure_ascii=False))
        commands.append(
            f"printf %s {core.quote(payload)} | base64 -d > {core.quote(marker)}"
        )
    cmd = " && ".join(commands)
    proc = core.ssh_run(config, cmd, timeout=30)
    if proc.returncode != 0:
        raise core.RgpuError(
            "cannot create remote project directory:\n"
            + (proc.stderr or proc.stdout).strip()
        )
    if not quiet:
        print(f"remote project ready: {remote_dir}")

    return {
        "remote_dir": remote_dir,
        "source_dir": source,
        "created": created or need_write,
        "marker": marker,
    }


def local_path_for(project: Path, value: str) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else (project / path)


def confirm(question: str, yes: bool) -> bool:
    if yes:
        return True
    if not sys.stdin.isatty():
        raise core.RgpuError(
            f"{question}\nRefusing in non-interactive mode; pass --yes after the user confirms."
        )
    answer = input(question + " [y/N] ").strip().lower()
    return answer in ("y", "yes")


# ---------------------------------------------------------------------------
# host registry / passwordless bootstrap
# ---------------------------------------------------------------------------


def global_data() -> dict:
    return core.migrate_global_config(core.load_global_config())


def host_temp_config(alias: str, entry: dict) -> dict:
    return {
        "host": alias,
        "host_entry": dict(entry) if entry else {"alias": alias, "ssh_mode": "alias"},
        "ssh_args": list(core.DEFAULT_SSH_ARGS),
        "ssh_extra_args": [],
    }


def ssh_config_details(alias: str) -> dict:
    proc = subprocess.run(
        ["ssh", "-G", alias],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        return {}
    values: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        if " " in line:
            key, value = line.split(None, 1)
            values[key.lower()] = value.strip()
    port = values.get("port", "")
    return {
        "hostname": values.get("hostname", ""),
        "user": values.get("user", ""),
        "port": int(port) if port.isdigit() else 22,
        "identity_file": values.get("identityfile", ""),
    }


def detect_remote_defaults(config: dict) -> dict:
    command = 'printf "HOME=%s\\n" "$HOME"'
    try:
        proc = core.ssh_run(config, command, timeout=20)
    except Exception:
        return {}
    if proc.returncode != 0:
        return {}
    home = ""
    for line in proc.stdout.splitlines():
        key, _, value = line.partition("=")
        if key.strip() == "HOME":
            home = value.strip().rstrip("/")
    return {
        "home": home,
        "remote_root": f"{home}/work" if home else "",
    }


def host_add_internal(args) -> dict:
    hostname = (getattr(args, "hostname", "") or "").strip()
    user = (getattr(args, "user", "") or "").strip()
    port = int(getattr(args, "port", None) or 22)
    alias = getattr(args, "alias", None) or (
        core.alias_from_host(hostname, user, port) if hostname else ""
    )
    alias = core.slugify(alias, fallback="gpu-server") if alias else ""
    if not alias:
        raise core.RgpuError(
            "host add needs --alias, or --hostname and --user"
        )
    if not hostname or not user:
        details = ssh_config_details(alias)
        hostname = hostname or details.get("hostname", "")
        user = user or details.get("user", "")
        port = int(getattr(args, "port", None) or details.get("port") or 22)
        if not getattr(args, "identity_file", None) and details.get(
            "identity_file"
        ):
            args.identity_file = details["identity_file"]
    if not hostname or not user:
        raise core.RgpuError(
            "cannot determine hostname/user for this alias; pass "
            "--hostname and --user"
        )

    data = global_data()
    hosts = data.get("hosts", {})
    if alias in hosts and not getattr(args, "force", False):
        raise core.RgpuError(
            f"host alias {alias!r} already exists; use --force or another --alias"
        )

    ssh_hosts = core.list_ssh_hosts()
    alias_in_config = alias in ssh_hosts
    mode = (
        "direct"
        if getattr(args, "no_ssh_config", False)
        else (getattr(args, "ssh_mode", None) or "alias")
    )
    key = None
    fingerprint = ""
    key_created = False

    if mode == "alias" and alias_in_config:
        ok, detail = bootstrap.test_alias(alias)
        if not ok:
            raise core.RgpuError(
                f"Host {alias!r} already exists in ~/.ssh/config but passwordless "
                f"SSH fails:\n{detail}\n"
                "Choose another --alias, fix that block manually, or use "
                "--no-ssh-config to add a direct registry entry without touching "
                "~/.ssh/config."
            )
        details = ssh_config_details(alias)
        hostname = details.get("hostname") or hostname
        user = details.get("user") or user
        port = details.get("port") or port
        if details.get("identity_file"):
            key = Path(details["identity_file"]).expanduser()
    else:
        key, pubkey, key_created = bootstrap.ensure_key(
            alias, getattr(args, "identity_file", None)
        )
        ok, detail = bootstrap.test_direct(hostname, port, user, key)
        if not ok:
            password_env = (
                getattr(args, "password_env", None) or "RGPU_PASSWORD"
            )
            password = getattr(args, "password", "") or core.read_password(
                password_env, f"Password for {user}@{hostname}: "
            )
            if not password:
                raise core.RgpuError(
                    "passwordless SSH is not configured and no password was "
                    "provided.\nSet the password environment variable "
                    f"{password_env}, run interactively so rgpu can prompt, "
                    "or pass --identity-file with a working key.\n"
                    f"Detail: {detail}"
                )
            fingerprint = bootstrap.install_key(
                hostname, port, user, password, pubkey
            )
            ok, detail = bootstrap.test_direct(hostname, port, user, key)
            if not ok:
                raise core.RgpuError(
                    "key was installed but SSH still fails: " + detail
                )
        if mode == "alias":
            bootstrap.write_ssh_config(alias, hostname, port, user, key)
            ok, detail = bootstrap.test_alias(alias)
            if not ok:
                raise core.RgpuError(
                    "SSH config written but the alias test failed: " + detail
                )

    entry = {
        "alias": alias,
        "hostname": hostname,
        "port": port,
        "user": user,
        "identity_file": str(key) if key else "",
        "ssh_mode": mode,
        "remote_root": getattr(args, "remote_root", "") or "",
        "fingerprint": fingerprint,
        "key_created": key_created,
        "created_at": core.iso_now(),
    }
    detected = detect_remote_defaults(host_temp_config(alias, entry))
    if not entry["remote_root"]:
        entry["remote_root"] = detected.get("remote_root", "")
    if not entry["remote_root"]:
        raise core.RgpuError(
            "could not determine a remote root (no --remote-root and $HOME "
            "lookup failed). Pass --remote-root."
        )

    hosts[alias] = entry
    data["hosts"] = hosts
    if not data.get("default_host"):
        data["default_host"] = alias
    core.save_global_config(data)
    return entry


def remove_ssh_config_block(alias: str) -> bool:
    path = Path.home() / ".ssh" / "config"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="replace")
    pattern = re.compile(
        rf"\n?# rgpu:{re.escape(alias)} begin.*?# rgpu:{re.escape(alias)} end\n?",
        re.S,
    )
    new_text, count = pattern.subn("", text)
    if not count:
        return False
    backup = path.with_name(
        f"config.rgpu-backup-{core.iso_now().replace(':', '').replace('-', '')}"
    )
    backup.write_text(text, encoding="utf-8")
    path.write_text(new_text, encoding="utf-8")
    return True


def job_status(config: dict, job: dict) -> dict:
    log = job.get("log") or ""
    if job.get("mode") == "tmux" and job.get("session"):
        proc = core.ssh_run(
            config,
            f"tmux has-session -t {core.quote(job['session'])} 2>/dev/null "
            "&& echo alive || echo dead",
            timeout=20,
        )
        alive = proc.stdout.strip().endswith("alive")
        if alive:
            return {"state": "running", "rc": None}
    elif job.get("mode") == "nohup" and job.get("pid"):
        proc = core.ssh_run(
            config,
            f"kill -0 {int(job['pid'])} 2>/dev/null && echo alive || echo dead",
            timeout=20,
        )
        if proc.stdout.strip().endswith("alive"):
            return {"state": "running", "rc": None}

    if job.get("status") == "stopped":
        return {"state": "stopped", "rc": job.get("rc")}

    tail = ""
    if log:
        proc = core.ssh_run(
            config, f"tail -n 8 {core.quote(log)} 2>/dev/null", timeout=20
        )
        tail = proc.stdout
    for line in reversed(tail.splitlines()):
        if line.startswith("__RGP_EXIT__ "):
            try:
                rc = int(line.rsplit(" ", 1)[1])
            except Exception:
                rc = None
            return {"state": "failed" if rc else "finished", "rc": rc, "tail": tail}
    return {"state": "unknown", "rc": None, "tail": tail}


def save_jobs(paths: dict, jobs: dict) -> None:
    core.write_json(paths["jobs"], jobs)


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------


def cmd_setup(args) -> int:
    project = project_path(args)
    data = global_data()
    hosts = data.get("hosts", {})
    ssh_hosts = core.list_ssh_hosts()
    project_data = core.read_json(core.state_paths(project)["config"], {})
    if not isinstance(project_data, dict):
        project_data = {}
    project_fallback = {} if args.global_config else project_data

    host = (args.host or "").strip()
    if host and ("@" in host or ":" in host):
        spec = core.normalize_host_spec(host)
        args.hostname = args.hostname or spec.get("hostname")
        args.user = args.user or spec.get("user")
        args.port = args.port or spec.get("port")
        host = args.alias or core.alias_from_host(
            args.hostname or "", args.user or "", args.port
        )
        args.alias = host

    if not host:
        host = (
            ("" if args.global_config else project_data.get("host", ""))
            or data.get("default_host")
            or ""
        )

    if not host:
        known = sorted(set(hosts) | set(ssh_hosts))
        if args.yes or not sys.stdin.isatty():
            detail = f" (known: {', '.join(known)})" if known else ""
            raise core.RgpuError(
                "no host selected. Pass --host <alias>"
                + detail
                + " or --host user@hostname:port."
            )
        if known:
            print("known hosts:")
            for index, alias in enumerate(known, 1):
                print(f"  {index}. {alias}")
            answer = input("select a number, or enter user@hostname:port: ").strip()
            if answer.isdigit() and 1 <= int(answer) <= len(known):
                host = known[int(answer) - 1]
            else:
                host = answer
        else:
            host = input("host alias or user@hostname:port: ").strip()
        if not host:
            raise core.RgpuError("no host selected")
        if "@" in host or ":" in host:
            spec = core.normalize_host_spec(host)
            args.hostname = args.hostname or spec.get("hostname")
            args.user = args.user or spec.get("user")
            args.port = args.port or spec.get("port")
            host = args.alias or core.alias_from_host(
                args.hostname or "", args.user or "", args.port
            )
            args.alias = host

    entry = hosts.get(host) or {"alias": host, "ssh_mode": "alias"}
    if entry.get("ssh_mode", "alias") == "alias" and not entry.get("hostname"):
        details = ssh_config_details(host)
        if details:
            entry = {**details, **entry}
            hosts[host] = entry
    temp = host_temp_config(host, entry)
    ok, detail = core.ssh_test(temp, "true", timeout=15)

    if not ok:
        password_env = args.password_env or "RGPU_PASSWORD"
        password = ""
        if args.hostname and args.user:
            password = core.read_password(
                password_env,
                f"Password for {args.user}@{args.hostname}: ",
            )
            args.password = password
        can_bootstrap = bool(args.hostname and args.user) and bool(
            password or args.identity_file
        )
        if not can_bootstrap:
            raise core.RgpuError(
                f"passwordless SSH failed for host {host!r}:\n{detail}\n"
                "Configure it with `rgpu host add ...`, or pass "
                "--hostname/--user/--identity-file/--password-env to setup."
            )
        args.alias = args.alias or host
        entry = host_add_internal(args)
        host = entry["alias"]
        hosts = global_data().get("hosts", {})
        temp = host_temp_config(host, entry)
        ok, detail = core.ssh_test(temp, "true", timeout=15)
        if not ok:
            raise core.RgpuError(
                "host setup succeeded but the SSH test failed: " + detail
            )
    elif host not in hosts:
        details = ssh_config_details(host)
        entry = {
            "alias": host,
            "ssh_mode": "alias",
            "hostname": details.get("hostname", ""),
            "user": details.get("user", ""),
            "port": details.get("port", 22),
            "identity_file": details.get("identity_file", ""),
            "remote_root": "",
        }
        hosts[host] = entry

    detected = detect_remote_defaults(temp)
    remote_root = (
        args.remote_root
        or project_fallback.get("remote_root")
        or entry.get("remote_root")
        or data.get("remote_root")
        or detected.get("remote_root")
        or ""
    ).rstrip("/")
    if not remote_root:
        raise core.RgpuError(
            "remote_root is empty. Pass --remote-root <absolute path>."
        )
    transport = (
        args.transport
        or project_fallback.get("transport")
        or entry.get("transport")
        or data.get("transport")
        or "auto"
    )

    entry_update = {
        "remote_root": remote_root,
        "transport": transport,
    }
    if args.global_config:
        entry = {**entry, **entry_update}
        data["default_host"] = host
        data["remote_root"] = remote_root
        data["transport"] = transport
    else:
        # Project-specific overrides must not rewrite the host's defaults.
        entry = {
            **entry,
            **{
                key: value
                for key, value in entry_update.items()
                if not entry.get(key)
            },
        }
    hosts[host] = entry
    data["hosts"] = hosts
    if not data.get("default_host"):
        data["default_host"] = host
    core.save_global_config(data)
    if args.global_config:
        path = core.global_config_path()
        kind = "global"
    else:
        project_cfg = {
            "host": host,
            "remote_root": remote_root,
            "transport": transport,
        }
        path = core.save_project_config(project, project_cfg)
        kind = "project"

    if args.gitignore:
        core.ensure_gitignore(project)
    entry = global_data().get("hosts", {}).get(host, entry)
    target = entry.get("hostname") or host
    print(f"{kind} config: {path}")
    print(f"host: {host}")
    print(
        "connection: "
        f"{entry.get('user', '')}@{target}:{entry.get('port', '')} "
        f"({entry.get('ssh_mode', 'alias')})"
    )
    print(f"remote root: {remote_root}")
    print(f"project folder: {project.name}")
    print(f"remote dir: {posixpath.join(remote_root, project.name)}")
    print("remote folder name is always the local project folder name (1:1).")
    print("next: python rgpu.py doctor")
    return 0


def cmd_open(args) -> int:
    project, config, paths = load(args)
    ensure_remote(project, config, quiet=True)
    data = ensure_session(project, config, paths)
    status = session_request(data, {"op": "status"})
    print(
        f"connected: {config['host']}\n"
        f"remote: {config['remote_dir']}\n"
        f"cwd: {status.get('cwd')}\n"
        f"reconnects: {status.get('reconnect_count', 0)}"
    )
    return 0


def cmd_close(args) -> int:
    project, config, paths = load(args)
    data = read_session(paths)
    if not data or not ping_session(data):
        print("not running")
        return 0
    try:
        session_request(data, {"op": "close"}, timeout=5)
    except Exception:
        pass
    time.sleep(0.5)
    try:
        paths["session"].unlink()
    except Exception:
        pass
    print("closed")
    return 0


def cmd_status(args) -> int:
    project, config, paths = load(args)
    data = read_session(paths)
    if not data or not ping_session(data):
        print("not running")
        return 0
    status = session_request(data, {"op": "status"})
    jobs = core.read_json(paths["jobs"], {})
    print(
        f"connected: {status.get('connected')}\n"
        f"host: {data.get('host')}\n"
        f"remote: {data.get('remote_dir')}\n"
        f"cwd: {status.get('cwd')}\n"
        f"active_command: {status.get('active')}\n"
        f"reconnects: {status.get('reconnect_count', 0)}\n"
        f"jobs: {len(jobs)}"
    )
    return 0


def cmd_ensure(args) -> int:
    project, config, paths = load(args)
    ensure_remote(project, config, adopt=args.adopt, quiet=False)
    return 0


def cmd_run(args) -> int:
    project, config, paths = load(args)
    command = " ".join(args.cmd).strip()
    if not command:
        raise core.RgpuError("empty command")
    ensure_remote(project, config, quiet=True)
    data = ensure_session(project, config, paths)

    log_path = paths["logs"] / f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}.log"
    collected: list[str] = []
    seq = None
    rc = None
    timed_out = False
    with open(log_path, "w", encoding="utf-8") as log:
        log.write(f"# command: {command}\n# started: {core.iso_now()}\n\n")
        for message in session_stream(
            data,
            {"op": "run", "cmd": command, "timeout": args.timeout},
            timeout=args.timeout + 15,
        ):
            kind = message.get("type")
            if kind == "start":
                seq = message.get("id")
                log.write(f"# seq: {seq}\n")
            elif kind == "chunk":
                text = message.get("data") or ""
                collected.append(text)
                log.write(text)
                if not args.json:
                    sys.stdout.write(text)
                    sys.stdout.flush()
            elif kind == "end":
                rc = int(message.get("rc") or 0)
                log.write(f"\n# exit: {rc}\n")
                break
            elif kind == "timeout":
                seq = message.get("id")
                timed_out = True
                break
            elif kind == "busy":
                raise core.RgpuError(
                    f"persistent shell busy with command {message.get('id')}; "
                    "use `rgpu wait <id>`"
                )
            elif kind in ("error", "lost"):
                raise core.RgpuError(message.get("message") or "remote command failed")

    if args.json:
        core.print_json(
            {
                "id": seq,
                "rc": rc,
                "timed_out": timed_out,
                "output": "".join(collected),
                "log": str(log_path),
            }
        )
    if timed_out:
        print(
            f"\n[still running] id={seq}; use `rgpu wait {seq}` or check the job log",
            file=sys.stderr,
        )
        return 124
    return rc if rc is not None else 1


def cmd_wait(args) -> int:
    project, config, paths = load(args)
    ensure_remote(project, config, quiet=True)
    data = ensure_session(project, config, paths)
    rc = None
    for message in session_stream(
        data, {"op": "wait", "id": args.id, "timeout": args.timeout}, timeout=args.timeout + 15
    ):
        kind = message.get("type")
        if kind == "chunk":
            sys.stdout.write(message.get("data") or "")
            sys.stdout.flush()
        elif kind == "end":
            rc = int(message.get("rc") or 0)
            break
        elif kind == "timeout":
            print(f"\n[still running] id={args.id}", file=sys.stderr)
            return 124
        elif kind in ("error", "lost"):
            raise core.RgpuError(message.get("message") or "wait failed")
    return rc if rc is not None else 1


def cmd_push(args) -> int:
    project, config, paths = load(args)
    ensure_remote(project, config, quiet=True)
    transport, reason = core.choose_transport(config, paths["cache"], args.transport)
    print(f"transport: {transport} ({reason})")
    if args.prune and transport != "rsync":
        raise core.RgpuError(
            "--prune is only supported with rsync. Use --transport rsync, or delete "
            "stale files manually after reviewing the dry-run."
        )
    if args.prune:
        confirm(
            f"Prune will delete remote files under {config['remote_dir']} that are "
            "not present locally. Continue?",
            args.yes,
        )
    result = None
    last_error = None
    for attempt in range(2):
        try:
            result = sync.push(
                project,
                config,
                transport,
                dry_run=args.dry_run,
                prune=args.prune,
            )
            if result.get("rc") == 0:
                break
            last_error = f"transport exited {result.get('rc')}"
        except core.RgpuError as exc:
            last_error = str(exc)
            fatal = (
                "not installed locally" in last_error
                or "not found locally" in last_error
                or "was requested but" in last_error
            )
            if attempt == 0 and not fatal:
                print("push failed; retrying once...", file=sys.stderr)
                time.sleep(2)
                continue
            raise
        if attempt == 0:
            print("push failed; retrying once...", file=sys.stderr)
            time.sleep(2)
    if result is None or result.get("rc") != 0:
        raise core.RgpuError(f"push failed: {last_error}")
    if result.get("stdout"):
        print(result["stdout"], end="" if result["stdout"].endswith("\n") else "\n")
    if result.get("stderr"):
        print(result["stderr"], file=sys.stderr)
    return 0


def cmd_pull(args) -> int:
    project, config, paths = load(args)
    ensure_remote(project, config, quiet=True)
    size = sync.remote_size(config, args.remote_path)
    limit = int(config.get("pull_confirm_mb") or 2048) * 1024 * 1024
    if size > limit and not args.yes:
        confirm(
            f"Remote path is {core.human_size(size)}. Pull it to the local machine?",
            args.yes,
        )
    transport, reason = core.choose_transport(config, paths["cache"], args.transport)
    print(f"transport: {transport} ({reason})")
    basename = posixpath.basename(args.remote_path.rstrip("/")) or "artifact"
    if args.local_path:
        local = local_path_for(project, args.local_path)
        if (local.exists() and local.is_dir()) or str(args.local_path).endswith(
            ("/", "\\")
        ):
            local = local / basename
        local_path = str(local)
    else:
        rel = Path(args.remote_path.replace("\\", "/"))
        if args.remote_path.startswith("/") or ".." in rel.parts:
            local_path = str(project / basename)
        else:
            local_path = str(project / rel)
    result = sync.pull(config, args.remote_path, local_path, transport)
    print(f"pulled: {result['target']}")
    if args.verify:
        verification = sync.verify(config, args.remote_path, result["target"])
        if verification.get("kind") == "file":
            ok = verification.get("match")
            print(f"verify: {'ok' if ok else 'MISMATCH'} (sha256/size)")
            return 0 if ok else 1
    return 0


def cmd_verify(args) -> int:
    project, config, paths = load(args)
    ensure_remote(project, config, quiet=True)
    local_path = (
        str(local_path_for(project, args.local_path)) if args.local_path else None
    )
    result = sync.verify(config, args.path, local_path)
    core.print_json(result)
    if result.get("kind") == "file" and result.get("local_path"):
        return 0 if result.get("match") else 1
    return 0


def _build_job_wrapper(
    config: dict,
    run_id: str,
    command: str | None,
    script: str | None,
    gpu: str | None,
) -> tuple[str, str, str]:
    """Return (remote wrapper path, remote log path, wrapper text).

    The wrapper is generic: it only cds to source, optionally pins a GPU and
    runs either the user's script or command. Environment activation, output
    layout and GPU choice are the caller's business.
    """
    remote_dir = config["remote_dir"]
    control = posixpath.join(remote_dir, ".rgpu", "jobs")
    wrapper = posixpath.join(control, f"{run_id}.sh")
    log = posixpath.join(remote_dir, "logs", f"{run_id}.log")
    lines = [
        "#!/usr/bin/env bash",
        "set -u",
        f"cd {core.quote(core.source_dir(config))}",
        f'echo "START $(date -Is) HOST $(hostname) RUN {run_id}"',
    ]
    if gpu is not None:
        lines.append(f"export CUDA_VISIBLE_DEVICES={core.quote(str(gpu))}")
    if script:
        lines.append(f"bash {core.quote(script)}")
    else:
        lines.append(command or "true")
    lines += [
        "rc=$?",
        'echo "__RGP_EXIT__ $rc"',
        "exit $rc",
        "",
    ]
    return wrapper, log, "\n".join(lines)


def cmd_job(args) -> int:
    project, config, paths = load(args)
    ensure_remote(project, config, quiet=True)
    data = ensure_session(project, config, paths)
    name = core.slugify(args.name or "")
    if not name or name == "job":
        raise core.RgpuError("--name is required (letters, digits, -, _)")
    run_id = name
    session_name = core.slugify(f"{config['project_name']}-{run_id}")
    source = core.source_dir(config)

    jobs = core.read_json(paths["jobs"], {})
    existing = jobs.get(run_id)
    if existing and existing.get("session"):
        _rc, output = run_capture(
            data,
            f"tmux has-session -t {core.quote(existing['session'])} 2>/dev/null "
            "&& echo alive || echo dead",
            timeout=20,
        )
        if "alive" in output:
            raise core.RgpuError(
                f"job {run_id!r} is already running in tmux session "
                f"{existing['session']!r}; use a different --name or stop it first"
            )
    _rc, output = run_capture(
        data,
        f"tmux has-session -t {core.quote(session_name)} 2>/dev/null "
        "&& echo alive || echo dead",
        timeout=20,
    )
    if "alive" in output:
        raise core.RgpuError(
            f"tmux session {session_name!r} already exists but is not in .rgpu/jobs.json"
        )

    gpu = None
    if args.gpu and args.gpu not in ("none", "cpu", "-1", "no"):
        if not re.fullmatch(r"[0-9,]+", args.gpu):
            raise core.RgpuError("--gpu expects an index/list like 0 or 0,1, or none")
        gpu = args.gpu

    script_path = None
    command = None
    if args.script:
        raw_script = args.script.replace("\\", "/")
        script_path = (
            posixpath.normpath(raw_script)
            if raw_script.startswith("/")
            else posixpath.normpath(posixpath.join(source, raw_script))
        )
    cmd_args = list(args.cmd)
    if cmd_args and cmd_args[0] == "--":
        cmd_args = cmd_args[1:]
    if script_path and cmd_args:
        raise core.RgpuError("use either --script or a command, not both")
    if cmd_args:
        command = cmd_args[0] if len(cmd_args) == 1 else " ".join(
            shlex.quote(value) for value in cmd_args
        )
    if not script_path and not command:
        raise core.RgpuError(
            "nothing to run; use --script <path> or: rgpu job --name x -- <command>"
        )

    wrapper, log, wrapper_text = _build_job_wrapper(
        config, run_id, command, script_path, gpu
    )
    session_put(data, f".rgpu/jobs/{run_id}.sh", wrapper_text)
    _rc, output = run_capture(
        data, f"chmod +x {core.quote(wrapper)}", timeout=20
    )
    if _rc != 0:
        raise core.RgpuError("failed to chmod job wrapper")

    tmux_cmd = (
        f"mkdir -p {core.quote(posixpath.dirname(log))} && "
        f"tmux new-session -d -s {core.quote(session_name)} "
        f"-c {core.quote(source)} "
        f"\"bash {core.quote(wrapper)} > {core.quote(log)} 2>&1\""
    )
    _rc, output = run_capture(data, tmux_cmd, timeout=30)
    mode = "tmux"
    if _rc != 0:
        pid_cmd = (
            f"mkdir -p {core.quote(posixpath.dirname(log))} && "
            f"cd {core.quote(source)} && "
            f"setsid nohup bash {core.quote(wrapper)} > {core.quote(log)} 2>&1 "
            "< /dev/null & echo $!"
        )
        _rc, output = run_capture(data, pid_cmd, timeout=30)
        if _rc != 0:
            raise core.RgpuError("failed to start job:\n" + output)
        mode = "nohup"
        session_name = None
        pid = output.strip().splitlines()[-1].strip()
    else:
        pid = None

    started_at = core.iso_now()
    jobs[run_id] = {
        "name": run_id,
        "mode": mode,
        "session": session_name,
        "pid": pid,
        "gpu": gpu,
        "command": command,
        "script": script_path,
        "log": log,
        "started_at": started_at,
        "status": "running",
    }
    save_jobs(paths, jobs)

    time.sleep(3)
    if mode == "tmux":
        _rc, output = run_capture(
            data,
            f"tmux has-session -t {core.quote(session_name)} 2>/dev/null "
            "&& echo alive || echo dead",
            timeout=20,
        )
        if "alive" not in output:
            _rc, tail = run_capture(
                data, f"tail -n 60 {core.quote(log)}", timeout=20
            )
            match = re.search(r"__RGP_EXIT__ (\d+)", tail)
            exit_code = int(match.group(1)) if match else None
            if exit_code == 0:
                jobs[run_id]["status"] = "finished"
                jobs[run_id]["rc"] = 0
                save_jobs(paths, jobs)
                print(f"job: {run_id}")
                print(f"mode: {mode}")
                print(f"gpu: {gpu if gpu is not None else 'none'}")
                print(f"log: {log}")
                print("job finished before the 3s probe.")
                return 0
            jobs[run_id]["status"] = "failed"
            jobs[run_id]["rc"] = exit_code
            save_jobs(paths, jobs)
            raise core.RgpuError(
                "job exited before the 3s probe"
                + (f" with code {exit_code}" if exit_code is not None else "")
                + "; log tail:\n"
                + (tail or output)
            )

    _rc, tail = run_capture(data, f"tail -n 15 {core.quote(log)}", timeout=20)
    print(f"job: {run_id}")
    print(f"mode: {mode}")
    if session_name:
        print(f"session: {session_name}")
    print(f"gpu: {gpu if gpu is not None else 'none'}")
    print(f"log: {log}")
    if tail.strip():
        print("--- log head ---")
        print(tail.rstrip())
    print("next: python rgpu.py jobs")
    print(f"      python rgpu.py logs {run_id} --tail 80")
    return 0


def cmd_jobs(args) -> int:
    project, config, paths = load(args)
    jobs = core.read_json(paths["jobs"], {})
    if not jobs:
        print("no jobs")
        return 0
    rows = []
    changed = False
    for name, job in jobs.items():
        status = job_status(config, job)
        if status.get("state") != job.get("status"):
            job["status"] = status.get("state")
            job["rc"] = status.get("rc")
            changed = True
        rows.append(
            [
                name,
                status.get("state", "?"),
                "none" if job.get("gpu") is None else str(job.get("gpu")),
                job.get("started_at", "")[:19],
                job.get("log", ""),
            ]
        )
    if changed:
        save_jobs(paths, jobs)
    if args.json:
        core.print_json(jobs)
    else:
        print(core.format_table(["NAME", "STATUS", "GPU", "STARTED", "LOG"], rows))
    return 0


def cmd_logs(args) -> int:
    project, config, paths = load(args)
    ensure_remote(project, config, quiet=True)
    jobs = core.read_json(paths["jobs"], {})
    job = jobs.get(args.name)
    if not job:
        raise core.RgpuError(f"unknown job {args.name!r}; run `rgpu jobs`")
    data = ensure_session(project, config, paths)
    if args.follow:
        # The remote `timeout` prevents a timed-out follow from leaving a
        # `tail -f` process holding the persistent shell.
        command = (
            f"timeout {int(args.timeout)}s tail -n {int(args.tail)} -f "
            f"{core.quote(job['log'])}"
        )
    else:
        command = f"tail -n {int(args.tail)} {core.quote(job['log'])}"
    timeout = args.timeout + (2 if args.follow else 0)
    rc = None
    for message in session_stream(
        data, {"op": "run", "cmd": command, "timeout": timeout}, timeout=timeout + 10
    ):
        kind = message.get("type")
        if kind == "chunk":
            sys.stdout.write(message.get("data") or "")
            sys.stdout.flush()
        elif kind == "end":
            rc = int(message.get("rc") or 0)
            break
        elif kind == "timeout":
            print("\n[follow stopped at timeout]", file=sys.stderr)
            return 124
        elif kind in ("error", "lost", "busy"):
            raise core.RgpuError(message.get("message") or "logs failed")
    return rc if rc is not None else 0


def cmd_stop(args) -> int:
    project, config, paths = load(args)
    ensure_remote(project, config, quiet=True)
    jobs = core.read_json(paths["jobs"], {})
    job = jobs.get(args.name)
    if not job:
        raise core.RgpuError(f"unknown job {args.name!r}; run `rgpu jobs`")
    confirm(f"Stop job {args.name!r}?", args.yes)
    data = ensure_session(project, config, paths)
    if job.get("mode") == "tmux" and job.get("session"):
        run_capture(
            data,
            f"tmux send-keys -t {core.quote(job['session'])} C-c 2>/dev/null || true",
            timeout=20,
        )
        time.sleep(2)
        run_capture(
            data,
            f"tmux kill-session -t {core.quote(job['session'])} 2>/dev/null || true",
            timeout=20,
        )
    elif job.get("pid"):
        run_capture(data, f"kill -TERM {int(job['pid'])} 2>/dev/null || true", timeout=20)
    job["status"] = "stopped"
    save_jobs(paths, jobs)
    print(f"stopped: {args.name}")
    return 0


def cmd_attach(args) -> int:
    project, config, paths = load(args)
    jobs = core.read_json(paths["jobs"], {})
    job = jobs.get(args.name)
    if not job or job.get("mode") != "tmux" or not job.get("session"):
        raise core.RgpuError(f"job {args.name!r} is not a tmux job")
    print(f'ssh -t {config["host"]} "tmux attach -t {job["session"]}"')
    return 0


def cmd_doctor(args) -> int:
    project, config, paths = load(args)
    local_rows = [
        ["python", sys.version.split()[0], "ok"],
        ["platform", "windows" if core.is_windows() else sys.platform, "ok"],
        ["ssh", core.which("ssh") or "MISSING", "ok" if core.which("ssh") else "fail"],
        ["tar", core.which("tar") or "MISSING", "ok" if core.which("tar") else "fail"],
        ["rsync", core.which("rsync") or "none", "ok" if core.which("rsync") else "warn"],
    ]
    print(core.format_table(["LOCAL", "VALUE", "STATUS"], local_rows))
    print()

    remote_dir = config["remote_dir"]
    script = f"""
echo __HOST__ $(hostname)
echo __USER__ $(whoami)
echo __UNAME__ $(uname -srm)
echo __TMUX__ $(command -v tmux || true)
echo __TMUXV__ $(tmux -V 2>/dev/null || true)
echo __SCREEN__ $(command -v screen || true)
echo __RSYNC__ $(command -v rsync || true)
echo __RSYNCV__ $(rsync --version 2>/dev/null | head -n 1)
echo __CONDA__ $(command -v conda || true)
echo __PY__ $(python --version 2>&1 || true)
echo __GPU_BEGIN__
nvidia-smi --query-gpu=index,name,memory.total,memory.free --format=csv,noheader,nounits 2>/dev/null || true
echo __GPU_END__
echo __DF_BEGIN__
df -h {core.quote(config['remote_root'])} 2>/dev/null | tail -n +2 || true
df -i {core.quote(config['remote_root'])} 2>/dev/null | tail -n +2 || true
echo __DF_END__
echo __DIR_BEGIN__
ls -ld {core.quote(remote_dir)} 2>&1 || true
ls -ld {core.quote(core.source_dir(config))} 2>&1 || true
ls -ld {core.quote(posixpath.join(remote_dir, 'data'))} {core.quote(posixpath.join(remote_dir, 'logs'))} 2>&1 || true
cat {core.quote(posixpath.join(remote_dir, '.rgpu-remote.json'))} 2>/dev/null || true
echo
echo __DIR_END__
"""
    try:
        proc = core.ssh_run(config, script, timeout=60)
    except subprocess.TimeoutExpired:
        print("remote probe timed out", file=sys.stderr)
        return 1
    if proc.returncode != 0:
        print("remote probe failed:\n" + (proc.stderr or proc.stdout), file=sys.stderr)
        return 1

    values: dict[str, str] = {}
    sections: dict[str, list[str]] = {"GPU": [], "DF": [], "DIR": []}
    current = None
    for line in proc.stdout.splitlines():
        stripped = line.strip()
        marker = re.match(r"^__([A-Za-z0-9_]+)__\s*(.*)$", stripped)
        if marker:
            key, value = marker.group(1), marker.group(2)
            if key.endswith("_BEGIN"):
                current = key[:-6]
                continue
            if key.endswith("_END"):
                current = None
                continue
            values[key] = value
            continue
        if current:
            sections.setdefault(current, []).append(line)

    remote_rows = [
        ["host", values.get("HOST", "?"), "ok"],
        ["user", values.get("USER", "?"), "ok"],
        ["os", values.get("UNAME", "?"), "ok"],
        ["tmux", values.get("TMUXV") or values.get("TMUX") or "MISSING", "ok" if values.get("TMUX") else "warn"],
        ["rsync", values.get("RSYNCV") or values.get("RSYNC") or "MISSING", "ok" if values.get("RSYNC") else "warn"],
        ["conda", values.get("CONDA", "MISSING"), "ok" if values.get("CONDA") else "warn"],
        ["python", values.get("PY", "?"), "ok"],
    ]
    print(core.format_table(["REMOTE", "VALUE", "STATUS"], remote_rows))
    print()

    if sections["GPU"]:
        print("GPU (index, name, total MiB, free MiB):")
        for line in sections["GPU"]:
            print("  " + line)
    if sections["DF"]:
        print("DISK:")
        for line in sections["DF"]:
            print("  " + line)
    if sections["DIR"]:
        print("REMOTE DIR:")
        for line in sections["DIR"]:
            print("  " + line)

    return 0


def cmd_host_add(args) -> int:
    entry = host_add_internal(args)
    if getattr(args, "json", False):
        core.print_json(entry)
    else:
        target = entry.get("hostname") or entry.get("alias")
        print(f"host: {entry['alias']}")
        print(
            "connection: "
            f"{entry.get('user', '')}@{target}:{entry.get('port', '')} "
            f"({entry.get('ssh_mode', 'alias')})"
        )
        print(f"identity: {entry.get('identity_file') or '(ssh config)'}")
        if entry.get("fingerprint"):
            print(f"host key: {entry['fingerprint']}")
        print(f"remote root: {entry.get('remote_root')}")
    return 0


def cmd_host_list(args) -> int:
    data = global_data()
    hosts = dict(data.get("hosts", {}))
    for alias in core.list_ssh_hosts():
        if alias not in hosts:
            details = ssh_config_details(alias)
            hosts[alias] = {
                "alias": alias,
                "ssh_mode": "alias",
                **details,
            }
    default = data.get("default_host", "")
    rows = []
    for alias in sorted(hosts):
        entry = hosts[alias]
        if entry.get("ssh_mode", "alias") == "alias" and not entry.get("hostname"):
            details = ssh_config_details(alias)
            if details:
                entry = {**details, **entry}
                hosts[alias] = entry
        if args.test:
            ok, _detail = core.ssh_test(host_temp_config(alias, entry))
            status = "ok" if ok else "FAIL"
        else:
            status = "registered" if alias in data.get("hosts", {}) else "ssh-config"
        rows.append(
            [
                alias,
                entry.get("hostname", ""),
                entry.get("user", ""),
                str(entry.get("port", "")),
                entry.get("ssh_mode", "alias"),
                "yes" if alias == default else "",
                status,
            ]
        )
    if args.json:
        core.print_json({"default_host": default, "hosts": hosts})
    else:
        print(
            core.format_table(
                ["ALIAS", "HOST", "USER", "PORT", "MODE", "DEFAULT", "STATUS"],
                rows,
            )
        )
    return 0


def cmd_host_test(args) -> int:
    data = global_data()
    entry = data.get("hosts", {}).get(args.alias) or {
        "alias": args.alias,
        "ssh_mode": "alias",
    }
    ok, detail = core.ssh_test(host_temp_config(args.alias, entry), timeout=20)
    print(f"{args.alias}: {'ok' if ok else 'FAIL'}")
    if detail:
        print(detail, file=sys.stdout if ok else sys.stderr)
    return 0 if ok else 1


def cmd_host_remove(args) -> int:
    data = global_data()
    hosts = data.get("hosts", {})
    if args.alias not in hosts:
        raise core.RgpuError(f"host {args.alias!r} is not in the registry")
    confirm(f"Remove host {args.alias!r} from the registry?", args.yes)
    hosts.pop(args.alias, None)
    data["hosts"] = hosts
    if data.get("default_host") == args.alias:
        data["default_host"] = next(iter(hosts), "")
    core.save_global_config(data)
    if args.remove_ssh_config:
        removed = remove_ssh_config_block(args.alias)
        print(f"ssh config block removed: {removed}")
    print(f"removed: {args.alias}")
    return 0


def cmd_use(args) -> int:
    project = project_path(args)
    paths = core.ensure_state_dir(project)
    data = core.read_json(paths["config"], {})
    if not isinstance(data, dict):
        data = {}
    data["host"] = args.alias
    core.write_json(paths["config"], data)
    known = set(global_data().get("hosts", {})) | set(core.list_ssh_hosts())
    if args.alias not in known:
        print(
            f"warning: {args.alias!r} is not in the host registry or "
            "~/.ssh/config yet",
            file=sys.stderr,
        )
    print(f"project host: {args.alias}")
    return 0


def cmd_version(args) -> int:
    print(core.VERSION)
    return 0


# ---------------------------------------------------------------------------
# argparse
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rgpu",
        description="Keep code local, run GPU training and dataset downloads on a remote server.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--project", default=".", help="local project root (default: cwd)")
    common.add_argument("-v", "--verbose", action="store_true")

    def add(name: str, func, help_text: str, **kwargs):
        item = sub.add_parser(name, parents=[common], help=help_text, **kwargs)
        item.set_defaults(func=func)
        return item

    p = add("setup", cmd_setup, "select a host and write the project/global config")
    p.add_argument("--host", help="SSH alias or user@hostname:port")
    p.add_argument("--alias", help="alias to create/use for a raw host")
    p.add_argument("--hostname")
    p.add_argument("--port", type=int)
    p.add_argument("--user")
    p.add_argument("--identity-file")
    p.add_argument("--password-env", default="RGPU_PASSWORD")
    p.add_argument("--ssh-mode", choices=["alias", "direct"])
    p.add_argument("--no-ssh-config", action="store_true")
    p.add_argument("--force", action="store_true")
    p.add_argument("--remote-root")
    p.add_argument("--transport", choices=["auto", "rsync", "tar"], default=None)
    p.add_argument("--gitignore", action="store_true", help="append .rgpu/ to .gitignore")
    p.add_argument(
        "--global",
        action="store_true",
        dest="global_config",
        help="write the global host registry for all projects",
    )
    p.add_argument("--yes", action="store_true")

    add("open", cmd_open, "start or reuse the persistent SSH session")
    add("close", cmd_close, "stop the persistent SSH session (tmux jobs keep running)")
    add("status", cmd_status, "show session status")
    add("ensure", cmd_ensure, "create the same-named remote workdir").add_argument(
        "--adopt", action="store_true", help="adopt an existing non-empty dir"
    )
    add("doctor", cmd_doctor, "check local + remote prerequisites")

    p = add("push", cmd_push, "sync local code to the remote workdir")
    p.add_argument("--transport", choices=["auto", "rsync", "tar"])
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--prune", action="store_true", help="rsync --delete (requires --yes)")
    p.add_argument("--yes", action="store_true")

    p = add("pull", cmd_pull, "pull a remote artifact or result directory")
    p.add_argument("remote_path")
    p.add_argument("local_path", nargs="?")
    p.add_argument("--transport", choices=["auto", "rsync", "tar"])
    p.add_argument("--verify", action="store_true", default=True)
    p.add_argument("--yes", action="store_true")

    p = add("verify", cmd_verify, "verify a remote artifact (size/sha256)")
    p.add_argument("path")
    p.add_argument("--local-path")

    p = add("run", cmd_run, "run a short command in the persistent shell")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.add_argument("cmd", nargs=argparse.REMAINDER)
    p.add_argument("--timeout", type=float, default=120)

    p = add("wait", cmd_wait, "wait for a previously timed-out command")
    p.add_argument("id", type=int)
    p.add_argument("--timeout", type=float, default=120)

    p = add("job", cmd_job, "launch a detached tmux job")
    p.add_argument("--name", required=True)
    p.add_argument(
        "--gpu",
        default=None,
        help="CUDA_VISIBLE_DEVICES value like 0 or 0,1; omit or use none for no pin",
    )
    p.add_argument("--script", help="script path relative to source/ or absolute")
    p.add_argument("cmd", nargs=argparse.REMAINDER)

    p = add("jobs", cmd_jobs, "list jobs and status")
    p.add_argument("--json", action="store_true", help="machine-readable output")

    p = add("logs", cmd_logs, "show a job log")
    p.add_argument("name")
    p.add_argument("--tail", type=int, default=80)
    p.add_argument("--follow", action="store_true")
    p.add_argument("--timeout", type=float, default=120)

    p = add("stop", cmd_stop, "stop a job")
    p.add_argument("name")
    p.add_argument("--yes", action="store_true")

    p = add("attach", cmd_attach, "print the ssh command to attach to a tmux job")
    p.add_argument("name")

    host_parser = sub.add_parser("host", help="manage server connections")
    host_sub = host_parser.add_subparsers(dest="host_command", required=True)

    p = host_sub.add_parser("list", parents=[common], help="list known hosts")
    p.add_argument("--test", action="store_true", help="test passwordless SSH")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_host_list)

    p = host_sub.add_parser("test", parents=[common], help="test one host")
    p.add_argument("alias")
    p.set_defaults(func=cmd_host_test)

    p = host_sub.add_parser(
        "add", parents=[common], help="add a host and configure passwordless SSH"
    )
    p.add_argument("--alias")
    p.add_argument("--hostname")
    p.add_argument("--port", type=int, default=22)
    p.add_argument("--user")
    p.add_argument("--identity-file")
    p.add_argument("--password-env", default="RGPU_PASSWORD")
    p.add_argument("--ssh-mode", choices=["alias", "direct"])
    p.add_argument("--no-ssh-config", action="store_true")
    p.add_argument("--remote-root")
    p.add_argument("--force", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_host_add)

    p = host_sub.add_parser("remove", parents=[common], help="remove a host")
    p.add_argument("alias")
    p.add_argument("--remove-ssh-config", action="store_true")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(func=cmd_host_remove)

    p = add("use", cmd_use, "select a host for this project")
    p.add_argument("alias")

    add("version", cmd_version, "print version")
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except core.RgpuError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except subprocess.TimeoutExpired as exc:
        print(f"ERROR: timed out: {exc}", file=sys.stderr)
        return 124
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
