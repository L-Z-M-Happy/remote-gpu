from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path


def find_bash() -> str | None:
    """Return a usable bash, preferring Git Bash on Windows."""
    candidates: list[str] = []
    for name in ("bash", "bash.exe"):
        found = shutil.which(name)
        if found and found not in candidates:
            candidates.append(found)

    git = shutil.which("git")
    if git:
        try:
            exec_path = subprocess.run(
                [git, "--exec-path"],
                capture_output=True,
                text=True,
                timeout=10,
                check=True,
            ).stdout.strip()
            root = Path(exec_path)
            for parent in root.parents:
                candidate = parent / "bin" / "bash.exe"
                if candidate.is_file():
                    candidates.append(str(candidate))
                    break
        except Exception:
            pass

    if os.name == "nt":
        local = os.environ.get("LOCALAPPDATA")
        if local:
            candidates.append(
                str(Path(local) / "Programs" / "Git" / "bin" / "bash.exe")
            )
        candidates.append(r"C:\Program Files\Git\bin\bash.exe")

    for candidate in candidates:
        if not Path(candidate).is_file():
            continue
        if os.name == "nt" and "git" not in candidate.lower():
            continue
        return candidate
    return None
