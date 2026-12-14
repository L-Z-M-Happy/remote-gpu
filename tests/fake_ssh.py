#!/usr/bin/env python3
"""Tiny fake ssh used by the test suite. It is not part of the skill.

The fake keeps process/group state in a JSON file and applies file operations
to a local directory. Remote paths under /rgpu-test map to RGPU_FAKE_ROOT.
"""

from __future__ import annotations

import io
import json
import os
import re
import shlex
import shutil
import sys
import tarfile
from pathlib import Path

STATE = Path(os.environ["RGPU_FAKE_STATE"])
FAKE_ROOT = os.environ.get("RGPU_FAKE_ROOT", "")
REMOTE_PREFIX = "/rgpu-test"


def local_path(remote: str) -> Path:
    if FAKE_ROOT and remote == REMOTE_PREFIX:
        return Path(FAKE_ROOT)
    if FAKE_ROOT and remote.startswith(REMOTE_PREFIX + "/"):
        return Path(FAKE_ROOT) / remote[len(REMOTE_PREFIX) + 1:]
    return Path(remote)


def load_state() -> dict:
    if STATE.exists():
        return json.loads(STATE.read_text(encoding="utf-8"))
    return {"procs": {}, "groups": {}, "calls": [], "next_pid": 40001}


def save_state(state: dict) -> None:
    STATE.write_text(json.dumps(state), encoding="utf-8")


def split_ssh_args(argv: list[str]) -> tuple[str, str]:
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg in ("-o", "-p", "-i", "-l", "-F", "-J"):
            index += 2
        elif arg.startswith("-"):
            index += 1
        else:
            break
    host = argv[index] if index < len(argv) else ""
    command = " ".join(argv[index + 1:])
    return host, command


def first_path(command: str, keyword: str) -> str:
    match = re.search(keyword + r"\s+(\S+)", command)
    return match.group(1) if match else ""


def proc(state: dict, pid: str) -> dict | None:
    return state["procs"].get(str(pid))


def alive(state: dict, pid: str) -> bool:
    entry = proc(state, pid)
    return bool(entry and entry.get("alive"))


def group_alive(state: dict, pgid: str) -> bool:
    return bool(state["groups"].get(str(pgid)))


def kill_group(state: dict, pgid: str) -> None:
    state["groups"][str(pgid)] = False
    for entry in state["procs"].values():
        if str(entry.get("pgid")) == str(pgid):
            entry["alive"] = False


def kill_proc(state: dict, pid: str) -> None:
    entry = proc(state, pid)
    if entry:
        entry["alive"] = False


def handle_ps(state: dict, command: str) -> tuple[bytes, int]:
    match = re.search(r"ps -p (\d+) -o ([^ ]+)", command)
    if match:
        pid, fields = match.group(1), match.group(2)
        if not alive(state, pid):
            return b"", 1
        entry = proc(state, pid)
        assert entry is not None
        if fields.startswith("args"):
            return (entry["args"] + "\n").encode(), 0
        if fields.startswith("pid,etime,cmd"):
            return f"{pid} 00:00 {entry['args']}\n".encode(), 0
        return f"{pid}\n".encode(), 0

    match = re.search(r"ps -o (\S+) -p (\d+)", command)
    if match:
        fields, pid = match.group(1), match.group(2)
        if not alive(state, pid):
            return b"", 1
        entry = proc(state, pid)
        assert entry is not None
        if fields.startswith("pgid"):
            return f"{entry['pgid']}\n".encode(), 0
        return f"{pid}\n".encode(), 0

    return b"", 0


def handle_kill(state: dict, command: str) -> tuple[bytes, int]:
    if "pkill " in command:
        match = re.search(r"pkill -TERM -P (\d+)", command)
        if match:
            kill_proc(state, match.group(1))
        return b"", 0

    match = re.search(r"kill -(0|TERM|KILL) (?:-(\d+)|(\d+))", command)
    if not match:
        return b"", 1
    signal, group, pid = match.group(1), match.group(2), match.group(3)

    if group:
        if signal == "0":
            return b"", 0 if group_alive(state, group) else 1
        if group_alive(state, group):
            kill_group(state, group)
            return b"", 0
        return b"", 1

    if signal == "0":
        return b"", 0 if alive(state, pid) else 1
    if alive(state, pid):
        kill_proc(state, pid)
        return b"", 0
    return b"", 1


