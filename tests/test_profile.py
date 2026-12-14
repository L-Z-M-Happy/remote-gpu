from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
FAKE_SSH = ROOT / "tests" / "fake_ssh.py"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

spec = importlib.util.spec_from_file_location(
    "server_profile", SCRIPTS / "server_profile.py"
)
profile = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(profile)


class RenderTest(unittest.TestCase):
    def test_tree_rendering(self) -> None:
        entries = [
            ("d", "source"),
            ("f", "source/a.py"),
            ("d", "source/pkg"),
            ("f", "source/pkg/b.py"),
            ("f", "data/raw.bin"),
        ]
        text = profile.render_tree(entries, "proj")
        self.assertIn("proj/", text)
        self.assertIn("├── data/", text)
        self.assertIn("└── source/", text)
        self.assertIn("a.py", text)
        self.assertIn("pkg/", text)
        self.assertIn("b.py", text)
        self.assertIn("raw.bin", text)

    def test_profile_contains_environment_and_paths(self) -> None:
        text = profile.render_profile(
            project=Path("/local/proj"),
            host="linuxA40",
            remote_root="/data/work",
            remote_dir="/data/work/proj",
            conda_env="train-env",
            python="/opt/conda/envs/train-env/bin/python",
            entries=[("d", "source"), ("f", "source/train.py")],
            truncated=False,
            tree_depth=4,
            updated="2026-12-15T00:00:00+08:00",
        )
        self.assertIn("Conda environment: `train-env`", text)
        self.assertIn("Python: `/opt/conda/envs/train-env/bin/python`", text)
        self.assertIn("Remote project: `/data/work/proj`", text)
        self.assertIn("train.py", text)
        self.assertIn("Datasets: `/data/work/proj/data/`", text)

    def test_unrecorded_environment_is_explicit(self) -> None:
        text = profile.render_profile(
            project=Path("/local/proj"),
            host="gpu",
            remote_root="/work",
            remote_dir="/work/proj",
            conda_env="",
            python="",
            entries=[],
            truncated=False,
            tree_depth=2,
            updated="2026-12-15T00:00:00+08:00",
        )
        self.assertIn("Conda environment: *not recorded*", text)
        self.assertIn("(empty)", text)


class RefreshTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.project = self.base / "proj"
        self.remote_fake_root = self.base / "remote"
        self.project.mkdir()
        (self.project / ".rgpu").mkdir()
        (self.remote_fake_root / "proj" / "source").mkdir(parents=True)
        (self.remote_fake_root / "proj" / "source" / "train.py").write_text(
            "print(1)\n", encoding="utf-8"
        )
        (self.remote_fake_root / "proj" / "data").mkdir()
        (self.remote_fake_root / "proj" / "data" / "raw.bin").write_text(
            "raw\n", encoding="utf-8"
        )
        (self.project / ".rgpu" / "config.json").write_text(
            json.dumps(
                {
                    "host": "old-host",
                    "remote_root": "/old/root",
                    "conda_env": "old-env",
                }
            ),
            encoding="utf-8",
        )
        self.state_path = self.base / "state.json"
        self.env = mock.patch.dict(
            os.environ,
            {
                "RGPU_SSH_ARGV": json.dumps([sys.executable, str(FAKE_SSH)]),
                "RGPU_FAKE_ROOT": str(self.remote_fake_root),
                "RGPU_FAKE_STATE": str(self.state_path),
            },
        )
        self.env.start()

    def tearDown(self) -> None:
        self.env.stop()
        self.tmp.cleanup()

    def test_refresh_updates_config_and_profile(self) -> None:
        code = profile.main(
            [
                "--project",
                str(self.project),
                "--host",
                "fake",
                "--remote-root",
                "/rgpu-test",
                "--conda-env",
                "train-env",
                "--python",
                "/opt/conda/envs/train-env/bin/python",
                "--quiet",
            ]
        )
        self.assertEqual(code, 0)
        config = json.loads(
            (self.project / ".rgpu" / "config.json").read_text(encoding="utf-8")
        )
        self.assertEqual(config["host"], "old-host")
        self.assertEqual(config["remote_root"], "/old/root")
        self.assertEqual(config["conda_env"], "train-env")
        self.assertEqual(config["python"], "/opt/conda/envs/train-env/bin/python")
        text = (self.project / ".rgpu" / "server.md").read_text(encoding="utf-8")
        self.assertIn("Conda environment: `train-env`", text)
        self.assertIn("source/", text)
        self.assertIn("train.py", text)
        self.assertIn("data/", text)
        self.assertIn("raw.bin", text)

    def test_missing_remote_project_preserves_old_profile(self) -> None:
        output = self.project / ".rgpu" / "server.md"
        output.write_text("old profile\n", encoding="utf-8")
        with self.assertRaises(profile.ProfileError):
            profile.main(
                [
                    "--project",
                    str(self.project),
                    "--host",
                    "fake",
                    "--remote-root",
                    "/rgpu-test-missing",
                    "--output",
                    "missing.md",
                    "--quiet",
                ]
            )
        self.assertEqual(output.read_text(encoding="utf-8"), "old profile\n")


if __name__ == "__main__":
    unittest.main()
