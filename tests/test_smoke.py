from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills" / "remote-gpu"
CLI = SKILL / "scripts" / "rgpu.py"


class SkillSmokeTest(unittest.TestCase):
    def test_skill_frontmatter(self) -> None:
        text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("---\n"))
        self.assertIn("\nname: remote-gpu\n", text)
        self.assertIn("\ndescription: ", text)

    def test_cli_help(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(CLI), "--help"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for command in (
            "host",
            "setup",
            "push",
            "job",
            "logs",
            "pull",
            "preflight",
            "manifest",
        ):
            self.assertIn(command, proc.stdout)

    def test_installer_dry_run(self) -> None:
        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "install.py"),
                "--project",
                str(ROOT),
                "--agent",
                "all",
                "--dry-run",
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("would install", proc.stdout)

    def test_no_private_host_data(self) -> None:
        import re

        private_ip = re.compile(
            r"\b(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01]))"
            r"\.\d{1,3}\.\d{1,3}\b"
        )
        for path in SKILL.rglob("*"):
            if not path.is_file() or path.suffix not in {".md", ".py", ".json"}:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            self.assertIsNone(
                private_ip.search(text), f"private IP found in {path}"
            )
            self.assertNotIn("BEGIN OPENSSH PRIVATE KEY", text, str(path))


if __name__ == "__main__":
    unittest.main()
