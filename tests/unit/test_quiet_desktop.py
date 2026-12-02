"""The quiet launcher returns the command's status and passes its output through."""

import subprocess
import sys

from eedesigncore import quiet_desktop
from eedesigncore.process import NO_WINDOW


def test_exit_status_is_returned():
    assert quiet_desktop.run([sys.executable, "-c", "raise SystemExit(3)"]) == 3


def test_output_reaches_the_caller_streams():
    command = [
        sys.executable,
        "-m",
        "eedesigncore.quiet_desktop",
        "--",
        sys.executable,
        "-c",
        "print('through')",
    ]
    result = subprocess.run(
        command, capture_output=True, text=True, check=False, creationflags=NO_WINDOW
    )
    assert result.returncode == 0
    assert "through" in result.stdout


def test_usage_without_a_command():
    assert quiet_desktop.main([]) == 2
