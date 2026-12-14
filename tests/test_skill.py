from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from _bash import find_bash

ROOT = Path(__file__).resolve().parents[1]
SYNC_PATH = ROOT / "scripts" / "sync.py"

spec = importlib.util.spec_from_file_location("rgpu_sync", SYNC_PATH)
sync = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(sync)


def fake_proc(stdout: bytes = b"", stderr: bytes = b"", code: int = 0):
    return SimpleNamespace(returncode=code, stdout=stdout, stderr=stderr)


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

    def test_anchored_directory_glob(self) -> None:
        self.assertTrue(sync.matches("vendor-a/x", "/vendor-*/"))
        self.assertFalse(sync.matches("src/vendor-a/x", "/vendor-*/"))

    def test_file_glob_does_not_cross_segments(self) -> None:
        self.assertTrue(sync.matches("src/b.py", "src/*.py"))
        self.assertFalse(sync.matches("src/a/b.py", "src/*.py"))

    def test_nested_git_is_excluded(self) -> None:
        self.assertTrue(sync.matches("a/.git/config", ".git/"))
        self.assertTrue(sync.matches(".git/config", ".git/"))

    def test_anchored_file(self) -> None:
        self.assertTrue(sync.matches("config.json", "/config.json"))
        self.assertFalse(sync.matches("sub/config.json", "/config.json"))

    def test_double_star(self) -> None:
        self.assertTrue(sync.matches("a/b/c.py", "a/**/*.py"))
        self.assertTrue(sync.matches("a/c.py", "a/**/*.py"))
        self.assertTrue(sync.matches("a/b/c.py", "a/**"))
        self.assertTrue(sync.matches("x/y/cache/z", "**/cache/"))


class ValidationTest(unittest.TestCase):
    def test_host(self) -> None:
        self.assertEqual(sync.validate_host("gpu2"), "gpu2")
        self.assertEqual(sync.validate_host("root@10.0.0.1"), "root@10.0.0.1")
        self.assertEqual(sync.validate_host("root@[::1]"), "root@[::1]")
        with self.assertRaises(sync.SyncError):
            sync.validate_host("-oProxyCommand=calc.exe")
        with self.assertRaises(sync.SyncError):
            sync.validate_host("gpu 2")
        with self.assertRaises(sync.SyncError):
            sync.validate_host("gpu2:2222")
        with self.assertRaises(sync.SyncError):
            sync.validate_host("[::1]:2222")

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

    def test_cli_negation_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(sync.SyncError):
                sync.load_patterns(Path(tmp), ["!keep"])


class RemoteTest(unittest.TestCase):
    def test_remote_files_uses_nul_and_sentinel(self) -> None:
        fake = fake_proc(b"profile banner\n__RGP_FILES__\n./keep.py\0./old.py\0")
        with mock.patch.object(sync, "ssh", return_value=fake):
            files = sync.remote_files("gpu2", "/data/work/proj", [])
        self.assertEqual(files, ["keep.py", "old.py"])

    def test_delete_remote_payload(self) -> None:
        with mock.patch.object(sync, "ssh", return_value=fake_proc()) as call:
            sync.delete_remote("gpu2", "/data/work/proj", ["a b", "old.py"])
        payload = call.call_args.kwargs["input_bytes"]
        self.assertEqual(payload, b"a b\0old.py\0")

    def test_delete_remote_recursive_command(self) -> None:
        with mock.patch.object(sync, "ssh", return_value=fake_proc()) as call:
            sync.delete_remote("gpu2", "/data/work/proj", ["thing"], recursive=True)
        self.assertIn("rm -rf --", call.call_args.args[1])

    def test_remote_text_reports_exit_code_without_output(self) -> None:
        failure = fake_proc(b"", b"", code=255)
        with mock.patch.object(sync, "ssh", return_value=failure):
            with self.assertRaises(sync.SyncError) as raised:
                sync.remote_text("gpu2", "true")
        self.assertIn("255", str(raised.exception))


class ConflictTest(unittest.TestCase):
    def test_file_to_directory(self) -> None:
        self.assertEqual(
            sync.conflict_roots(["thing"], ["thing/child.txt"]), ["thing"]
        )

    def test_directory_to_file(self) -> None:
        self.assertEqual(
            sync.conflict_roots(["thing/child.txt"], ["thing"]), ["thing"]
        )

    def test_unrelated(self) -> None:
        self.assertEqual(sync.conflict_roots(["old.py"], ["new.py"]), [])


class EnsureRemoteTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.project = Path(self.tmp.name) / "proj"
        self.project.mkdir()
        self.remote_dir = f"/data/work/{self.project.name}"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def marker(self, project: str, local_root: str) -> str:
        return "\n__RGP_MARKER__\n" + json.dumps(
            {"project": project, "local_root": local_root}
        )

    def test_matching_marker(self) -> None:
        with mock.patch.object(
            sync,
            "remote_text",
            return_value=self.marker(self.project.name, str(self.project)),
        ), contextlib.redirect_stdout(io.StringIO()):
            sync.ensure_remote("gpu2", self.remote_dir, self.project, False, dry_run=True)

    def test_project_mismatch(self) -> None:
        with mock.patch.object(
            sync, "remote_text", return_value=self.marker("other", str(self.project))
        ):
            with self.assertRaises(sync.SyncError):
                sync.ensure_remote(
                    "gpu2", self.remote_dir, self.project, True, dry_run=True
                )

    def test_local_root_mismatch_needs_adopt(self) -> None:
        text = self.marker(self.project.name, "/old/path/proj")
        with mock.patch.object(sync, "remote_text", return_value=text):
            with self.assertRaises(sync.SyncError):
                sync.ensure_remote(
                    "gpu2", self.remote_dir, self.project, False, dry_run=True
                )
            with contextlib.redirect_stdout(io.StringIO()):
                sync.ensure_remote(
                    "gpu2", self.remote_dir, self.project, True, dry_run=True
                )

    def test_unmarked_non_empty_needs_adopt(self) -> None:
        def remote_text(host: str, command: str, timeout: int = 60) -> str:
            if "__RGP_MARKER__" in command:
                return "\n__RGP_MARKER__\n"
            return "\n__RGP_PROBE__\n/data/work/proj/file"

        with mock.patch.object(sync, "remote_text", side_effect=remote_text):
            with self.assertRaises(sync.SyncError):
                sync.ensure_remote(
                    "gpu2", self.remote_dir, self.project, False, dry_run=True
                )
            with contextlib.redirect_stdout(io.StringIO()):
                sync.ensure_remote(
                    "gpu2", self.remote_dir, self.project, True, dry_run=True
                )


class MainTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.project = Path(self.tmp.name) / "proj"
        self.project.mkdir()
        (self.project / "keep.py").write_text("print(1)\n", encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_dry_run_does_not_mutate(self) -> None:
        def remote_text(host: str, command: str, timeout: int = 60) -> str:
            if "__RGP_MARKER__" in command:
                return "\n__RGP_MARKER__\n"
            return "\n__RGP_PROBE__\n"

        def fake_ssh(host, command, input_bytes=None, timeout=3600):
            return fake_proc(b"\n__RGP_FILES__\n./old.py\0")

        out = io.StringIO()
        with mock.patch.object(sync, "remote_text", side_effect=remote_text), \
            mock.patch.object(sync, "ssh", side_effect=fake_ssh), \
            mock.patch.object(sync, "push_tar") as push, \
            mock.patch.object(sync, "delete_remote") as delete, \
            contextlib.redirect_stdout(out):
            code = sync.main(
                [
                    "--project",
                    str(self.project),
                    "--host",
                    "gpu2",
                    "--remote-root",
                    "/data/work",
                    "--dry-run",
                ]
            )
        self.assertEqual(code, 0)
        push.assert_not_called()
        delete.assert_not_called()
        self.assertIn("dry-run", out.getvalue())
        self.assertIn("- old.py", out.getvalue())

    def test_config_must_be_an_object(self) -> None:
        (self.project / ".rgpu").mkdir()
        (self.project / ".rgpu" / "config.json").write_text("[]", encoding="utf-8")
        with self.assertRaises(sync.SyncError):
            sync.main(["--project", str(self.project)])

    def test_filesystem_root_is_rejected(self) -> None:
        root = Path(tempfile.gettempdir()).anchor
        with self.assertRaises(sync.SyncError):
            sync.main(["--project", root, "--host", "gpu2", "--remote-root", "/data"])


class ShellTest(unittest.TestCase):
    def test_shell_syntax(self) -> None:
        bash = find_bash()
        if not bash:
            self.skipTest("Git Bash not found")
        for script in sorted((ROOT / "examples").glob("*.sh")):
            proc = subprocess.run(
                [bash, "-n", str(script)],
                capture_output=True,
                timeout=30,
            )
            if proc.returncode != 0:
                self.fail(f"{script}: {proc.stderr.decode('utf-8', 'replace')}")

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
