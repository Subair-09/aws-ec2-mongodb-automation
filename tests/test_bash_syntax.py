"""
Tests the bash syntax of install_mongodb.sh using bash -n if bash is available.
"""

import shutil
import subprocess
from pathlib import Path
import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = PROJECT_ROOT / "scripts" / "install_mongodb.sh"


def test_install_mongodb_script_exists():
    """Verifies that install_mongodb.sh exists and is non-empty."""
    assert SCRIPT_PATH.exists()
    assert SCRIPT_PATH.stat().st_size > 0


def test_install_mongodb_bash_syntax():
    """Verifies bash syntax if bash is available in system PATH."""
    bash_bin = shutil.which("bash")
    if not bash_bin:
        pytest.skip("bash executable not found in PATH")

    # On Windows with WSL/Git-bash, resolve path
    str_path = str(SCRIPT_PATH).replace("\\", "/")
    if ":" in str_path:
        drive, rest = str_path.split(":", 1)
        wsl_path = f"/mnt/{drive.lower()}{rest}"
    else:
        wsl_path = str_path

    # Try standard path first, then wsl path
    result = subprocess.run([bash_bin, "-n", str(SCRIPT_PATH)], capture_output=True, text=True)
    if result.returncode != 0 and "No such file" in result.stderr:
        result = subprocess.run([bash_bin, "-n", wsl_path], capture_output=True, text=True)

    assert result.returncode == 0, f"Bash syntax check failed: {result.stderr}"
