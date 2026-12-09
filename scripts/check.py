"""Run the core tests and verify both browser extension packages."""
import os
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]


def main():
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(ROOT / "backend"), env.get("PYTHONPATH"))))
    env["PYTHON"] = sys.executable
    for cmd in (
        [sys.executable, "-m", "unittest", "discover", "-s", "backend/tests", "-v"],
        ["node", "extension/test_frontend.mjs"],
        ["node", "extension/build.mjs"],
    ):
        subprocess.run(cmd, cwd=ROOT, env=env, check=True)
    for target in ("firefox", "chromium"):
        manifest = ROOT / "extension" / f"manifest.{target}.json"
        with ZipFile(ROOT / "dist" / f"gemini-connect-{target}.zip") as package:
            if package.testzip() or package.read("manifest.json") != manifest.read_bytes():
                raise ValueError(f"Invalid {target} extension package")
    print("[check] Backend, frontend and both extension ZIPs passed.")


if __name__ == "__main__":
    main()
