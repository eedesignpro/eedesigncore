"""Process starts that open no window on the user's screen.

No process start opens a window, not even for a test. On
Windows, a child started from a process with no console (pythonw.exe, or a Python whose
python.exe starts KiCad's pythonw.exe) gets a new, visible console window unless it is
started with ``CREATE_NO_WINDOW``. Without it, one test run gave dozens of windows.
Every process start in eedesigncore, its tests and its scripts passes
``creationflags=NO_WINDOW``. On other systems the value is 0 and changes nothing.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

NO_WINDOW: int = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def windowless_python() -> str:
    """The Python to start worker processes with: pythonw.exe beside this interpreter on
    Windows (a worker then opens no console window), else this interpreter."""
    executable = Path(sys.executable)
    if sys.platform == "win32" and executable.name.lower() == "python.exe":
        candidate = executable.with_name("pythonw.exe")
        if candidate.is_file():
            return str(candidate)
    return str(executable)


# Start-time protection, one copy for every tool that imports this package.
_DETACHED_PROCESS = 0x00000008
_CREATE_NEW_CONSOLE = 0x00000010
_CREATE_NO_WINDOW = 0x08000000

_installed = False


def quiet_flags(flags: int) -> int:
    """The creation flags with CREATE_NO_WINDOW, unless a console was asked for."""
    if flags & (_DETACHED_PROCESS | _CREATE_NEW_CONSOLE):
        return flags
    return flags | _CREATE_NO_WINDOW


def install() -> None:
    """Give every process this interpreter starts on Windows no console window.

    When this process has no console at all (pythonw.exe, or a plugin
    inside KiCad), every process it starts (subprocess, multiprocessing and process pool
    workers) takes CREATE_NO_WINDOW, unless the caller asked for a console of its own. A
    process with a console, visible or hidden, passes its console on, so its children open
    no window and keep their output. Once only; Windows only. eedesigncore calls it when
    it is imported; other tools call it at import too.
    """
    global _installed
    if _installed or sys.platform != "win32":
        return
    import _winapi
    import ctypes

    original = _winapi.CreateProcess
    kernel = ctypes.WinDLL("kernel32")

    def create_process(*args: Any) -> Any:
        values = list(args)
        if not kernel.GetConsoleCP():  # No console to pass on: a child would open a window.
            values[5] = quiet_flags(int(values[5]))
        return original(*values)

    _winapi.CreateProcess = create_process
    _installed = True


def run_kicad(
    command: list[str],
    *,
    cwd: str | Path | None = None,
    env: dict[str, str] | None = None,
    timeout: float | None = None,
    check: bool = False,
    echo: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Run a KiCad command-line program (kicad-cli) so that no KiCad window reaches a screen.

    A KiCad message box must never block a screen. kicad-cli shows each KiCad warning
    as a modal box whatever its output streams are (measured November 11, 2026, see
    ``quiet_desktop``). So the program always gets valid standard handles (input from NUL,
    output and errors to two logs) and, on Windows, runs on a private desktop where each
    box is closed and its text written to the error log. The texts come back in ``stdout``
    and ``stderr``; with *echo* they are also printed, so a task log keeps the warnings.
    Every kicad-cli start of this package goes through this function.
    """
    import tempfile

    from eedesigncore import quiet_desktop

    with tempfile.TemporaryDirectory(prefix="kicad-cli-") as folder:
        out, err = Path(folder) / "stdout.log", Path(folder) / "stderr.log"
        code = quiet_desktop.run(
            [str(part) for part in command],
            cwd=None if cwd is None else str(cwd),
            log=out,
            error_log=err,
            env=env,
            timeout=timeout,
        )
        stdout, stderr = (
            path.read_bytes().decode("utf-8", "replace") if path.is_file() else ""
            for path in (out, err)
        )
    if echo and sys.stdout is not None:
        for text in (stdout, stderr):
            if text:
                sys.stdout.write(text if text.endswith("\n") else text + "\n")
        sys.stdout.flush()
    if check and code:
        raise subprocess.CalledProcessError(code, list(command), output=stdout, stderr=stderr)
    return subprocess.CompletedProcess(list(command), code, stdout=stdout, stderr=stderr)