def handle_tail(command: str) -> tuple[bytes, int]:
    match = re.search(r"tail -n (\d+) (\S+)", command)
    if not match:
        return b"", 1
    count, remote = int(match.group(1)), match.group(2)
    path = local_path(remote)
    if not path.is_file():
        return b"", 1
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    return ("\n".join(lines[-count:]) + "\n").encode(), 0


def handle_launch(state: dict, stdin: bytes) -> tuple[bytes, int]:
    script = stdin.decode("utf-8", "replace")
    check = re.search(r"\[ ! -f (\S+) \]", script)
    if check and not local_path(check.group(1)).is_file():
        return f"script not found: {check.group(1)}\n".encode(), 1

    match = re.search(r"rgpu-job (\S+) (\S+) > (\S+)", script)
    if not match:
        return b"fake ssh: cannot parse launch script\n", 1

    script_path, exit_path, log_path = match.group(1), match.group(2), match.group(3)
    log = local_path(log_path)
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("START\n", encoding="utf-8")

    pid = int(state.get("next_pid", 40001))
    state["next_pid"] = pid + 1
    alive_after_launch = os.environ.get("RGPU_FAKE_EXIT_ON_LAUNCH") != "1"
    state["procs"][str(pid)] = {
        "args": f"bash {script_path}",
        "pgid": pid,
        "alive": alive_after_launch,
    }
    state["groups"][str(pid)] = alive_after_launch
    if not alive_after_launch:
        exit_file = local_path(exit_path)
        exit_file.parent.mkdir(parents=True, exist_ok=True)
        exit_file.write_text(os.environ.get("RGPU_FAKE_EXIT_CODE", "0") + "\n", encoding="utf-8")
    return f"PID={pid}\nPGID={pid}\nSETSID=1\n".encode(), 0


def handle_status(state: dict, command: str) -> tuple[bytes, int]:
    try:
        parts = shlex.split(command)
        if len(parts) != 8 or parts[:3] != ["bash", "-s", "--"]:
            return b"fake ssh: bad status query\n", 1
        exit_file, log_file, tail_count, pid, logs_only = parts[3:]
        output = bytearray()

        if exit_file:
            path = local_path(exit_file)
            if path.is_file():
                code = path.read_text(encoding="utf-8").strip()
                if code.isdecimal():
                    output.extend(f"__RGPU_EXIT__={code}\n".encode())

        if logs_only != "1":
            output.extend(b"--- process ---\n")
            if alive(state, pid):
                entry = proc(state, pid)
                assert entry is not None
                output.extend(f"{pid} 00:00 {entry['args']}\n".encode())
            else:
                output.extend(b"not-running\n")
            output.extend(b"--- GPU ---\n0, 10000, 0\n1, 20000, 0\n")

        output.extend(b"--- log tail ---\n")
        log_path = local_path(log_file)
        if log_path.is_file():
            lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            count = int(tail_count)
            selected = lines[-count:] if count else []
            if selected:
                output.extend(("\n".join(selected) + "\n").encode())
        else:
            output.extend(b"log missing\n")
        return bytes(output), 0
    except (OSError, ValueError, IndexError):
        return b"fake ssh: bad status query\n", 1


def handle_profile(command: str) -> tuple[bytes, int]:
    path = first_path(command, r"cd")
    if not path:
        return b"", 1
    root = local_path(path)
    if not root.is_dir():
        return b"fake ssh: cd failed\n", 1
    depth_match = re.search(r"-maxdepth (\d+)", command)
    limit_match = re.search(r"head -z -n (\d+)", command)
    depth = int(depth_match.group(1)) if depth_match else 4
    limit = int(limit_match.group(1)) if limit_match else 301
    records: list[bytes] = []
    if root.is_dir():
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames.sort()
            rel_dir = Path(dirpath).relative_to(root)
            current_depth = 0 if rel_dir == Path(".") else len(rel_dir.parts)
            for name in sorted([*dirnames, *filenames]):
                entry = Path(dirpath) / name
                rel = "./" + entry.relative_to(root).as_posix()
                kind = "d" if entry.is_dir() and not entry.is_symlink() else "f"
                records.append(kind.encode() + b"\t" + rel.encode("utf-8") + b"\0")
            if current_depth + 1 >= depth:
                dirnames[:] = []
    body = (
        b"__RGPU_PROFILE_BEGIN__\x00"
        + b"".join(records[:limit])
        + b"__RGPU_PROFILE_END__\x00"
    )
    return body, 0


