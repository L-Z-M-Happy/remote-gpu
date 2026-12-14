from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from _bash import find_bash

ROOT = Path(__file__).resolve().parents[1]
FAKE_SSH = ROOT / "tests" / "fake_ssh.py"


def posix_path(path: Path | str) -> str:
    text = str(path).replace("\\", "/")
    match = re.match(r"^([A-Za-z]):/(.*)$", text)
    if match:
        return f"/{match.group(1).lower()}/{match.group(2)}"
    return text


def write_wrapper(path: Path, lines: list[str]) -> Path:
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    path.chmod(0o755)
    return path


def ssh_wrapper(base: Path, python: Path) -> Path:
    wrapper = base / "fake_ssh"
    if os.name == "nt":
        return write_wrapper(
            wrapper,
            [
                "#!/usr/bin/env bash",
                f'exec "{posix_path(python)}" "{FAKE_SSH}" "$@"',
            ],
        )
    return write_wrapper(
        wrapper,
        [
            "#!/bin/sh",
            f'exec "{python}" "{FAKE_SSH}" "$@"',
        ],
    )


def crlf_python(base: Path, python: Path) -> Path:
    """A Python wrapper that writes CRLF for the metadata parser only."""
    wrapper = base / "python_crlf"
    real = posix_path(python) if os.name == "nt" else str(python)
    return write_wrapper(
        wrapper,
        [
            "#!/usr/bin/env bash",
            'if [[ "$*" == *"json.loads(sys.argv[1])"* ]]; then',
            f'  "{real}" "$@" | awk \'{{ printf "%s\\r\\n", $0 }}\'',
            "else",
            f'  exec "{real}" "$@"',
            "fi",
        ],
    )


class HelperExecutionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.bash = find_bash()
        if not cls.bash:
            raise unittest.SkipTest("Git Bash not found")

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.project = self.base / "proj"
        self.project.mkdir()
        self.remote = self.base / "remote"
        self.remote.mkdir()
        self.remote_project = self.remote / self.project.name
        (self.remote_project / ".rgpu" / "jobs").mkdir(parents=True)
        (self.remote_project / "source").mkdir()
        (self.remote_project / "source" / "run.sh").write_text(
            "#!/usr/bin/env bash\nsleep 60\n", encoding="utf-8"
        )
        (self.remote_project / "logs" / "exp1").mkdir(parents=True)
        (self.remote_project / "logs" / "exp1" / "train.log").write_text(
            "START\n", encoding="utf-8"
        )
        self.state_path = self.base / "state.json"
        self.state_path.write_text(
            json.dumps({"procs": {}, "groups": {}, "calls": [], "next_pid": 40001}),
            encoding="utf-8",
        )
        self.env = os.environ.copy()
        self.env["RGPU_SSH"] = posix_path(ssh_wrapper(self.base, Path(sys.executable)))
        self.env["RGPU_PYTHON"] = posix_path(Path(sys.executable))
        self.env["RGPU_FAKE_STATE"] = str(self.state_path)
        self.env["RGPU_FAKE_ROOT"] = str(self.remote)
        self.env["RGPU_SSH_ARGV"] = json.dumps([sys.executable, str(FAKE_SSH)])
        self.env["RGPU_STOP_GRACE"] = "0"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_script(self, script: str, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [self.bash, str(ROOT / "examples" / script), *args],
            cwd=str(self.project),
            env=self.env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def args(self, *extra: str) -> list[str]:
        return [
            "--project",
            str(self.project),
            "--host",
            "fake",
            "--root",
            "/rgpu-test",
            "--name",
            "exp1",
            *extra,
        ]

    @property
    def meta_path(self) -> Path:
        return self.remote_project / ".rgpu" / "jobs" / "exp1.json"

    def write_meta(self, **overrides) -> None:
        data = {
            "job": "exp1",
            "pid": 40001,
            "pgid": 40001,
            "process_group": True,
            "script": "run.sh",
            "log": "logs/exp1/train.log",
            "gpu": "0",
            "started_at": "2026-12-13T20:00:00+08:00",
        }
        data.update(overrides)
        self.meta_path.write_text(json.dumps(data), encoding="utf-8")

    def set_proc(
        self,
        *,
        pid: int = 40001,
        pgid: int = 40001,
        alive: bool = True,
        group: bool = True,
        args: str | None = None,
    ) -> None:
        state = self.state()
        state["procs"][str(pid)] = {
            "args": args
            or f"bash {self.remote_project.as_posix()}/source/run.sh",
            "pgid": pgid,
            "alive": alive,
        }
        state["groups"][str(pgid)] = group
        self.save(state)

    def state(self) -> dict:
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def save(self, state: dict) -> None:
        self.state_path.write_text(json.dumps(state), encoding="utf-8")

    def calls(self) -> list[str]:
        return [call["cmd"] for call in self.state()["calls"]]

    def test_pick_gpu_uses_most_free(self) -> None:
        result = self.run_script("pick_gpu.sh", "--host", "fake")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "1")

    def test_crlf_metadata_uses_process_group(self) -> None:
        self.write_meta()
        self.set_proc()
        self.env["RGPU_PYTHON"] = posix_path(
            crlf_python(self.base, Path(sys.executable))
        )
        result = self.run_script("job_status.sh", *self.args("--stop"))
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertTrue(
            any("kill -TERM -40001" in cmd for cmd in self.calls()),
            self.calls(),
        )

    def test_pgid_mismatch_refuses_then_force(self) -> None:
        self.write_meta(pgid=999999)
        self.set_proc()
        result = self.run_script("job_status.sh", *self.args("--stop"))
        self.assertEqual(result.returncode, 1)
        self.assertIn("metadata says 999999", result.stderr)
        self.assertFalse(
            any("kill -TERM -999999" in cmd for cmd in self.calls()),
            self.calls(),
        )

        result = self.run_script("job_status.sh", *self.args("--stop", "--force"))
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertTrue(
            any("kill -TERM -40001" in cmd for cmd in self.calls()),
            self.calls(),
        )
        self.assertFalse(self.state()["groups"]["40001"])

    def test_orphan_group_requires_force(self) -> None:
        self.write_meta()
        self.set_proc(alive=False, group=True)
        result = self.run_script("job_status.sh", *self.args("--stop"))
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "leader 40001 is gone but process group 40001 is alive",
            result.stderr,
        )

        result = self.run_script("job_status.sh", *self.args("--stop", "--force"))
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("stopping orphaned process group", result.stdout)
        self.assertFalse(self.state()["groups"]["40001"])

    def test_duplicate_group_refused(self) -> None:
        self.write_meta()
        self.set_proc(alive=False, group=True)
        result = self.run_script(
            "launch_job.sh",
            "--project",
            str(self.project),
            "--host",
            "fake",
            "--root",
            "/rgpu-test",
            "--name",
            "exp1",
            "--script",
            "run.sh",
            "--log",
            "logs/exp1.log",
            "--gpu",
            "none",
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("still running", result.stderr)
        self.assertFalse(any(cmd == "bash -s" for cmd in self.calls()))

    def test_launch_writes_metadata(self) -> None:
        launch_args = [
            "--project",
            str(self.project),
            "--host",
            "fake",
            "--root",
            "/rgpu-test",
            "--name",
            "exp1",
            "--script",
            "run.sh",
            "--log",
            "logs/exp1.log",
            "--gpu",
            "none",
        ]
        result = self.run_script("launch_job.sh", *launch_args)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        meta = json.loads(self.meta_path.read_text(encoding="utf-8"))
        self.assertEqual(meta["pid"], 40001)
        self.assertEqual(meta["pgid"], 40001)
        self.assertTrue(meta["process_group"])
        self.assertEqual(meta["script"], "run.sh")
        self.assertEqual(meta["log"], "logs/exp1.log")
        self.assertTrue((self.remote_project / "logs" / "exp1.log").is_file())

        second = self.run_script("launch_job.sh", *launch_args)
        self.assertEqual(second.returncode, 1)
        self.assertIn("still running", second.stderr)

    def test_quick_job_keeps_metadata_after_process_exits(self) -> None:
        self.env["RGPU_FAKE_EXIT_ON_LAUNCH"] = "1"
        result = self.run_script(
            "launch_job.sh",
            "--project",
            str(self.project),
            "--host",
            "fake",
            "--root",
            "/rgpu-test",
            "--name",
            "quick",
            "--script",
            "run.sh",
            "--log",
            "logs/quick.log",
            "--gpu",
            "none",
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("pid: 40001", result.stdout)
        quick_meta = self.remote_project / ".rgpu" / "jobs" / "quick.json"
        self.assertTrue(quick_meta.is_file())
        self.assertFalse(any("not running after 1s" in line for line in result.stderr.splitlines()))
        status = self.run_script("job_status.sh", *self.args("--logs-only"))
        # The quick job uses its own name; no unrelated metadata is created.
        self.assertEqual(status.returncode, 1)
        status = self.run_script("job_status.sh", *self.args(), "--name", "quick", "--logs-only")
        self.assertEqual(status.returncode, 0, status.stderr + status.stdout)
        self.assertIn("status: finished", status.stdout)
        self.assertIn("exit_code: 0", status.stdout)

    def test_quick_failure_is_not_confused_with_launch_failure(self) -> None:
        self.env["RGPU_FAKE_EXIT_ON_LAUNCH"] = "1"
        self.env["RGPU_FAKE_EXIT_CODE"] = "7"
        result = self.run_script("launch_job.sh", *self.args(), "--script", "run.sh", "--log", "logs/exp1.log", "--gpu", "none")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        status = self.run_script("job_status.sh", *self.args("--logs-only"))
        self.assertEqual(status.returncode, 0, status.stderr + status.stdout)
        self.assertIn("status: failed", status.stdout)
        self.assertIn("exit_code: 7", status.stdout)

    def test_launch_exports_python(self) -> None:
        result = self.run_script(
            "launch_job.sh",
            "--project",
            str(self.project),
            "--host",
            "fake",
            "--root",
            "/rgpu-test",
            "--name",
            "exp1",
            "--script",
            "run.sh",
            "--log",
            "logs/exp1.log",
            "--gpu",
            "none",
            "--python",
            "/opt/py/bin/python",
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        launch_calls = [
            call for call in self.state()["calls"] if call["cmd"] == "bash -s"
        ]
        self.assertTrue(launch_calls)
        self.assertTrue(
            any("export PYTHON=/opt/py/bin/python" in call["stdin"] for call in launch_calls),
            launch_calls,
        )

    def test_missing_script_does_not_write_metadata(self) -> None:
        result = self.run_script(
            "launch_job.sh",
            "--project",
            str(self.project),
            "--host",
            "fake",
            "--root",
            "/rgpu-test",
            "--name",
            "exp1",
            "--script",
            "nope.sh",
            "--log",
            "logs/exp1.log",
            "--gpu",
            "none",
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("script not found", result.stderr)
        self.assertFalse(self.meta_path.exists())

    def test_log_path_is_required(self) -> None:
        result = self.run_script(
            "launch_job.sh",
            "--project",
            str(self.project),
            "--host",
            "fake",
            "--root",
            "/rgpu-test",
            "--name",
            "exp1",
            "--script",
            "run.sh",
            "--gpu",
            "none",
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("--log is required", result.stderr)
        self.assertFalse(self.meta_path.exists())
        self.assertFalse(any(call["cmd"] == "bash -s" for call in self.state()["calls"]))

    def test_launch_refreshes_server_profile(self) -> None:
        result = self.run_script(
            "launch_job.sh",
            *self.args(),
            "--script",
            "run.sh",
            "--log",
            "logs/exp1.log",
            "--gpu",
            "none",
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        output = self.project / ".rgpu" / "server.md"
        self.assertTrue(output.is_file(), result.stderr + result.stdout)
        text = output.read_text(encoding="utf-8")
        self.assertIn("Remote Server Profile", text)
        self.assertIn("run.sh", text)

    def test_status_refreshes_server_profile(self) -> None:
        self.write_meta()
        self.set_proc()
        result = self.run_script("job_status.sh", *self.args("--stop"))
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        output = self.project / ".rgpu" / "server.md"
        self.assertTrue(output.is_file(), result.stderr + result.stdout)
        self.assertIn("Remote Server Profile", output.read_text(encoding="utf-8"))

    def test_launch_reads_environment_from_config(self) -> None:
        (self.project / ".rgpu").mkdir(exist_ok=True)
        (self.project / ".rgpu" / "config.json").write_text(
            json.dumps(
                {
                    "host": "fake",
                    "remote_root": "/rgpu-test",
                    "conda_env": "train-env",
                    "python": "/opt/conda/envs/train-env/bin/python",
                }
            ),
            encoding="utf-8",
        )
        result = self.run_script(
            "launch_job.sh",
            *self.args(),
            "--script",
            "run.sh",
            "--log",
            "logs/exp1.log",
            "--gpu",
            "none",
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        meta = json.loads(self.meta_path.read_text(encoding="utf-8"))
        self.assertEqual(meta["conda_env"], "train-env")
        self.assertEqual(meta["python"], "/opt/conda/envs/train-env/bin/python")
        launch_calls = [
            call for call in self.state()["calls"] if call["cmd"] == "bash -s"
        ]
        self.assertTrue(
            any(
                "export PYTHON=/opt/conda/envs/train-env/bin/python" in call["stdin"]
                for call in launch_calls
            ),
            launch_calls,
        )
        profile_text = (self.project / ".rgpu" / "server.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("Conda environment: `train-env`", profile_text)
        self.assertIn("Python: `/opt/conda/envs/train-env/bin/python`", profile_text)


if __name__ == "__main__":
    unittest.main()
