from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SYNC_PATH = ROOT / "scripts" / "sync.py"
FAKE_SSH = ROOT / "tests" / "fake_ssh.py"

spec = importlib.util.spec_from_file_location("rgpu_sync_e2e", SYNC_PATH)
sync = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(sync)


class SyncE2ETest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.project = self.base / "proj"
        self.project.mkdir()
        self.remote = self.base / "remote"
        self.remote.mkdir()
        self.state_path = self.base / "state.json"
        self.state_path.write_text(
            json.dumps({"procs": {}, "groups": {}, "calls": [], "next_pid": 40001}),
            encoding="utf-8",
        )
        self.env = mock.patch.dict(
            os.environ,
            {
                "RGPU_SSH_ARGV": json.dumps([sys.executable, str(FAKE_SSH)]),
                "RGPU_FAKE_STATE": str(self.state_path),
                "RGPU_FAKE_ROOT": str(self.remote),
            },
        )
        self.env.start()

    def tearDown(self) -> None:
        self.env.stop()
        self.tmp.cleanup()

    def sync_project(self, *extra: str) -> int:
        with contextlib.redirect_stdout(io.StringIO()):
            return sync.main(
                [
                    "--project",
                    str(self.project),
                    "--host",
                    "fake",
                    "--remote-root",
                    "/rgpu-test",
                    *extra,
                ]
            )

    def source(self) -> Path:
        return self.remote / self.project.name / "source"

    def source_files(self) -> set[str]:
        root = self.source()
        if not root.exists():
            return set()
        return {
            path.relative_to(root).as_posix()
            for path in root.rglob("*")
            if path.is_file()
        }

    def test_excludes_and_deletion(self) -> None:
        (self.project / "keep.py").write_text("print(1)\n", encoding="utf-8")
        (self.project / "src" / "data").mkdir(parents=True)
        (self.project / "src" / "data" / "nested.txt").write_text(
            "nested\n", encoding="utf-8"
        )
        (self.project / "data").mkdir()
        (self.project / "data" / "root.txt").write_text("data\n", encoding="utf-8")
        (self.project / ".env").write_text("SECRET=1\n", encoding="utf-8")
        (self.project / "outputs").mkdir()
        (self.project / "outputs" / "out.txt").write_text("out\n", encoding="utf-8")
        (self.project / ".rgpuignore").write_text("outputs/\n", encoding="utf-8")
        (self.project / ".git").mkdir()
        (self.project / ".git" / "config").write_text("git\n", encoding="utf-8")

        self.assertEqual(self.sync_project(), 0)
        self.assertEqual(self.source().parent.name, self.project.name)
        files = self.source_files()
        self.assertIn("keep.py", files)
        self.assertIn("src/data/nested.txt", files)
        self.assertIn(".rgpuignore", files)
        self.assertNotIn("data/root.txt", files)
        self.assertNotIn(".env", files)
        self.assertNotIn("outputs/out.txt", files)
        self.assertNotIn(".git/config", files)

        (self.project / "src" / "data" / "nested.txt").unlink()
        self.assertEqual(self.sync_project(), 0)
        self.assertNotIn("src/data/nested.txt", self.source_files())

    def test_dry_run_does_not_upload(self) -> None:
        (self.project / "keep.py").write_text("x\n", encoding="utf-8")
        self.assertEqual(self.sync_project(), 0)
        (self.project / "new.py").write_text("x\n", encoding="utf-8")

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = sync.main(
                [
                    "--project",
                    str(self.project),
                    "--host",
                    "fake",
                    "--remote-root",
                    "/rgpu-test",
                    "--dry-run",
                ]
            )
        self.assertEqual(code, 0)
        self.assertNotIn("new.py", self.source_files())
        self.assertIn("dry-run", out.getvalue())

    def test_sync_refreshes_server_profile(self) -> None:
        (self.project / "keep.py").write_text("print(1)\n", encoding="utf-8")
        self.assertEqual(self.sync_project(), 0)
        output = self.project / ".rgpu" / "server.md"
        self.assertTrue(output.is_file(), "server profile was not created")
        text = output.read_text(encoding="utf-8")
        self.assertIn("Remote Server Profile", text)
        self.assertIn("keep.py", text)

    def test_file_directory_changes(self) -> None:
        thing = self.project / "thing"
        thing.write_text("file\n", encoding="utf-8")
        self.assertEqual(self.sync_project(), 0)
        self.assertTrue((self.source() / "thing").is_file())

        thing.unlink()
        thing.mkdir()
        (thing / "child.txt").write_text("child\n", encoding="utf-8")
        self.assertEqual(self.sync_project(), 0)
        self.assertTrue((self.source() / "thing").is_dir())
        self.assertTrue((self.source() / "thing" / "child.txt").is_file())

        shutil.rmtree(thing)
        thing.write_text("file-again\n", encoding="utf-8")
        self.assertEqual(self.sync_project(), 0)
        self.assertTrue((self.source() / "thing").is_file())


if __name__ == "__main__":
    unittest.main()
