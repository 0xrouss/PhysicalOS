"""Install the pinned Seeed DM SDK used by the kinematic arm simulator, outside the checkout."""

import argparse
from pathlib import Path
import shutil
import subprocess

REPOSITORY = "https://github.com/Seeed-Projects/reBotArm_control_py"
COMMIT = "131dcf2c252802be54903e3f14c3222e16ce4125"
PACKAGES = ("pin==4.1.0", "motorbridge==0.6.1", "meshcat==0.3.2", "PyYAML")
HOME = Path.home() / ".cache" / "physical-os"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, default=HOME, help=f"Install location (default {HOME})")
    args = parser.parse_args()
    root, venv = args.dir / "reBotArm_control_py", args.dir / "rebot-sdk-venv"
    if shutil.which("uv") is None:
        parser.exit(1, "Install uv first: https://docs.astral.sh/uv/\n")
    args.dir.mkdir(parents=True, exist_ok=True)
    if not root.is_dir():
        subprocess.run(["git", "clone", "--quiet", REPOSITORY, str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "fetch", "--quiet", "origin", COMMIT], check=False)
    subprocess.run(["git", "-C", str(root), "checkout", "--quiet", COMMIT], check=True)
    python = venv / "bin" / "python"
    if not python.is_file():
        subprocess.run(["uv", "venv", "--quiet", "--no-project", "--python", "3.11", str(venv)], check=True)
    subprocess.run(["uv", "pip", "install", "--quiet", "--python", str(python), *PACKAGES], check=True)
    print(f"REBOT_SDK_ROOT={root}\nREBOT_SDK_PYTHON={python}")


if __name__ == "__main__":
    main()
