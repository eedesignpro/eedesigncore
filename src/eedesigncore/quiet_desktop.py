"""Run a command tree where no window it opens can reach the user's screen.

On Windows, kicad-cli shows each KiCad warning as a modal box titled "Message",
whatever its output streams are (measured November 11, 2026, KiCad 10.0.8: seven
boxes for one ODB++ export of a rigid-flex test board). The box blocks the export until a
person clicks OK.

Windows gives a child process the desktop of its parent. This module starts the
command on a private desktop, so the command and every process it starts, kicad-cli
among them, open their windows there. A watcher closes each box and writes its text
to standard error as a warning line. The command's exit status is returned.

Use: ``python -m eedesigncore.quiet_desktop -- <command> [arguments...]``.
On other systems the command runs as it is.
"""

from __future__ import annotations

import contextlib
import itertools
import os
import subprocess
import sys
import threading
import time
from collections.abc import Sequence
from typing import Any

from eedesigncore.process import NO_WINDOW

_DIALOG_CLASS = "#32770"
_WM_CLOSE = 0x0010
_POLL_SECONDS = 0.2
_DESKTOP_NUMBERS = itertools.count()
_TEXT_WAIT_SECONDS = 1.0


def run(
    command: Sequence[str],
    *,
    cwd: str | None = None,
    log: str | os.PathLike[str] | None = None,
    env: dict[str, str] | None = None,
    timeout: float | None = None,
    error_log: str | os.PathLike[str] | None = None,
) -> int:
    """Run *command* and return its exit status; on Windows, on a private desktop.

    The command never gets a console window. Its standard input is NUL, never this
    process's (a pythonw job has none). With *log*, its standard output and standard
    error go to that file, and so does the text of each KiCad box closed on the private
    desktop. With *error_log* too, standard error and the box texts go there instead.
    *env* replaces the environment; *timeout* (seconds) stops the command and raises
    subprocess.TimeoutExpired.
    """
    with contextlib.ExitStack() as stack:
        out = stack.enter_context(open(log, "ab")) if log is not None else None
        err = stack.enter_context(open(error_log, "ab")) if error_log is not None else out
        if os.name != "nt":
            return subprocess.run(
                list(command),
                cwd=cwd,
                check=False,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=err,
                creationflags=NO_WINDOW,
                env=env,
                timeout=timeout,
            ).returncode
        return _run_windows(list(command), cwd, out, env, timeout, err)


