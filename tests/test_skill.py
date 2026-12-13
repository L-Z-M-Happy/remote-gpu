from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SYNC_PATH = ROOT / "scripts" / "sync.py"

spec = importlib.util.spec_from_file_location("rgpu_sync", SYNC_PATH)
sync = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(sync)


class ExcludeTest(unittest.TestCase):
    def test_root_anchored_data(self) -> None:
        self.assertTrue(sync.matches("data/x", "/data/"))
        self.assertFalse(sync.matches("src/data/x", "/data/"))

    def test_secret_basename(self) -> None:
        self.assertTrue(sync.matches(".env", ".env"))
        self.assertTrue(sync.matches("sub/.env", ".env"))
        self.assertTrue(sync.matches("config/.env.local", ".env.*"))

    def test_outputs_directory(self) -> None:
        self.assertTrue(sync.matches("outputs/x", "outputs/"))
        self.assertTrue(sync.matches("src/outputs/x", "outputs/"))


class ValidationTest(unittest.TestCase):
    def test_host(self) -> None:
        self.assertEqual(sync.validate_host("gpu2"), "gpu2")
        self.assertEqual(sync.validate_host("root@10.0.0.1"), "root@10.0.0.1")
        with self.assertRaises(sync.SyncError):
            sync.validate_host("-oProxyCommand=calc.exe")
        with self.assertRaises(sync.SyncError):
            sync.validate_host("gpu 2")

    def test_remote_root(self) -> None:
        self.assertEqual(sync.validate_remote_root("/data/work/"), "/data/work")
        with self.assertRaises(sync.SyncError):
            sync.validate_remote_root("/")
        with self.assertRaises(sync.SyncError):
            sync.validate_remote_root("relative")
        with self.assertRaises(sync.SyncError):
            sync.validate_remote_root("/data/../etc")

    def test_newline_filename_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            with mock.patch.object(
                sync.os, "walk", return_value=[(str(project), [], ["a\nb"])]
            ):
                with self.assertRaises(sync.SyncError):
                    sync.collect_files(project, [])


class RemoteTest(unittest.TestCase):
    def test_remote_files_uses_nul_and_sentinel(self) -> None:
        fake = SimpleNamespace(
            returncode=0,
            stdout=b"profile banner\n__RGP_FILES__\n./keep.py\0./old.py\0",
            stderr=b"",
        )
        with mock.patch.object(sync, "ssh", return_value=fake):
            files = sync.remote_files("gpu2", "/data/work/proj", [])
        self.assertEqual(files, ["keep.py", "old.py"])

    def test_delete_remote_payload(self) -> None:
        fake = SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
        with mock.patch.object(sync, "ssh", return_value=fake) as call:
            sync.delete_remote("gpu2", "/data/work/proj", ["a b", "old.py"])
        payload = call.call_args.kwargs["input_bytes"]
        self.assertEqual(payload, b"a b\0old.py\0")


class ShellTest(unittest.TestCase):
    def test_shell_syntax(self) -> None:
        if os.name == "nt":
            self.skipTest("run bash -n manually on Windows")
        bash = shutil.which("bash")
        if not bash:
            self.skipTest("bash not found")
        for script in sorted((ROOT / "examples").glob("*.sh")):
            proc = subprocess.run(
                [bash, "-n", str(script)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, f"{script}: {proc.stderr}")

    def test_sync_help(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(SYNC_PATH), "--help"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == "__main__":
    unittest.main()