def handle(state: dict, command: str, stdin: bytes) -> tuple[bytes, int]:
    command = command.strip()

    if "__RGPU_PROFILE_BEGIN__" in command:
        return handle_profile(command)

    if "__RGP_MARKER__" in command:
        path = first_path(command, r"cat")
        if path and local_path(path).is_file():
            return b"\n__RGP_MARKER__\n" + local_path(path).read_bytes(), 0
        return b"\n__RGP_MARKER__\n", 0

    if "__RGP_PROBE__" in command:
        path = first_path(command, r"test -d")
        entries = []
        if path and local_path(path).is_dir():
            entries = sorted(local_path(path).iterdir())
        body = str(entries[0]).encode() if entries else b""
        return b"\n__RGP_PROBE__\n" + body, 0

    if "__RGP_FILES__" in command:
        path = first_path(command, r"cd")
        files: list[bytes] = []
        if path and local_path(path).is_dir():
            root = local_path(path)
            for item in sorted(root.rglob("*")):
                if item.is_file() and not item.is_symlink():
                    files.append(b"./" + item.relative_to(root).as_posix().encode())
        body = b"\0".join(files)
        if files:
            body += b"\0"
        return b"\n__RGP_FILES__\n" + body, 0

    if "cat > " in command:
        match = re.search(r"cat > (\S+)", command)
        if not match:
            return b"fake ssh: bad cat\n", 1
        target = local_path(match.group(1))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(stdin)
        move = re.search(r"mv (\S+) (\S+)", command)
        if move:
            source, final = local_path(move.group(1)), local_path(move.group(2))
            final.parent.mkdir(parents=True, exist_ok=True)
            os.replace(source, final)
        return b"", 0

    if "xargs -0 rm" in command:
        base = first_path(command, r"cd")
        root = local_path(base) if base else Path(".")
        recursive = "rm -rf" in command
        for raw in stdin.split(b"\0"):
            if not raw:
                continue
            target = root / raw.decode("utf-8")
            if recursive:
                if target.is_dir():
                    shutil.rmtree(target, ignore_errors=True)
                else:
                    target.unlink(missing_ok=True)
            else:
                target.unlink(missing_ok=True)
        return b"", 0

    if "tar -xzf -" in command:
        match = re.search(r"-C (\S+)", command)
        if not match:
            return b"fake ssh: tar without -C\n", 1
        destination = local_path(match.group(1))
        destination.mkdir(parents=True, exist_ok=True)
        with tarfile.open(fileobj=io.BytesIO(stdin), mode="r:gz") as archive:
            try:
                archive.extractall(destination, filter="data")
            except TypeError:
                archive.extractall(destination)
        return b"", 0

    if command.startswith("mkdir -p "):
        for part in shlex.split(command[len("mkdir -p "):]):
            if part.startswith("-"):
                continue
            local_path(part).mkdir(parents=True, exist_ok=True)
        return b"", 0

    if command.startswith("cat "):
        parts = shlex.split(command)
        if len(parts) > 1:
            path = local_path(parts[1])
            if path.is_file():
                return path.read_bytes(), 0
        return b"", 1

    if command.startswith("ps "):
        return handle_ps(state, command)

    if command.startswith("kill ") or "pkill " in command:
        return handle_kill(state, command)

    if "nvidia-smi" in command:
        if "utilization.gpu" in command:
            return b"0, 10000, 0\n1, 20000, 0\n", 0
        return b"0, 10000\n1, 20000\n", 0

    if command.startswith("tail "):
        return handle_tail(command)

    if command.startswith("bash -s -- "):
        return handle_status(state, command)

    if command == "bash -s":
        return handle_launch(state, stdin)

    return b"", 0


def main() -> int:
    state = load_state()
    host, command = split_ssh_args(sys.argv[1:])
    stdin = sys.stdin.buffer.read()
    state["calls"].append(
        {
            "host": host,
            "cmd": command,
            "stdin": stdin[:2000].decode("utf-8", "replace"),
        }
    )
    try:
        output, code = handle(state, command, stdin)
    finally:
        save_state(state)
    if code != 0 and "|| true" in command:
        code = 0
    sys.stdout.buffer.write(output)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
