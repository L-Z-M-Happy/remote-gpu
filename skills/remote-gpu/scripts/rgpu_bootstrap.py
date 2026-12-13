#!/usr/bin/env python3
"""Configure passwordless SSH for a new server.

The password is read from an environment variable (never a command line or a
log). The script generates/uses a key, appends the public key to the remote
authorized_keys, optionally writes a ~/.ssh/config block, and prints a JSON
summary for `rgpu host add`.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import rgpu_core as core


class BootstrapError(core.RgpuError):
    pass


def ensure_key(alias: str, identity_file: str | None) -> tuple[Path, str, bool]:
    if identity_file:
        key = Path(identity_file).expanduser()
    else:
        key = Path.home() / ".ssh" / f"id_ed25519_rgpu_{core.slugify(alias)}"
    key.parent.mkdir(parents=True, exist_ok=True)
    created = False
    if not key.exists():
        proc = subprocess.run(
            [
                "ssh-keygen",
                "-t",
                "ed25519",
                "-f",
                str(key),
                "-N",
                "",
                "-C",
                f"rgpu:{alias}",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if proc.returncode != 0:
            raise BootstrapError(
                "ssh-keygen failed: " + (proc.stderr or proc.stdout).strip()
            )
        created = True
    pub = Path(str(key) + ".pub")
    if not pub.exists():
        proc = subprocess.run(
            ["ssh-keygen", "-y", "-f", str(key)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if proc.returncode != 0:
            raise BootstrapError(
                "cannot derive public key: " + (proc.stderr or proc.stdout).strip()
            )
        pub.write_text(proc.stdout.strip() + "\n", encoding="utf-8")
    if os.name != "nt":
        try:
            os.chmod(key, 0o600)
            os.chmod(pub, 0o644)
        except Exception:
            pass
    return key, pub.read_text(encoding="utf-8").strip(), created


def scan_host_key(hostname: str, port: int) -> tuple[str, str]:
    """Return (known_hosts line, SHA256 fingerprint) without authenticating."""
    proc = subprocess.run(
        ["ssh-keyscan", "-T", "10", "-p", str(port), hostname],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
    )
    lines = [
        line.strip()
        for line in proc.stdout.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    if not lines:
        raise BootstrapError(
            "could not read the server host key with ssh-keyscan; "
            "check the hostname/port, or add the host to ~/.ssh/known_hosts "
            "manually and retry"
        )
    line = lines[0]
    fp_proc = subprocess.run(
        ["ssh-keygen", "-lf", "-"],
        input=line + "\n",
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    parts = fp_proc.stdout.strip().split()
    fingerprint = parts[1] if len(parts) >= 2 else ""
    if not fingerprint:
        raise BootstrapError(
            "could not compute the server host-key fingerprint: "
            + (fp_proc.stderr or fp_proc.stdout).strip()
        )
    return line, fingerprint


def trust_host_key(
    hostname: str,
    port: int,
    accept_new: bool = False,
    expected_fingerprint: str = "",
) -> str:
    """Verify/accept a host key before a password is sent."""
    line, fingerprint = scan_host_key(hostname, port)
    if expected_fingerprint:
        expected = expected_fingerprint.strip()
        if fingerprint != expected:
            raise BootstrapError(
                "host key fingerprint mismatch:\n"
                f"  expected: {expected}\n"
                f"  received: {fingerprint}\n"
                "Refusing to send a password."
            )
    elif accept_new:
        pass
    elif sys.stdin.isatty():
        answer = input(
            f"Trust this host key?\n  {hostname}:{port}\n  {fingerprint}\n"
            "Continue? [y/N] "
        ).strip().lower()
        if answer not in ("y", "yes"):
            raise BootstrapError("host key was not accepted")
    else:
        raise BootstrapError(
            "the server host key is not trusted yet. Verify this fingerprint "
            f"out-of-band, then pass --trust-host-key {fingerprint} "
            "(or --accept-new-host-key for TOFU):\n"
            f"  {fingerprint}"
        )

    known = Path.home() / ".ssh" / "known_hosts"
    known.parent.mkdir(parents=True, exist_ok=True)
    existing = (
        known.read_text(encoding="utf-8", errors="replace")
        if known.exists()
        else ""
    )
    if line not in existing.splitlines():
        with open(known, "a", encoding="utf-8") as handle:
            if existing and not existing.endswith("\n"):
                handle.write("\n")
            handle.write(line + "\n")
    return fingerprint


def install_key(
    hostname: str,
    port: int,
    user: str,
    password: str,
    pubkey: str,
    accept_new: bool = False,
    expected_fingerprint: str = "",
) -> str:
    try:
        import paramiko
    except ImportError as exc:
        raise BootstrapError(
            "paramiko is required for password bootstrap. Install it with: "
            "python -m pip install paramiko"
        ) from exc

    fingerprint = trust_host_key(
        hostname, port, accept_new=accept_new, expected_fingerprint=expected_fingerprint
    )
    client = paramiko.SSHClient()
    client.load_system_host_keys()
    client.set_missing_host_key_policy(paramiko.RejectPolicy())
    try:
        client.connect(
            hostname=hostname,
            port=port,
            username=user,
            password=password,
            timeout=15,
            banner_timeout=15,
            auth_timeout=15,
            allow_agent=False,
            look_for_keys=False,
        )
    except paramiko.AuthenticationException as exc:
        raise BootstrapError(
            "password authentication failed; check the username/password "
            "and whether password login is enabled on the server"
        ) from exc
    except (paramiko.SSHException, socket.error, OSError) as exc:
        raise BootstrapError(f"SSH connection failed: {exc}") from exc

    transport = client.get_transport()
    fingerprint = ""
    if transport:
        server_key = transport.get_remote_server_key()
        digest = hashlib.sha256(server_key.asbytes()).digest()
        fingerprint = (
            f"{server_key.get_name()} SHA256:"
            + base64.b64encode(digest).decode("ascii").rstrip("=")
        )

    quoted = core.quote(pubkey)
    command = (
        "umask 077; "
        "mkdir -p ~/.ssh; chmod 700 ~/.ssh; "
        "touch ~/.ssh/authorized_keys; chmod 600 ~/.ssh/authorized_keys; "
        f"grep -qxF {quoted} ~/.ssh/authorized_keys 2>/dev/null || "
        f"printf '%s\\n' {quoted} >> ~/.ssh/authorized_keys"
    )
    try:
        _stdin, stdout, stderr = client.exec_command(command, timeout=30)
        rc = stdout.channel.recv_exit_status()
        out = stdout.read().decode("utf-8", "replace").strip()
        err = stderr.read().decode("utf-8", "replace").strip()
    except Exception as exc:
        raise BootstrapError(
            f"failed to update authorized_keys: {exc}"
        ) from exc
    finally:
        client.close()
    if rc != 0:
        raise BootstrapError(
            "failed to update authorized_keys: " + (err or out or f"exit {rc}")
        )
    return fingerprint


def write_ssh_config(
    alias: str,
    hostname: str,
    port: int,
    user: str,
    key: Path,
) -> Path:
    path = Path.home() / ".ssh" / "config"
    path.parent.mkdir(parents=True, exist_ok=True)
    text = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
    pattern = re.compile(rf"(?im)^\s*Host\s+{re.escape(alias)}\s*$")
    if pattern.search(text):
        raise BootstrapError(
            f"~/.ssh/config already has a Host {alias!r} block. "
            "Choose another --alias or fix that block manually."
        )
    if text:
        backup = path.with_name(
            f"config.rgpu-backup-{core.iso_now().replace(':', '').replace('-', '')}"
        )
        backup.write_text(text, encoding="utf-8")
        if not text.endswith("\n"):
            text += "\n"
    block = (
        f"\n# rgpu:{alias} begin\n"
        f"Host {alias}\n"
        f"    HostName {hostname}\n"
        f"    User {user}\n"
        f"    Port {port}\n"
        f'    IdentityFile "{key.as_posix()}"\n'
        "    IdentitiesOnly yes\n"
        "    ServerAliveInterval 20\n"
        "    ServerAliveCountMax 6\n"
        f"# rgpu:{alias} end\n"
    )
    path.write_text(text + block, encoding="utf-8")
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except Exception:
            pass
    return path


def test_alias(alias: str) -> tuple[bool, str]:
    proc = subprocess.run(
        [
            "ssh",
            "-T",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=10",
            "-o",
            "StrictHostKeyChecking=yes",
            alias,
            "true",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return proc.returncode == 0, (proc.stderr or proc.stdout).strip()


def test_direct(
    hostname: str, port: int, user: str, key: Path
) -> tuple[bool, str]:
    proc = subprocess.run(
        [
            "ssh",
            "-T",
            "-i",
            str(key),
            "-p",
            str(port),
            "-o",
            "BatchMode=yes",
            "-o",
            "IdentitiesOnly=yes",
            "-o",
            "ConnectTimeout=10",
            "-o",
            "StrictHostKeyChecking=yes",
            f"{user}@{hostname}",
            "true",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return proc.returncode == 0, (proc.stderr or proc.stdout).strip()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rgpu-bootstrap")
    parser.add_argument("--alias", required=True)
    parser.add_argument("--hostname", required=True)
    parser.add_argument("--port", type=int, default=22)
    parser.add_argument("--user", required=True)
    parser.add_argument("--identity-file")
    parser.add_argument("--password-env", default="RGPU_PASSWORD")
    parser.add_argument("--accept-new-host-key", action="store_true")
    parser.add_argument("--trust-host-key", default="")
    parser.add_argument("--ssh-mode", choices=["alias", "direct"], default="alias")
    parser.add_argument("--no-ssh-config", action="store_true")
    args = parser.parse_args(argv)

    try:
        key, pubkey, key_created = ensure_key(args.alias, args.identity_file)
        password = ""
        fingerprint = ""
        mode = args.ssh_mode
        if args.no_ssh_config:
            mode = "direct"

        if mode == "alias":
            # A pre-existing working alias needs no password.
            ok, _detail = test_alias(args.alias)
            if ok:
                result = {
                    "ok": True,
                    "alias": args.alias,
                    "hostname": args.hostname,
                    "port": args.port,
                    "user": args.user,
                    "identity_file": str(key),
                    "ssh_mode": "alias",
                    "key_created": key_created,
                    "fingerprint": "",
                    "ssh_config": "",
                }
                print(json.dumps(result, ensure_ascii=False))
                return 0

        # If the key already works, no password is needed.
        key_ok, key_detail = test_direct(
            args.hostname, args.port, args.user, key
        )
        if not key_ok:
            password = core.read_password(
                args.password_env, f"Password for {args.user}@{args.hostname}: "
            )
            if not password:
                raise BootstrapError(
                    "passwordless SSH is not configured and no password was "
                    f"provided. Set {args.password_env}, run interactively so "
                    "rgpu can prompt, or pass --identity-file with a working "
                    "key. Detail: " + key_detail
                )
            fingerprint = install_key(
                args.hostname,
                args.port,
                args.user,
                password,
                pubkey,
                accept_new=args.accept_new_host_key,
                expected_fingerprint=args.trust_host_key,
            )
            key_ok, key_detail = test_direct(
                args.hostname, args.port, args.user, key
            )
            if not key_ok:
                raise BootstrapError(
                    "key was installed but the SSH test still failed: " + key_detail
                )

        ssh_config = ""
        if mode == "alias":
            ssh_config = str(
                write_ssh_config(
                    args.alias, args.hostname, args.port, args.user, key
                )
            )
            ok, detail = test_alias(args.alias)
            if not ok:
                raise BootstrapError(
                    "SSH config was written but the alias test failed: " + detail
                )

        result = {
            "ok": True,
            "alias": args.alias,
            "hostname": args.hostname,
            "port": args.port,
            "user": args.user,
            "identity_file": str(key),
            "ssh_mode": mode,
            "key_created": key_created,
            "fingerprint": fingerprint,
            "ssh_config": ssh_config,
        }
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(
            json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)
        )
        print(f"rgpu bootstrap failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
