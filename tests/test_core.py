from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills" / "remote-gpu"
sys.path.insert(0, str(SKILL / "scripts"))

import rgpu_core as core  # noqa: E402
import rgpu_sched as sched  # noqa: E402
import rgpu_sync as sync  # noqa: E402


class ConfigSafetyTest(unittest.TestCase):
    def test_project_cannot_inject_ssh_options(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / ".rgpu").mkdir()
            (project / ".rgpu" / "config.json").write_text(
                json.dumps(
                    {
                        "host": "gpu2",
                        "remote_root": "/data/work",
                        "ssh_args": ["-o", "ProxyCommand=calc.exe"],
                        "ssh_extra_args": ["-o", "LocalCommand=calc.exe"],
                    }
                ),
                encoding="utf-8",
            )
            global_data = {
                "hosts": {
                    "gpu2": {
                        "alias": "gpu2",
                        "ssh_mode": "alias",
                        "remote_root": "/data/work",
                    }
                },
                "default_host": "gpu2",
            }
            with mock.patch.object(
                core, "load_global_config", return_value=global_data
            ):
                config = core.load_config(project)
            command = " ".join(core.ssh_base(config))
            self.assertNotIn("calc.exe", command)
            self.assertEqual(core.ssh_dest(config), "gpu2")

    def test_tar_excludes_are_not_rooted_unless_requested(self) -> None:
        values = core.tar_excludes(["data/", ".env", "/rootonly", "*.pem"])
        self.assertIn("data", values)
        self.assertIn(".env", values)
        self.assertIn("./rootonly", values)
        self.assertIn("*.pem", values)


class SchedulerTest(unittest.TestCase):
    def config(self) -> dict:
        return {
            "host": "gpu2",
            "host_entry": {"alias": "gpu2", "ssh_mode": "alias"},
            "remote_root": "/data/work",
            "remote_dir": "/data/work/proj",
            "project_name": "proj",
            "env_setup": "",
            "ssh_args": list(core.DEFAULT_SSH_ARGS),
        }

    def test_tmux_target_is_exact(self) -> None:
        self.assertEqual(sched.tmux_target("exp"), "=exp")

    def test_wrapper_has_marker_and_timeout(self) -> None:
        wrapper, log, text = sched.build_wrapper(
            self.config(),
            "exp1",
            "python train.py",
            None,
            "0",
            max_hours=1.5,
            env_setup="source /opt/conda/etc/profile.d/conda.sh",
        )
        self.assertTrue(wrapper.endswith("/.rgpu/jobs/exp1.sh"))
        self.assertTrue(log.endswith("/logs/exp1.log"))
        self.assertIn("cd /data/work/proj/source", text)
        self.assertIn("export CUDA_VISIBLE_DEVICES=0", text)
        self.assertIn("timeout --signal=INT", text)
        self.assertIn("__RGP_EXIT__", text)
        self.assertIn("source /opt/conda/etc/profile.d/conda.sh", text)


class TransportTest(unittest.TestCase):
    def test_rsync_remote_shell_has_no_destination(self) -> None:
        config = {
            "host": "gpu2",
            "host_entry": {"alias": "gpu2", "ssh_mode": "alias"},
            "ssh_args": list(core.DEFAULT_SSH_ARGS),
        }
        value = sync._ssh_e(config)
        self.assertNotIn("gpu2", value)
        self.assertEqual(sync._ssh_target(config), "gpu2")

    def test_manifest_comparison(self) -> None:
        remote = {
            "files": {
                "a.txt": {"size": 1, "sha256": "x"},
                "b.txt": {"size": 2, "sha256": "y"},
            }
        }
        local = {
            "files": {
                "a.txt": {"size": 1, "sha256": "x"},
                "b.txt": {"size": 2, "sha256": "z"},
                "c.txt": {"size": 3, "sha256": "q"},
            }
        }
        result = sync.compare_manifests(remote, local)
        self.assertFalse(result["match"])
        self.assertIn("b.txt", result["mismatched"])
        self.assertIn("c.txt", result["extra"])


if __name__ == "__main__":
    unittest.main()