def _run_windows(
    command: list[str],
    cwd: str | None,
    log: Any,
    env: dict[str, str] | None = None,
    timeout: float | None = None,
    error_log: Any = None,
) -> int:
    import ctypes
    import ctypes.wintypes as w

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.CreateDesktopW.restype = w.HANDLE
    user.CreateDesktopW.argtypes = [
        w.LPCWSTR,
        w.LPCWSTR,
        ctypes.c_void_p,
        w.DWORD,
        w.DWORD,
        ctypes.c_void_p,
    ]
    # One desktop for each call. Calls from several threads that shared one name met a
    # desktop another call was closing, and CreateDesktopW refused with access denied
    # (measured November 24, 2026, panel Gerber and ODB++ exports in parallel).
    name = f"eedesigncore_quiet_{os.getpid()}_{next(_DESKTOP_NUMBERS)}"
    desktop = user.CreateDesktopW(name, None, None, 0, 0x10000000, None)
    # The desktop is made in this process's window station: winsta0 for a person, another
    # station under a service such as a CI runner. The command must name that station.
    user.GetProcessWindowStation.restype = w.HANDLE
    user.GetUserObjectInformationW.argtypes = [
        w.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        w.DWORD,
        ctypes.POINTER(w.DWORD),
    ]
    station_buffer = ctypes.create_unicode_buffer(256)
    if not user.GetUserObjectInformationW(
        user.GetProcessWindowStation(),
        2,  # UOI_NAME
        station_buffer,
        ctypes.sizeof(station_buffer),
        ctypes.byref(w.DWORD()),
    ):
        station_buffer.value = "winsta0"
    if not desktop:
        # Never on the user's desktop: a KiCad box there blocks the person until a click.
        raise OSError(
            ctypes.get_last_error(),
            "No private desktop could be made, so the KiCad command is not run "
            "(its message boxes would block the screen): " + subprocess.list2cmdline(command),
        )

    class StartupInfo(ctypes.Structure):
        _fields_ = [
            ("cb", w.DWORD),
            ("lpReserved", w.LPWSTR),
            ("lpDesktop", w.LPWSTR),
            ("lpTitle", w.LPWSTR),
            ("dwX", w.DWORD),
            ("dwY", w.DWORD),
            ("dwXSize", w.DWORD),
            ("dwYSize", w.DWORD),
            ("dwXCountChars", w.DWORD),
            ("dwYCountChars", w.DWORD),
            ("dwFillAttribute", w.DWORD),
            ("dwFlags", w.DWORD),
            ("wShowWindow", w.WORD),
            ("cbReserved2", w.WORD),
            ("lpReserved2", ctypes.c_void_p),
            ("hStdInput", w.HANDLE),
            ("hStdOutput", w.HANDLE),
            ("hStdError", w.HANDLE),
        ]

    class ProcessInfo(ctypes.Structure):
        _fields_ = [
            ("hProcess", w.HANDLE),
            ("hThread", w.HANDLE),
            ("dwProcessId", w.DWORD),
            ("dwThreadId", w.DWORD),
        ]

    info = StartupInfo()
    info.cb = ctypes.sizeof(StartupInfo)
    info.lpDesktop = station_buffer.value + "\\" + name
    info.dwFlags = 0x100  # STARTF_USESTDHANDLES: keep this process's streams
    import msvcrt

    kernel.GetStdHandle.restype = w.HANDLE
    # Standard input from NUL, never this process's: a pythonw job has no valid handles.
    null_input = open(os.devnull, "rb")  # noqa: SIM115 - closed below
    null_handle = msvcrt.get_osfhandle(null_input.fileno())
    kernel.SetHandleInformation(w.HANDLE(null_handle), 1, 1)  # inheritable
    info.hStdInput = null_handle
    info.hStdOutput = kernel.GetStdHandle(-11)
    info.hStdError = kernel.GetStdHandle(-12)
    if log is not None:
        log_handle = msvcrt.get_osfhandle(log.fileno())
        kernel.SetHandleInformation(w.HANDLE(log_handle), 1, 1)  # inheritable
        info.hStdOutput = log_handle
        info.hStdError = log_handle
    if error_log is None:
        error_log = log
    elif error_log is not log:
        error_handle = msvcrt.get_osfhandle(error_log.fileno())
        kernel.SetHandleInformation(w.HANDLE(error_handle), 1, 1)  # inheritable
        info.hStdError = error_handle
    # Only these handles pass to the command. Without the list, a command started at the
    # same time from another thread also gets this run's log handles, and the log folder
    # of the run that ends first cannot be removed (measured November 24, 2026: four
    # parallel ODB++ and Gerber exports, WinError 32 on stderr.log).
    inherit = []
    for handle in (info.hStdInput, info.hStdOutput, info.hStdError):
        if handle and handle != w.HANDLE(-1).value and handle not in inherit:
            kernel.SetHandleInformation(w.HANDLE(handle), 1, 1)  # inheritable
            inherit.append(handle)
    handle_array = (w.HANDLE * len(inherit))(*inherit)
    size = ctypes.c_size_t()
    kernel.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
    attributes = ctypes.create_string_buffer(size.value)
    if not kernel.InitializeProcThreadAttributeList(attributes, 1, 0, ctypes.byref(size)):
        null_input.close()
        user.CloseDesktop(desktop)
        raise OSError(ctypes.get_last_error(), "Could not prepare the handle list.")
    kernel.UpdateProcThreadAttribute.argtypes = [
        ctypes.c_void_p,
        w.DWORD,
        ctypes.c_size_t,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    if not kernel.UpdateProcThreadAttribute(
        attributes,
        0,
        0x00020002,  # PROC_THREAD_ATTRIBUTE_HANDLE_LIST
        handle_array,
        ctypes.sizeof(handle_array),
        None,
        None,
    ):
        kernel.DeleteProcThreadAttributeList(attributes)
        null_input.close()
        user.CloseDesktop(desktop)
        raise OSError(ctypes.get_last_error(), "Could not set the handle list.")

    class StartupInfoEx(ctypes.Structure):
        _fields_ = [("StartupInfo", StartupInfo), ("lpAttributeList", ctypes.c_void_p)]

    extended = StartupInfoEx()
    extended.StartupInfo = info
    extended.StartupInfo.cb = ctypes.sizeof(StartupInfoEx)
    extended.lpAttributeList = ctypes.cast(attributes, ctypes.c_void_p)
    environment = None
    flags = NO_WINDOW | 0x00080000  # no console window; EXTENDED_STARTUPINFO_PRESENT
    if env is not None:
        block = "".join(f"{key}={value}\0" for key, value in env.items()) + "\0"
        environment = ctypes.create_unicode_buffer(block, len(block))
        flags |= 0x00000400  # CREATE_UNICODE_ENVIRONMENT
    process = ProcessInfo()
    line = subprocess.list2cmdline(command)
    started = kernel.CreateProcessW(
        None,
        ctypes.create_unicode_buffer(line),
        None,
        None,
        True,
        flags,
        environment,
        cwd,
        ctypes.byref(extended),
        ctypes.byref(process),
    )
    kernel.DeleteProcThreadAttributeList(attributes)
    if not started:
        null_input.close()
        user.CloseDesktop(desktop)
        raise OSError(ctypes.get_last_error(), f"Could not start: {line}")

    done = threading.Event()
    enum_proc = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)

    def text_of(window: int) -> str:
        parts: list[str] = []

        def child(handle: int, _: int) -> bool:
            buffer = ctypes.create_unicode_buffer(1024)
            user.GetWindowTextW(handle, buffer, 1024)
            if buffer.value and buffer.value not in ("OK", "&OK"):
                parts.append(buffer.value)
            return True

        user.EnumChildWindows(window, enum_proc(child), 0)
        return " ".join(parts).strip()

    def close_boxes() -> None:
        closed: set[int] = set()
        first_seen: dict[int, float] = {}
        boxes: list[int] = []

        def visit(handle: int, _: int) -> bool:
            name_buffer = ctypes.create_unicode_buffer(64)
            user.GetClassNameW(handle, name_buffer, 64)
            if name_buffer.value == _DIALOG_CLASS:
                boxes.append(handle)
            return True

        visitor = enum_proc(visit)
        while True:
            boxes.clear()
            user.EnumDesktopWindows(desktop, visitor, 0)
            for box in boxes:
                if box not in closed:
                    text = text_of(box)
                    # A box found before its text control exists has no text yet: wait for
                    # the text, up to about 1 second, before closing (measured November 24,
                    # 2026: 3 of 30 parallel boxes logged "(no text)").
                    seen = first_seen.setdefault(box, time.monotonic())
                    if not text and time.monotonic() - seen < _TEXT_WAIT_SECONDS:
                        continue
                    line = "Warning: KiCad message box closed: " + (text or "(no text)")
                    if error_log is None and sys.stderr is not None:
                        print(line, file=sys.stderr, flush=True)
                    if error_log is not None:
                        # The run record keeps the warning as text, also in a pythonw job.
                        error_log.write((line + "\n").encode("utf-8"))
                        error_log.flush()
                    closed.add(box)
                user.PostMessageW(box, _WM_CLOSE, 0, 0)
            if done.is_set():
                return
            time.sleep(_POLL_SECONDS)

    watcher = threading.Thread(target=close_boxes, daemon=True)
    watcher.start()
    try:
        wait = 0xFFFFFFFF if timeout is None else max(0, int(timeout * 1000))
        if kernel.WaitForSingleObject(process.hProcess, wait) == 0x00000102:  # WAIT_TIMEOUT
            kernel.TerminateProcess(process.hProcess, 1)
            kernel.WaitForSingleObject(process.hProcess, 5000)
            raise subprocess.TimeoutExpired(command, timeout)
        code = w.DWORD()
        kernel.GetExitCodeProcess(process.hProcess, ctypes.byref(code))
        return int(code.value)
    finally:
        done.set()
        watcher.join(timeout=2)
        kernel.CloseHandle(process.hProcess)
        kernel.CloseHandle(process.hThread)
        null_input.close()
        user.CloseDesktop(desktop)


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments[:1] == ["--"]:
        arguments = arguments[1:]
    if not arguments:
        print("Usage: python -m eedesigncore.quiet_desktop -- <command> [arguments...]")
        return 2
    return run(arguments)


if __name__ == "__main__":
    raise SystemExit(main())
