import subprocess
import sys


def test_cli_help():
    result = subprocess.run(
        [sys.executable, "-m", "sandboxcoder.cli", "--help"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 0
    assert "worker" in result.stdout and "serve" in result.stdout
