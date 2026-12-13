#!/usr/bin/env python3
"""rgpu - keep code local, run GPU work on a remote Linux server.

Execution model: every command is a short SSH call. Long work is handed to a
remote scheduler (tmux, Slurm sbatch, or a Kubernetes Job). There is no local
daemon and no persistent remote shell.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import posixpath
import re
import shlex
import subprocess
import sys
import time
import uuid
from pathlib import Path

import rgpu_bootstrap as bootstrap
import rgpu_core as core
import rgpu_sched as sched
import rgpu_sync as sync


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------


def project_path(args) -> Path:
    return Path(getattr(args, "project", ".")).resolve()


def load(args, create: bool = False) -> tuple[Path, dict, dict]:
    project = project_path(args)
    config = core.load_config(project)
    core.validate_config(config)
    paths = core.ensure_state_dir(project) if create else core.state_paths(project)
    paths["project"] = project
    return project, config, paths


def confirm(question: str, yes: bool) -> None:
    if yes:
        return
    if not sys.stdin.isatty():
        raise core.RgpuError(question + " (pass --yes to confirm)")
    answer = input(question + " [y/N] ").strip().lower()
    if answer not in ("y", "yes"):
        raise core.RgpuError("cancelled")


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
        key, _, value = line.partition(" ")
        values[key.lower()] = value.strip()
    return {
        "hostname": values.get("hostname", ""),
        "user": values.get("user", ""),
        "port": values.get("port", "22"),
        "identity_file": values.get("identityfile", ""),
    }


def detect_remote_defaults(config: dict) -> dict:
    try:
        proc = core.ssh_run(config, 'printf "HOME=%s\\n" "$HOME"', timeout=20)
    except Exception:
        return {}
    if proc.returncode != 0:
        return {}
    home = ""
    for line in proc.stdout.splitlines():
        key, _, value = line.partition("=")
        if key.strip() == "HOME":
            home = value.strip().rstrip("/")
    return {"home": home, "remote_root": f"{home}/work" if home else ""}


def _save_project_id(project: Path, project_id: str) -> None:
    path = core.state_paths(project)["config"]
    data = core.read_json(path, {})
    if not isinstance(data, dict):
        data = {}
    if data.get("project_id") != project_id:
        data["project_id"] = project_id
        core.write_json(path, data)


def ensure_remote(
    project: Path, config: dict, quiet: bool = False, adopt: bool = False
) -> dict:
    remote_dir = config["remote_dir"]
    marker_path = posixpath.join(remote_dir, ".rgpu-remote.json")
    project_id = str(config.get("project_id") or "")

    proc = core.ssh_run(
        config, f"cat {core.quote(marker_path)} 2>/dev/null || true", timeout=30
    )
    marker_text = proc.stdout.strip()
    marker: dict = {}
    if marker_text:
        try:
            marker = json.loads(marker_text)
        except json.JSONDecodeError as exc:
            raise core.RgpuError(
                f"remote marker {marker_path} is not valid JSON: {exc}"
            )
        if not isinstance(marker, dict):
            raise core.RgpuError(f"remote marker {marker_path} is not an object")
        marker_id = str(marker.get("project_id") or "")
        marker_root = str(marker.get("local_root") or "")
        if marker_id:
            if project_id and marker_id != project_id:
                raise core.RgpuError(
                    f"remote folder {remote_dir} belongs to another project "
                    f"(marker project_id={marker_id[:12]}..., local={project_id[:12]}...). "
                    "Use a different remote_root or remove the remote folder "
                    "after confirming it is not needed."
                )
            if not project_id:
                project_id = marker_id
                _save_project_id(project, project_id)
        else:
            if not core.same_local_root(marker_root, str(project)):
                raise core.RgpuError(
                    f"remote folder {remote_dir} belongs to local project "
                    f"{marker_root!r}; refusing to reuse it"
                )
            if not project_id:
                project_id = uuid.uuid4().hex
                _save_project_id(project, project_id)
    else:
        probe = core.ssh_run(
            config,
            f"test -d {core.quote(remote_dir)} && "
            f"find {core.quote(remote_dir)} -mindepth 1 -maxdepth 1 -print -quit "
            "|| true",
            timeout=30,
        )
        if probe.stdout.strip() and not adopt:
            raise core.RgpuError(
                f"remote folder {remote_dir} exists, is not empty, and has no "
                "marker. Pass --adopt only after confirming it is yours."
            )
        if not project_id:
            project_id = uuid.uuid4().hex
            _save_project_id(project, project_id)

    marker_data = {
        "project": config["project_name"],
        "local_root": str(project),
        "project_id": project_id,
        "host": config["host"],
        "created_at": core.iso_now(),
    }
    commands = [
        f"mkdir -p {core.quote(remote_dir)}/source "
        f"{core.quote(remote_dir)}/data {core.quote(remote_dir)}/logs "
        f"{core.quote(remote_dir)}/.rgpu/jobs",
        core.cleanup_source_links_command(config),
        f"printf %s {core.b64_text(json.dumps(marker_data))} | base64 -d "
        f"> {core.quote(marker_path)}",
    ]
    proc = core.ssh_run(config, " && ".join(commands), timeout=60)
    if proc.returncode != 0:
        raise core.RgpuError(
            "cannot prepare remote project: "
            + (proc.stderr or proc.stdout).strip()
        )
    if not quiet:
        print(f"remote project ready: {remote_dir}")
    return marker_data


def local_path_for(project: Path, value: str) -> Path:
    path = Path(value).expanduser()
    return path.resolve() if path.is_absolute() else (project / path).resolve()


# ---------------------------------------------------------------------------
# host management
# ---------------------------------------------------------------------------


def host_add_internal(args) -> dict:
    hostname = (getattr(args, "hostname", "") or "").strip()
    user = (getattr(args, "user", "") or "").strip()
    port = int(getattr(args, "port", None) or 22)
    alias = getattr(args, "alias", None) or (
        core.alias_from_host(hostname, user, port) if hostname else ""
    )
    alias = core.slugify(alias, fallback="gpu-server") if alias else ""
    if not alias:
        raise core.RgpuError("host add needs --alias, or --hostname and --user")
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
                hostname,
                port,
                user,
                password,
                pubkey,
                accept_new=getattr(args, "accept_new_host_key", False),
                expected_fingerprint=getattr(args, "trust_host_key", ""),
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


# ---------------------------------------------------------------------------
# setup / status / ensure
# ---------------------------------------------------------------------------


def cmd_setup(args) -> int:
    project = project_path(args)
    data = global_data()
    hosts = data.get("hosts", {})
    ssh_hosts = core.list_ssh_hosts()
    project_paths = core.state_paths(project)
    project_data = core.read_json(project_paths["config"], {})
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
    if not remote_root.startswith("/"):
        raise core.RgpuError("remote_root must be an absolute POSIX path")
    transport = (
        args.transport
        or project_fallback.get("transport")
        or entry.get("transport")
        or data.get("transport")
        or "auto"
    )
    scheduler = (
        args.scheduler
        or project_fallback.get("scheduler")
        or entry.get("scheduler")
        or data.get("scheduler")
        or "auto"
    )
    env_setup = (
        args.env_setup
        if args.env_setup is not None
        else (
            project_fallback.get("env_setup")
            or entry.get("env_setup")
            or data.get("env_setup")
            or ""
        )
    )
    project_id = str(project_data.get("project_id") or uuid.uuid4().hex)

    if args.global_config:
        entry = {
            **entry,
            "remote_root": remote_root,
            "transport": transport,
            "scheduler": scheduler,
        }
        hosts[host] = entry
        data["hosts"] = hosts
        data["default_host"] = host
        data["remote_root"] = remote_root
        data["transport"] = transport
        data["scheduler"] = scheduler
        core.save_global_config(data)
        path = core.global_config_path()
        kind = "global"
    else:
        project_cfg = {
            "host": host,
            "remote_root": remote_root,
            "transport": transport,
            "scheduler": scheduler,
            "project_id": project_id,
        }
        if str(env_setup or "").strip():
            project_cfg["env_setup"] = str(env_setup).strip()
        path = core.save_project_config(project, project_cfg)
        kind = "project"

    if args.gitignore:
        core.ensure_gitignore(project)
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
    print(f"scheduler: {scheduler}")
    print("remote folder name is always the local project folder name (1:1).")
    print("next: python rgpu.py doctor")
    return 0


def cmd_use(args) -> int:
    project = project_path(args)
    paths = core.ensure_state_dir(project)
    data = core.read_json(paths["config"], {})
    if not isinstance(data, dict):
        data = {}
    old = data.get("host")
    data["host"] = args.alias
    if old and old != args.alias and not args.keep_root:
        data.pop("remote_root", None)
    core.write_json(paths["config"], data)
    known = set(global_data().get("hosts", {})) | set(core.list_ssh_hosts())
    if args.alias not in known:
        print(
            f"warning: {args.alias!r} is not in the host registry or "
            "~/.ssh/config yet",
            file=sys.stderr,
        )
    if old and old != args.alias and not args.keep_root:
        print(
            "remote_root was cleared; run `rgpu setup --host "
            f"{args.alias} --remote-root <path>` if the new host needs one.",
            file=sys.stderr,
        )
    print(f"project host: {args.alias}")
    return 0


def cmd_status(args) -> int:
    project, config, paths = load(args, create=False)
    ok, detail = core.ssh_test(config, "true", timeout=15)
    jobs = core.read_json(paths["jobs"], {})
    try:
        scheduler, reason = sched.detect(config, paths["cache"])
    except core.RgpuError as exc:
        scheduler, reason = "none", str(exc)
    print(f"host: {config['host']}")
    print(f"remote: {config['remote_dir']}")
    print(f"ssh: {'ok' if ok else 'FAIL'}")
    if detail and not ok:
        print(detail, file=sys.stderr)
    print(f"scheduler: {scheduler} ({reason})")
    print(f"jobs: {len(jobs)}")
    return 0 if ok else 1


def cmd_ensure(args) -> int:
    project, config, paths = load(args, create=True)
    ensure_remote(project, config, adopt=args.adopt)
    return 0


# ---------------------------------------------------------------------------
# sync commands
# ---------------------------------------------------------------------------


def cmd_push(args) -> int:
    project, config, paths = load(args, create=not args.dry_run)
    if not args.dry_run:
        ensure_remote(project, config, quiet=True)
    transport, reason = core.choose_transport(
        config, paths["cache"], args.transport
    )
    if args.prune:
        if transport != "rsync":
            raise core.RgpuError("--prune requires --transport rsync")
        confirm(
            f"Delete remote files under {core.source_dir(config)} that are "
            "not in the local project?",
            args.yes,
        )
    print(f"transport: {transport} ({reason})")
    result = sync.push(
        project,
        config,
        transport,
        dry_run=args.dry_run,
        prune=args.prune,
        timeout=args.timeout,
    )
    if result.get("stdout"):
        print(result["stdout"].rstrip())
    if result.get("stderr"):
        print(result["stderr"].rstrip(), file=sys.stderr)
    if result.get("rc", 0) != 0:
        raise core.RgpuError(f"push failed with exit code {result['rc']}")
    return 0


def cmd_pull(args) -> int:
    project, config, paths = load(args, create=False)
    kind = sync.remote_kind(config, args.remote_path)
    if kind == "missing":
        raise core.RgpuError(f"remote path does not exist: {args.remote_path}")
    basename = posixpath.basename(args.remote_path.rstrip("/")) or "artifact"
    if args.into:
        local = local_path_for(project, args.into)
        if kind == "file" and local.exists() and local.is_dir():
            local = local / basename
    elif args.local_path:
        local = local_path_for(project, args.local_path)
        if kind == "file" and local.exists() and local.is_dir():
            local = local / basename
    elif args.remote_path.startswith(("logs/", "source/")):
        local = (project / args.remote_path).resolve()
    else:
        local = (paths["artifacts"] / basename).resolve()

    if local.exists() and not args.force:
        raise core.RgpuError(
            f"local target already exists: {local}\n"
            "Pass --force to replace/merge it, or use --into <path>."
        )

    size = sync.remote_size(config, args.remote_path)
    threshold = int(config.get("pull_confirm_mb") or 2048) * 1024 * 1024
    if size > threshold:
        confirm(
            f"Pull {core.human_size(size)} from the server to {local}?",
            args.yes,
        )

    transport, reason = core.choose_transport(
        config, paths["cache"], args.transport
    )
    print(f"transport: {transport} ({reason})")
    result = sync.pull(
        config,
        args.remote_path,
        local,
        transport,
        force=args.force,
        timeout=args.timeout,
        manifest=args.manifest,
    )
    print(f"pulled: {result['target']}")
    if args.manifest:
        manifest_path = (
            paths["manifests"] / f"{core.slugify(basename)}.json"
        )
        core.write_json(manifest_path, result.get("manifest", {}))
        print(f"manifest: {manifest_path}")
        comparison = result.get("manifest_comparison") or {}
        if comparison:
            print(f"manifest check: {comparison.get('summary')}")
    if args.verify:
        verification = sync.verify(config, args.remote_path, Path(result["target"]))
        if verification.get("kind") == "file":
            ok = verification.get("match")
            print(f"verify: {'ok' if ok else 'MISMATCH'} (sha256/size)")
            return 0 if ok else 1
        if verification.get("kind") == "dir":
            ok = verification.get("match")
            print(f"verify: {'ok' if ok else 'MISMATCH'} (count/bytes)")
            return 0 if ok else 1
    return 0


def cmd_verify(args) -> int:
    project, config, paths = load(args, create=False)
    if args.manifest:
        manifest_path = local_path_for(project, args.manifest)
        expected = core.read_json(manifest_path, {}, strict=True)
        remote = sync.build_manifest(config, args.path)
        comparison = sync.compare_manifests(expected, remote)
        core.print_json(comparison)
        return 0 if comparison["match"] else 1
    local = (
        local_path_for(project, args.local_path) if args.local_path else None
    )
    result = sync.verify(config, args.path, local)
    core.print_json(result)
    if result.get("kind") == "file":
        return 0 if result.get("match") else 1
    if result.get("kind") == "dir":
        if result.get("local_path") is None:
            return 2
        return 0 if result.get("match") else 1
    return 1


def cmd_manifest(args) -> int:
    project, config, paths = load(args, create=False)
    manifest = sync.build_manifest(config, args.path)
    if args.out:
        path = local_path_for(project, args.out)
    else:
        name = core.slugify(posixpath.basename(args.path.rstrip("/")) or "manifest")
        path = paths["manifests"] / f"{name}.json"
    core.write_json(path, manifest)
    print(f"manifest: {path}")
    print(f"files: {len(manifest.get('files', {}))}")
    return 0


# ---------------------------------------------------------------------------
# run
# ---------------------------------------------------------------------------


def cmd_run(args) -> int:
    project, config, paths = load(args, create=False)
    cmd_args = list(args.cmd)
    if cmd_args and cmd_args[0] == "--":
        cmd_args = cmd_args[1:]
    if not cmd_args:
        raise core.RgpuError("nothing to run; pass a command")
    command = (
        cmd_args[0]
        if len(cmd_args) == 1
        else " ".join(shlex.quote(value) for value in cmd_args)
    )
    env_setup = (
        args.env_setup
        if args.env_setup is not None
        else config.get("env_setup", "")
    )
    proc = core.ssh_run(
        config,
        command,
        timeout=args.timeout,
        cwd=core.source_dir(config),
        env_setup=env_setup,
    )
    if args.json:
        core.print_json(
            {
                "rc": proc.returncode,
                "stdout": proc.stdout,
                "stderr": proc.stderr,
            }
        )
    else:
        if proc.stdout:
            print(proc.stdout, end="" if proc.stdout.endswith("\n") else "\n")
        if proc.stderr:
            print(proc.stderr, end="" if proc.stderr.endswith("\n") else "\n",
                  file=sys.stderr)
    return proc.returncode


# ---------------------------------------------------------------------------
# jobs
# ---------------------------------------------------------------------------


def _save_jobs(paths: dict, jobs: dict) -> None:
    with core.file_lock(paths["lock"]):
        core.write_json(paths["jobs"], jobs)


def _job_is_running(config: dict, job: dict) -> bool:
    try:
        return sched.status(config, job).get("state") == "running"
    except Exception:
        return False


def _launch_job(
    project: Path,
    config: dict,
    paths: dict,
    name: str,
    command: str | None,
    script: str | None,
    gpu: str | None,
    scheduler: str,
    max_hours: float,
    options: dict,
    env_setup: str | None = None,
    script_sha: str = "",
) -> dict:
    jobs = core.read_json(paths["jobs"], {})
    if not isinstance(jobs, dict):
        jobs = {}
    existing = jobs.get(name)
    if existing and _job_is_running(config, existing):
        raise core.RgpuError(
            f"job {name!r} is already running; stop it or use another name"
        )
    if scheduler == "auto":
        scheduler, _reason = sched.detect(config, paths["cache"])
    if scheduler not in ("tmux", "sbatch", "k8s"):
        raise core.RgpuError(f"unknown scheduler: {scheduler}")

    if existing and existing.get("log"):
        stamp = time.strftime("%Y%m%d-%H%M%S")
        old_log = existing["log"]
        core.ssh_run(
            config,
            f"mv {core.quote(old_log)} {core.quote(old_log + '.' + stamp)} "
            "2>/dev/null || true",
            timeout=30,
        )

    result = sched.launch(
        config,
        project,
        name,
        command,
        script,
        gpu,
        scheduler,
        max_hours,
        options,
        env_setup=env_setup,
    )
    git = core.git_info(project)
    job = {
        "name": name,
        "scheduler": result.get("scheduler", scheduler),
        "job_id": result.get("job_id", ""),
        "session": result.get("session", ""),
        "host": config["host"],
        "remote_dir": config["remote_dir"],
        "remote_root": config["remote_root"],
        "log": result.get("log", ""),
        "command": command,
        "script": script,
        "gpu": gpu,
        "env_setup": env_setup if env_setup is not None else config.get("env_setup", ""),
        "max_hours": max_hours,
        "namespace": result.get("namespace", ""),
        "k8s_context": result.get("k8s_context", ""),
        "sbatch_script": result.get("sbatch_script", ""),
        "started_at": core.iso_now(),
        "status": result.get("status", "running"),
        "rc": result.get("rc"),
        "tail": result.get("tail", ""),
        "git_commit": git.get("commit", ""),
        "git_dirty": git.get("dirty", False),
        "command_sha256": hashlib.sha256((command or "").encode()).hexdigest(),
        "script_sha256": script_sha,
        "wrapper_sha256": "",
    }
    jobs[name] = job
    with core.file_lock(paths["lock"]):
        latest = core.read_json(paths["jobs"], {})
        if not isinstance(latest, dict):
            latest = {}
        latest[name] = job
        core.write_json(paths["jobs"], latest)
    return job


def cmd_job(args) -> int:
    project, config, paths = load(args, create=True)
    ensure_remote(project, config, quiet=True)
    name = core.slugify(args.name or "")
    if not name or name == "job":
        raise core.RgpuError("--name is required (letters, digits, -, _)")

    gpu = None
    if args.gpu and str(args.gpu).lower() not in ("none", "cpu", "-1", "no"):
        value = str(args.gpu).strip()
        if not re.fullmatch(r"[0-9]+(,[0-9]+)*", value):
            raise core.RgpuError("--gpu expects an index/list like 0 or 0,1, or none")
        gpu = value

    cmd_args = list(args.cmd)
    if cmd_args and cmd_args[0] == "--":
        cmd_args = cmd_args[1:]
    if args.script and cmd_args:
        raise core.RgpuError("use either --script or a command, not both")
    if not args.script and not cmd_args:
        raise core.RgpuError(
            "nothing to run; use --script <path> or: rgpu job --name x -- <command>"
        )
    command = None
    if cmd_args:
        command = (
            cmd_args[0]
            if len(cmd_args) == 1
            else " ".join(shlex.quote(value) for value in cmd_args)
        )
    script = None
    if args.script:
        raw = args.script.replace("\\", "/")
        if re.match(r"^[A-Za-z]:/", raw):
            raise core.RgpuError(
                "Windows drive paths are not valid on the remote host; "
                "use a path relative to source/ or an absolute POSIX path"
            )
        script = (
            posixpath.normpath(raw)
            if raw.startswith("/")
            else posixpath.normpath(posixpath.join(core.source_dir(config), raw))
        )

    options = {
        "partition": args.partition,
        "time": args.time,
        "sbatch_args": args.sbatch_arg,
        "image": args.image,
        "pvc": args.pvc,
        "namespace": args.namespace,
        "mount_path": args.mount_path,
        "service_account": args.service_account,
        "k8s_context": args.k8s_context,
    }
    script_sha = ""
    if args.script:
        local_script = project / args.script
        if local_script.exists():
            script_sha = core.sha256_file(local_script)
    scheduler = args.scheduler or config.get("scheduler") or "auto"
    job = _launch_job(
        project,
        config,
        paths,
        name,
        command,
        script,
        gpu,
        scheduler,
        args.max_hours,
        options,
        env_setup=args.env_setup,
        script_sha=script_sha,
    )
    print(f"job: {job['name']}")
    print(f"scheduler: {job['scheduler']}")
    if job.get("session"):
        print(f"session: {job['session']}")
    if job.get("job_id") and job.get("job_id") != job.get("session"):
        print(f"job id: {job['job_id']}")
    print(f"gpu: {job.get('gpu') or 'none'}")
    print(f"log: {job.get('log')}")
    if job.get("status") == "finished":
        print("job finished before the 3s probe.")
        return 0
    if job.get("status") == "failed":
        tail = job.get("tail") or ""
        print(
            "job failed within the first 3 seconds"
            + (f" with code {job.get('rc')}" if job.get("rc") is not None else "")
            + (":\n" + tail if tail else ""),
            file=sys.stderr,
        )
        return 1
    print("next: python rgpu.py jobs")
    print(f"      python rgpu.py logs {name} --tail 80")
    return 0


def cmd_jobs(args) -> int:
    project, config, paths = load(args, create=False)
    jobs = core.read_json(paths["jobs"], {})
    if not isinstance(jobs, dict):
        jobs = {}
    rows = []
    changed = False
    for name in sorted(jobs):
        job = jobs[name]
        try:
            state = sched.status(config, job)
        except core.RgpuError:
            state = {"state": "unknown", "rc": None}
        if state.get("state") != job.get("status"):
            job["status"] = state.get("state")
            changed = True
        if state.get("rc") is not None and job.get("rc") != state.get("rc"):
            job["rc"] = state.get("rc")
            changed = True
        rows.append(
            [
                name,
                job.get("scheduler", "tmux"),
                job.get("status", ""),
                str(job.get("rc") if job.get("rc") is not None else ""),
                job.get("gpu") or "none",
                job.get("started_at", ""),
                job.get("log", ""),
            ]
        )
    if changed:
        _save_jobs(paths, jobs)
    if args.reconcile:
        proc = core.ssh_run(
            config,
            "tmux ls -F '#{session_name}' 2>/dev/null || true",
            timeout=20,
        )
        prefix = core.slugify(config["project_name"]) + "-"
        known = {
            job.get("session") for job in jobs.values() if job.get("session")
        }
        for session in proc.stdout.splitlines():
            session = session.strip()
            if session.startswith(prefix) and session not in known:
                print(
                    f"unregistered tmux session: {session} "
                    "(no local job record; inspect it manually)",
                    file=sys.stderr,
                )
    if args.json:
        core.print_json(jobs)
    else:
        print(
            core.format_table(
                ["NAME", "SCHED", "STATUS", "RC", "GPU", "STARTED", "LOG"],
                rows,
            )
        )
    return 0


def cmd_logs(args) -> int:
    project, config, paths = load(args, create=False)
    jobs = core.read_json(paths["jobs"], {})
    job = jobs.get(args.name) if isinstance(jobs, dict) else None
    if not job:
        raise core.RgpuError(
            f"unknown job {args.name!r}; run `rgpu jobs` or `rgpu jobs --reconcile`"
        )
    text = sched.logs(
        config, job, args.tail, args.follow, args.timeout
    )
    if text:
        print(text, end="" if text.endswith("\n") else "\n")
    return 0


def cmd_stop(args) -> int:
    project, config, paths = load(args, create=False)
    jobs = core.read_json(paths["jobs"], {})
    job = jobs.get(args.name) if isinstance(jobs, dict) else None
    if not job:
        raise core.RgpuError(f"unknown job {args.name!r}")
    state = sched.status(config, job)
    if state.get("state") in ("finished", "failed") and not job.get("stopped_at"):
        print(
            f"job already {state['state']}"
            + (f" (rc={state.get('rc')})" if state.get("rc") is not None else "")
        )
        return 0
    if state.get("state") == "stopped":
        print("job already stopped")
        return 0
    confirm(f"Stop job {args.name!r}?", args.yes)
    result = sched.stop(config, job, grace=args.grace)
    job["status"] = result.get("state", "stopped")
    if result.get("rc") is not None:
        job["rc"] = result["rc"]
    job["stopped_at"] = core.iso_now()
    _save_jobs(paths, jobs)
    print(f"stopped: {args.name}")
    return 0


def cmd_attach(args) -> int:
    project, config, paths = load(args, create=False)
    jobs = core.read_json(paths["jobs"], {})
    job = jobs.get(args.name) if isinstance(jobs, dict) else None
    if not job:
        raise core.RgpuError(f"unknown job {args.name!r}")
    command = sched.attach_command(config, job)
    if not command:
        raise core.RgpuError("this job has no attach command")
    print(command)
    return 0


# ---------------------------------------------------------------------------
# doctor / preflight
# ---------------------------------------------------------------------------


def _remote_probe(config: dict) -> dict:
    command = (
        "printf 'OS=%s\\n' \"$(uname -sr 2>/dev/null)\"; "
        "printf 'BASH=%s\\n' \"$(command -v bash || true)\"; "
        "printf 'TMUX=%s\\n' \"$(command -v tmux || true)\"; "
        "printf 'SBATCH=%s\\n' \"$(command -v sbatch || true)\"; "
        "printf 'KUBECTL=%s\\n' \"$(command -v kubectl || true)\"; "
        "printf 'RSYNC=%s\\n' \"$(command -v rsync || true)\"; "
        "printf 'CONDA=%s\\n' \"$(command -v conda || true)\"; "
        "printf 'PYTHON=%s\\n' \"$(command -v python3 || command -v python || true)\"; "
        "printf 'NVIDIA=%s\\n' \"$(command -v nvidia-smi || true)\"; "
        "printf 'TIMEOUT=%s\\n' \"$(command -v timeout || true)\"; "
        "printf 'SHA256=%s\\n' \"$(command -v sha256sum || true)\"; "
        "printf 'DFH\\n'; df -h "
        f"{core.quote(config['remote_dir'])} 2>/dev/null | tail -n +2; "
        "printf 'DFI\\n'; df -i "
        f"{core.quote(config['remote_dir'])} 2>/dev/null | tail -n +2; "
        "printf 'GPU\\n'; nvidia-smi --query-gpu=index,name,memory.total,memory.free "
        "--format=csv,noheader,nounits 2>/dev/null || true; "
        "printf 'DIRS\\n'; ls -ld "
        f"{core.quote(config['remote_dir'])} "
        f"{core.quote(core.source_dir(config))} "
        f"{core.quote(posixpath.join(config['remote_dir'], 'data'))} "
        f"{core.quote(posixpath.join(config['remote_dir'], 'logs'))} "
        "2>/dev/null || true; "
        "printf 'MARKER\\n'; cat "
        f"{core.quote(posixpath.join(config['remote_dir'], '.rgpu-remote.json'))} "
        "2>/dev/null || true"
    )
    proc = core.ssh_run(config, command, timeout=60)
    if proc.returncode != 0:
        raise core.RgpuError(
            "SSH probe failed: " + (proc.stderr or proc.stdout).strip()
        )
    values: dict[str, str] = {}
    sections: dict[str, list[str]] = {
        "DFH": [],
        "DFI": [],
        "GPU": [],
        "DIRS": [],
        "MARKER": [],
    }
    current = ""
    for line in proc.stdout.splitlines():
        if line in sections:
            current = line
            continue
        if current:
            sections[current].append(line)
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip()
    return {"values": values, "sections": sections}


def _doctor_rows(config: dict) -> list[list[str]]:
    rows = [
        ["local ssh", core.which("ssh") or "MISSING", "ok" if core.which("ssh") else "FAIL"],
        ["local tar", core.which("tar") or "MISSING", "ok" if core.which("tar") else "warn"],
        ["local rsync", core.which("rsync") or "MISSING", "ok" if core.which("rsync") else "warn"],
        ["local ssh-keygen", core.which("ssh-keygen") or "MISSING", "ok" if core.which("ssh-keygen") else "warn"],
        ["local kubectl", core.which("kubectl") or "MISSING", "ok" if core.which("kubectl") else "warn"],
        ["local paramiko", "installed" if importlib.util.find_spec("paramiko") else "missing", "ok" if importlib.util.find_spec("paramiko") else "warn"],
    ]
    probe = _remote_probe(config)
    values = probe["values"]
    for key, label in (
        ("OS", "remote OS"),
        ("BASH", "remote bash"),
        ("TMUX", "remote tmux"),
        ("SBATCH", "remote sbatch"),
        ("KUBECTL", "remote kubectl"),
        ("RSYNC", "remote rsync"),
        ("CONDA", "remote conda"),
        ("PYTHON", "remote python"),
        ("NVIDIA", "remote nvidia-smi"),
        ("TIMEOUT", "remote timeout"),
        ("SHA256", "remote sha256sum"),
    ):
        value = values.get(key, "")
        rows.append([label, value or "MISSING", "ok" if value else "warn"])
    for line in probe["sections"]["GPU"]:
        if line.strip():
            rows.append(["GPU", line.strip(), "ok"])
    for line in probe["sections"]["DIRS"]:
        if line.strip():
            parts = line.split()
            value = f"{parts[0]} {parts[-1]}" if len(parts) >= 2 else line.strip()
            rows.append(["remote dir", value, "ok"])
    for line in probe["sections"]["DFH"]:
        if line.strip():
            rows.append(["disk", line.strip(), "info"])
    for line in probe["sections"]["DFI"]:
        if line.strip():
            rows.append(["inodes", line.strip(), "info"])
    if probe["sections"].get("MARKER"):
        rows.append(["marker", "present", "ok"])
    else:
        rows.append(["marker", "missing", "warn"])
    return rows


def cmd_doctor(args) -> int:
    project, config, paths = load(args, create=False)
    try:
        rows = _doctor_rows(config)
    except core.RgpuError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print(core.format_table(["ITEM", "VALUE", "STATUS"], rows))
    return 0


def cmd_preflight(args) -> int:
    project, config, paths = load(args, create=True)
    ensure_remote(project, config, quiet=True)
    try:
        rows = _doctor_rows(config)
    except core.RgpuError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print(core.format_table(["ITEM", "VALUE", "STATUS"], rows))
    if args.smoke:
        name = f"preflight-{int(time.time())}"
        scheduler = args.scheduler or config.get("scheduler") or "auto"
        job = _launch_job(
            project,
            config,
            paths,
            name,
            args.smoke,
            None,
            None,
            scheduler,
            0,
            {},
        )
        deadline = time.time() + args.timeout
        while time.time() < deadline:
            state = sched.status(config, job)
            if state.get("state") != "running":
                break
            time.sleep(2)
        state = sched.status(config, job)
        if state.get("state") == "finished" and state.get("rc") == 0:
            print("preflight: ok")
            return 0
        text = sched.logs(config, job, 80, False, 30)
        print(text, file=sys.stderr)
        print(
            f"preflight: FAILED ({state.get('state')}, rc={state.get('rc')})",
            file=sys.stderr,
        )
        return 1
    print("preflight: checks passed (no smoke command; pass --smoke \"...\")")
    return 0


# ---------------------------------------------------------------------------
# argparse
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rgpu",
        description="Keep code local, run GPU jobs on a remote Linux server.",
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
    p.add_argument("--accept-new-host-key", action="store_true")
    p.add_argument("--trust-host-key", default="")
    p.add_argument("--ssh-mode", choices=["alias", "direct"])
    p.add_argument("--no-ssh-config", action="store_true")
    p.add_argument("--force", action="store_true")
    p.add_argument("--remote-root")
    p.add_argument("--transport", choices=["auto", "rsync", "tar"], default=None)
    p.add_argument("--scheduler", choices=["auto", "tmux", "sbatch", "k8s"], default=None)
    p.add_argument("--env-setup", default=None, help="shell snippet run before commands")
    p.add_argument("--gitignore", action="store_true", help="append .rgpu/ to .gitignore")
    p.add_argument(
        "--global",
        action="store_true",
        dest="global_config",
        help="write the global host registry for all projects",
    )
    p.add_argument("--yes", action="store_true")

    add("status", cmd_status, "show host, SSH and scheduler status")
    add("ensure", cmd_ensure, "create the same-named remote workdir").add_argument(
        "--adopt", action="store_true", help="adopt an existing non-empty dir"
    )
    add("doctor", cmd_doctor, "check local + remote prerequisites")

    p = add("push", cmd_push, "sync local code to the remote workdir")
    p.add_argument("--transport", choices=["auto", "rsync", "tar"])
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--prune", action="store_true", help="rsync --delete (requires --yes)")
    p.add_argument("--timeout", type=int, default=3600)
    p.add_argument("--yes", action="store_true")

    p = add("pull", cmd_pull, "pull a remote artifact or result directory")
    p.add_argument("remote_path")
    p.add_argument("local_path", nargs="?")
    p.add_argument("--into", help="local destination (overrides local_path)")
    p.add_argument("--transport", choices=["auto", "rsync", "tar"])
    p.add_argument("--force", action="store_true", help="replace/merge an existing target")
    p.add_argument("--manifest", action="store_true", help="verify a remote manifest")
    p.add_argument("--verify", action="store_true", default=True)
    p.add_argument("--timeout", type=int, default=3600)
    p.add_argument("--yes", action="store_true")

    p = add("verify", cmd_verify, "verify a remote artifact (size/sha256/count)")
    p.add_argument("path")
    p.add_argument("--local-path")
    p.add_argument("--manifest", help="compare against a manifest JSON")

    p = add("manifest", cmd_manifest, "build a remote path/size/sha256 manifest")
    p.add_argument("path")
    p.add_argument("--out")

    p = add("run", cmd_run, "run one self-contained command over a short SSH call")
    p.add_argument("--timeout", type=float, default=120)
    p.add_argument("--env-setup", default=None)
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.add_argument("cmd", nargs=argparse.REMAINDER)

    p = add("job", cmd_job, "launch a long job on tmux, sbatch or k8s")
    p.add_argument("--name", required=True)
    p.add_argument(
        "--scheduler",
        choices=["auto", "tmux", "sbatch", "k8s"],
        default=None,
    )
    p.add_argument(
        "--gpu",
        default=None,
        help="CUDA_VISIBLE_DEVICES value like 0 or 0,1; omit or use none for no pin",
    )
    p.add_argument("--script", help="script path relative to source/ or absolute")
    p.add_argument("--max-hours", type=float, default=0)
    p.add_argument("--env-setup", default=None)
    p.add_argument("--partition", help="Slurm partition")
    p.add_argument("--time", help="Slurm time limit (e.g. 4:00:00)")
    p.add_argument("--sbatch-arg", action="append", default=[], help="raw sbatch directive")
    p.add_argument("--image", help="Kubernetes container image")
    p.add_argument("--pvc", help="Kubernetes PVC name")
    p.add_argument("--namespace", default="default")
    p.add_argument("--mount-path", help="container path for the project directory")
    p.add_argument("--service-account")
    p.add_argument("--k8s-context")
    p.add_argument("cmd", nargs=argparse.REMAINDER)

    p = add("jobs", cmd_jobs, "list jobs and status")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.add_argument("--reconcile", action="store_true", help="report unregistered tmux sessions")

    p = add("logs", cmd_logs, "show a job log")
    p.add_argument("name")
    p.add_argument("--tail", type=int, default=80)
    p.add_argument("--follow", action="store_true")
    p.add_argument("--timeout", type=float, default=120)

    p = add("stop", cmd_stop, "stop a job")
    p.add_argument("name")
    p.add_argument("--grace", type=int, default=10)
    p.add_argument("--yes", action="store_true")

    p = add("attach", cmd_attach, "print the command to attach to a job")
    p.add_argument("name")

    p = add("preflight", cmd_preflight, "check host, tools, disks and optionally smoke-test")
    p.add_argument("--smoke", help="command to run as a smoke job")
    p.add_argument("--timeout", type=float, default=300)
    p.add_argument("--scheduler", choices=["auto", "tmux", "sbatch", "k8s"], default=None)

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
    p.add_argument("--accept-new-host-key", action="store_true")
    p.add_argument("--trust-host-key", default="")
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
    p.add_argument("--keep-root", action="store_true")

    add("version", lambda args: (print(core.VERSION), 0)[1], "print version")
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
    except OSError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
