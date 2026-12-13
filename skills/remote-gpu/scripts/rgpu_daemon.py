#!/usr/bin/env python3
"""Persistent SSH daemon for the remote-gpu skill.

The daemon owns exactly one ssh process and one remote bash. Commands are sent
through a localhost socket, so `cd`, exported variables and conda environments
survive between invocations. The ssh process uses ServerAlive* options and is
reconnected automatically; tmux jobs survive a reconnect.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import queue
import re
import secrets
import shlex
import socket
import socketserver
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

import rgpu_core as core

LOG = logging.getLogger("rgpu.daemon")
MAX_OUTPUT_BYTES = 8 * 1024 * 1024


class ConnectionLost(RuntimeError):
    pass


class BusyError(RuntimeError):
    pass


class SshSession:
    def __init__(self, config: dict, state: dict, nonce: str):
        self.config = config
        self.state = state
        self.nonce = nonce
        self.proc: subprocess.Popen | None = None
        self.reader: threading.Thread | None = None
        self.buffer = b""
        self.pre_ready: list[str] = []
        self.ready = threading.Event()
        self.connected = False
        self.dead = False
        self.cd_failed = False
        self.last_cwd = core.source_dir(config)
        self.seq = 0
        self.active: dict | None = None
        self.in_command = False
        self.stop_event = threading.Event()
        self.reconnecting = False
        self.reconnect_count = 0
        self.lock = threading.RLock()

    # ---------- connection ----------

    def start(self) -> None:
        # Suppress the automatic reconnect path during the first connection;
        # a failed first connection should surface to the caller immediately.
        self.reconnecting = True
        try:
            self._spawn()
            if not self.ready.wait(35):
                detail = "\n".join(self.pre_ready[-20:])
                self._stop_proc()
                raise ConnectionLost(
                    "ssh did not become ready within 35s"
                    + (f"\n--- ssh output ---\n{detail}" if detail else "")
                )
            if self.cd_failed:
                raise ConnectionLost(
                    f"remote source directory does not exist: "
                    f"{core.source_dir(self.config)} (run `rgpu ensure`)"
                )

        finally:
            self.reconnecting = False

    def _spawn(self) -> None:
        self.ready.clear()
        self.connected = False
        self.dead = False
        self.cd_failed = False
        self.buffer = b""
        self.pre_ready = []
        self.in_command = False

        cmd = core.ssh_base(self.config) + ["bash", "--noprofile", "--norc"]
        LOG.info("spawning: %s", " ".join(shlex.quote(x) for x in cmd))
        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
        )
        self.reader = threading.Thread(target=self._read_loop, daemon=True)
        self.reader.start()

        preamble = (
            "export LANG=C.UTF-8\n"
            "export LC_ALL=C.UTF-8\n"
            "export TERM=dumb\n"
            "umask 022\n"
            f"cd {core.quote(core.source_dir(self.config))} || echo __RGP_CD_FAIL__\n"
            f"echo __RGP_READY_{self.nonce}__\n"
        )
        self._write(preamble)
        # If the worker died immediately, do not wait the full timeout.
        for _ in range(50):
            if self.ready.is_set() or self.proc.poll() is not None:
                break
            time.sleep(0.1)

    def _write(self, text: str) -> None:
        proc = self.proc
        if not proc or not proc.stdin:
            raise ConnectionLost("ssh is not running")
        try:
            proc.stdin.write(text.encode("utf-8"))
            proc.stdin.flush()
        except Exception as exc:
            raise ConnectionLost(f"failed to write to ssh: {exc}") from exc

    def _read_loop(self) -> None:
        proc = self.proc
        if not proc or not proc.stdout:
            return
        try:
            while not self.stop_event.is_set():
                chunk = proc.stdout.read(8192)
                if not chunk:
                    break
                self.buffer += chunk
                while b"\n" in self.buffer:
                    line, self.buffer = self.buffer.split(b"\n", 1)
                    self._handle_line(line.decode("utf-8", "replace"))
        except Exception as exc:
            LOG.debug("reader stopped: %s", exc)
        finally:
            if not self.stop_event.is_set():
                self._on_lost()

    def _handle_line(self, line: str) -> None:
        if not self.connected:
            if line == "__RGP_CD_FAIL__":
                self.cd_failed = True
                return
            if line == f"__RGP_READY_{self.nonce}__":
                self.connected = True
                self.ready.set()
                return
            if line.strip():
                self.pre_ready.append(line)
                self.pre_ready = self.pre_ready[-50:]
            return

        begin = re.match(
            rf"^__RGP_{re.escape(self.nonce)}_(\d+)_BEGIN__$", line
        )
        if begin:
            self.in_command = True
            return

        end = re.match(
            rf"^__RGP_{re.escape(self.nonce)}_(\d+)_END__ (\d+)(?:\t(.*))?$",
            line,
        )
        if end:
            rc = int(end.group(2))
            cwd = (end.group(3) or "").strip()
            if cwd:
                self.last_cwd = cwd
            self.in_command = False
            active = self.active
            if active:
                active["rc"] = rc
                active["done"].set()
                try:
                    active["queue"].put_nowait(("end", rc))
                except queue.Full:
                    active["truncated"] = True
            return

        active = self.active
        if active and self.in_command:
            text = line + "\n"
            active["size"] += len(text.encode("utf-8", "replace"))
            if active["size"] <= MAX_OUTPUT_BYTES:
                try:
                    active["queue"].put_nowait(("chunk", text))
                except queue.Full:
                    active["truncated"] = True
            else:
                active["truncated"] = True

    def _on_lost(self) -> None:
        self.connected = False
        self.ready.clear()
        active = self.active
        if active and not active["done"].is_set():
            active["lost"] = True
            active["done"].set()
            try:
                active["queue"].put_nowait(("lost", None))
            except queue.Full:
                pass
        if not self.stop_event.is_set() and not self.reconnecting:
            self.reconnecting = True
            threading.Thread(target=self._reconnect_loop, daemon=True).start()

    def _reconnect_loop(self) -> None:
        minutes = int(self.config.get("reconnect_minutes") or 10)
        deadline = time.time() + max(1, minutes) * 60
        backoff = 3.0
        LOG.warning("ssh connection lost; reconnecting for up to %s min", minutes)
        try:
            while not self.stop_event.is_set() and time.time() < deadline:
                if self.stop_event.wait(backoff):
                    return
                try:
                    self._stop_proc()
                    self._spawn()
                    if self.ready.wait(35):
                        if self.cd_failed:
                            raise ConnectionLost(
                                f"remote source directory missing: "
                                f"{core.source_dir(self.config)}"
                            )
                        self.reconnect_count += 1
                        LOG.info("reconnected (count=%s)", self.reconnect_count)
                        if self.last_cwd and self.last_cwd != core.source_dir(self.config):
                            try:
                                active = self.run(
                                    f"cd {core.quote(self.last_cwd)} 2>/dev/null || true",
                                    timeout=10,
                                )
                                self.wait_active(active, 10, lambda _text: None)
                            except Exception:
                                pass
                        return
                except Exception as exc:
                    LOG.warning("reconnect attempt failed: %s", exc)
                backoff = min(backoff * 2, 30.0)
            self.dead = True
            LOG.error("reconnect window expired")
        finally:
            self.reconnecting = False

    def _stop_proc(self) -> None:
        proc = self.proc
        self.proc = None
        self.connected = False
        if proc:
            try:
                if proc.stdin:
                    proc.stdin.close()
            except Exception:
                pass
            try:
                proc.terminate()
            except Exception:
                pass
            try:
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            try:
                if proc.stdout:
                    proc.stdout.close()
            except Exception:
                pass
        if self.reader and self.reader.is_alive():
            self.reader.join(timeout=2)
        self.reader = None

    def stop(self) -> None:
        self.stop_event.set()
        active = self.active
        if active:
            active["done"].set()
        self._stop_proc()

    # ---------- commands ----------

    def run(self, command: str, timeout: float = 120) -> dict:
        with self.lock:
            if not self.connected or not self.proc:
                raise ConnectionLost(
                    "ssh is not connected"
                    + (" (reconnect window expired; run `rgpu open`)" if self.dead else "")
                )
            active = self.active
            if active and not active["done"].is_set():
                raise BusyError(f"command {active['seq']} is still running")
            self.seq += 1
            seq = self.seq
            active = {
                "seq": seq,
                "queue": queue.Queue(maxsize=4096),
                "rc": None,
                "done": threading.Event(),
                "size": 0,
                "truncated": False,
                "lost": False,
                "command": command,
            }
            self.active = active
            b64 = core.b64_text(command)
            wrapper = (
                f"printf '\\n__RGP_{self.nonce}_{seq}_BEGIN__\\n'; "
                f"eval \"$(printf %s '{b64}' | base64 -d)\" </dev/null; "
                f"printf '\\n__RGP_{self.nonce}_{seq}_END__ %s\\t%s\\n' \"$?\" \"$PWD\""
            )
            try:
                self._write(wrapper + "\n")
            except Exception:
                active["done"].set()
                self.active = None
                raise
            return active

    def wait_active(self, active: dict, timeout: float, on_chunk) -> int | None:
        deadline = time.time() + max(0.0, timeout)
        remaining = max(0.0, deadline - time.time())
        while True:
            try:
                item = active["queue"].get(timeout=min(0.25, max(0.01, remaining)))
            except queue.Empty:
                if active["done"].is_set():
                    if active.get("lost"):
                        raise ConnectionLost("ssh connection lost while the command was running")
                    return active["rc"]
                if time.time() >= deadline:
                    return None
                remaining = max(0.0, deadline - time.time())
                continue
            kind, payload = item
            if kind == "chunk":
                on_chunk(payload)
            elif kind == "end":
                return payload
            elif kind == "lost":
                raise ConnectionLost("ssh connection lost while the command was running")

    def status(self) -> dict:
        active = self.active
        return {
            "connected": self.connected,
            "dead": self.dead,
            "cwd": self.last_cwd,
            "reconnect_count": self.reconnect_count,
            "active": active["seq"] if active and not active["done"].is_set() else None,
        }


class RgpuServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address, handler, config, state, session: SshSession, token: str):
        super().__init__(address, handler)
        self.config = config
        self.state = state
        self.session = session
        self.token = token
        self.last_request = time.time()
        self.stop_event = threading.Event()
        self._shutting_down = False

    def shutdown_all(self) -> None:
        if self._shutting_down:
            return
        self._shutting_down = True
        LOG.info("shutting down daemon")
        try:
            self.server_close()
        except Exception:
            pass
        try:
            self.session.stop()
        finally:
            self.stop_event.set()
            try:
                self.shutdown()
            except Exception:
                pass
            session_file = core.state_paths(self.state["project"])["session"]
            data = core.read_json(session_file, {})
            if data.get("token") == self.token:
                try:
                    session_file.unlink()
                except Exception:
                    pass


class Handler(socketserver.StreamRequestHandler):
    def _send(self, obj: dict) -> None:
        try:
            self.wfile.write(
                (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
            )
            self.wfile.flush()
        except Exception:
            pass

    def handle(self) -> None:
        server: RgpuServer = self.server  # type: ignore[assignment]
        try:
            raw = self.rfile.readline(4 * 1024 * 1024)
            if not raw:
                return
            request = json.loads(raw.decode("utf-8"))
        except Exception:
            self._send({"type": "error", "message": "bad request"})
            return
        if request.get("token") != server.token:
            self._send({"type": "error", "message": "bad token"})
            return
        server.last_request = time.time()
        op = request.get("op")
        if op == "ping":
            self._send({"type": "pong"})
        elif op == "status":
            self._send({"type": "status", **server.session.status()})
        elif op == "run":
            self._op_run(request)
        elif op == "wait":
            self._op_wait(request)
        elif op == "put":
            self._op_put(request)
        elif op == "close":
            self._send({"type": "ok"})
            threading.Thread(target=server.shutdown_all, daemon=True).start()
        else:
            self._send({"type": "error", "message": f"unknown op {op!r}"})

    def _op_run(self, request: dict) -> None:
        server: RgpuServer = self.server  # type: ignore[assignment]
        cmd = request.get("cmd") or ""
        timeout = float(request.get("timeout") or 120)
        try:
            active = server.session.run(cmd, timeout=timeout)
        except BusyError:
            active = server.session.active
            self._send(
                {
                    "type": "busy",
                    "id": active["seq"] if active else None,
                    "message": "another command is still running; use `rgpu wait <id>`",
                }
            )
            return
        except Exception as exc:
            self._send({"type": "error", "message": str(exc)})
            return
        self._send({"type": "start", "id": active["seq"]})
        self._stream(active, timeout)

    def _stream(self, active: dict, timeout: float) -> None:
        server: RgpuServer = self.server  # type: ignore[assignment]

        def on_chunk(text: str) -> None:
            self._send({"type": "chunk", "data": text})

        try:
            rc = server.session.wait_active(active, timeout, on_chunk)
        except ConnectionLost as exc:
            self._send({"type": "lost", "message": str(exc)})
            return
        if rc is None:
            self._send(
                {
                    "type": "timeout",
                    "id": active["seq"],
                    "running": True,
                    "truncated": active.get("truncated", False),
                }
            )
        else:
            self._send(
                {
                    "type": "end",
                    "id": active["seq"],
                    "rc": rc,
                    "truncated": active.get("truncated", False),
                }
            )

    def _op_wait(self, request: dict) -> None:
        server: RgpuServer = self.server  # type: ignore[assignment]
        seq = request.get("id")
        active = server.session.active
        if not active or active["seq"] != seq:
            self._send({"type": "error", "message": f"no active command {seq!r}"})
            return
        timeout = float(request.get("timeout") or 120)
        if active["done"].is_set():
            # Drain everything the first (timed-out) caller did not consume.
            while True:
                try:
                    kind, payload = active["queue"].get_nowait()
                except queue.Empty:
                    break
                if kind == "chunk":
                    self._send({"type": "chunk", "data": payload})
            if active.get("lost"):
                self._send({"type": "lost", "message": "ssh connection lost"})
                return
            self._send(
                {
                    "type": "end",
                    "id": seq,
                    "rc": active["rc"],
                    "truncated": active.get("truncated", False),
                }
            )
            return
        self._stream(active, timeout)

    def _op_put(self, request: dict) -> None:
        server: RgpuServer = self.server  # type: ignore[assignment]
        path = (request.get("path") or "").replace("\\", "/")
        data_b64 = request.get("data_b64") or ""
        if len(data_b64) > 2 * 1024 * 1024:
            self._send({"type": "error", "message": "put payload is too large"})
            return
        target = core.remote_abs(server.config, path)
        root = server.config["remote_dir"].rstrip("/") + "/"
        if target != server.config["remote_dir"] and not target.startswith(root):
            self._send({"type": "error", "message": "put path escapes the remote project"})
            return
        parent = target.rsplit("/", 1)[0] or "/"
        cmd = (
            f"mkdir -p {core.quote(parent)} && "
            f"printf %s {core.quote(data_b64)} | base64 -d > {core.quote(target)}"
        )
        try:
            active = server.session.run(cmd, timeout=30)
        except Exception as exc:
            self._send({"type": "error", "message": str(exc)})
            return
        self._send({"type": "start", "id": active["seq"]})
        self._stream(active, 30)


def _idle_monitor(server: RgpuServer) -> None:
    minutes = int(server.config.get("idle_timeout_minutes") or 0)
    if minutes <= 0:
        return
    while not server.stop_event.wait(30):
        active = server.session.active
        if active and not active["done"].is_set():
            continue
        if time.time() - server.last_request > minutes * 60:
            LOG.info("idle timeout after %s minutes", minutes)
            server.shutdown_all()
            return


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rgpu-daemon")
    parser.add_argument("--project", required=True)
    args = parser.parse_args(argv)

    project = Path(args.project).resolve()
    state = core.ensure_state_dir(project)
    state["project"] = project  # convenience for shutdown_all

    logging.basicConfig(
        filename=str(state["daemon_log"]),
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        encoding="utf-8",
    )

    try:
        config = core.load_config(project)
        core.validate_config(config)
        nonce = secrets.token_hex(8)
        session = SshSession(config, state, nonce)
        session.start()

        token = secrets.token_hex(24)
        server = RgpuServer(
            ("127.0.0.1", 0), Handler, config, state, session, token
        )
        port = server.server_address[1]
        session_file = state["session"]
        core.write_json(
            session_file,
            {
                "pid": os.getpid(),
                "port": port,
                "token": token,
                "nonce": nonce,
                "host": config["host"],
                "remote_dir": config["remote_dir"],
                "started_at": core.iso_now(),
                "version": core.VERSION,
            },
        )
        try:
            os.chmod(session_file, 0o600)
        except Exception:
            pass
        LOG.info(
            "ready host=%s remote_dir=%s port=%s pid=%s",
            config["host"],
            config["remote_dir"],
            port,
            os.getpid(),
        )
        threading.Thread(target=_idle_monitor, args=(server,), daemon=True).start()
        try:
            server.serve_forever(poll_interval=0.5)
        finally:
            server.shutdown_all()
        return 0
    except Exception as exc:
        LOG.error("daemon failed: %s\n%s", exc, traceback.format_exc())
        try:
            state["session"].unlink()
        except Exception:
            pass
        print(f"rgpu daemon failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
