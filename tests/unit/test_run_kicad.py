"""run_kicad: a KiCad program started from a job with no standard handles writes its text
back, and a message box it shows never reaches a screen; its text is in the output.

The parent here is pythonw, as a job started from inside KiCad.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from eedesigncore.process import NO_WINDOW, run_kicad

CHILD = (
    "import sys, ctypes; "
    "print('stdin bytes', len(sys.stdin.read())); "
    "print('out line'); print('err line', file=sys.stderr); "
    "sys.stdout.flush(); sys.stderr.flush(); "
    "(sys.platform == 'win32' and ctypes.windll.user32.MessageBoxW("
    "0, 'ambiguous designator test', 'Message', 0)); sys.exit(3)"
)

PARENT = """
import json, sys
# As a pythonw job sees it: no standard streams.
sys.stdin = sys.stdout = sys.stderr = None
from eedesigncore.process import run_kicad
result = run_kicad([sys.argv[2], '-c', sys.argv[3]], timeout=120)
open(sys.argv[1], 'w', encoding='utf-8').write(
    json.dumps(dict(code=result.returncode, out=result.stdout, err=result.stderr,
                    stdin=str(sys.stdin))))
"""


def test_text_and_exit_code_come_back() -> None:
    result = run_kicad([sys.executable, "-c",
                        "import sys; print('hello'); print('warn', file=sys.stderr); sys.exit(2)"])
    assert result.returncode == 2
    assert "hello" in result.stdout and "warn" not in result.stdout
    assert "warn" in result.stderr


def test_check_raises_with_the_text() -> None:
    with pytest.raises(subprocess.CalledProcessError) as failure:
        run_kicad([sys.executable, "-c", "print('why'); raise SystemExit(4)"], check=True)
    assert "why" in failure.value.stdout


@pytest.mark.skipif(sys.platform != "win32", reason="pythonw and message boxes are Windows")
def test_parent_without_handles_and_a_message_box(tmp_path: Path) -> None:
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    if not pythonw.is_file():
        pytest.skip("No pythonw.exe beside this Python.")
    script = tmp_path / "parent.py"
    script.write_text(PARENT, encoding="utf-8")
    report = tmp_path / "report.json"
    source = str(Path(__file__).resolve().parents[2] / "src")
    environment = dict(__import__("os").environ, PYTHONPATH=source)
    subprocess.run(
        [str(pythonw), str(script), str(report), sys.executable, CHILD],
        env=environment,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=NO_WINDOW,
        timeout=180,
        check=True,
    )
    result = json.loads(report.read_text(encoding="utf-8"))
    assert result["stdin"] == "None"  # the parent has no standard streams
    assert result["code"] == 3  # the child ended by itself after its box was closed
    assert "stdin bytes 0" in result["out"]  # standard input is NUL
    assert "out line" in result["out"] and "err line" not in result["out"]
    assert "err line" in result["err"]
    assert "KiCad message box closed: ambiguous designator test" in result["err"]


def test_parallel_runs_keep_their_own_logs() -> None:
    """Exports started at the same time from several threads (as the manufacturing pool
    does) each get their own private desktop and pass only their own handles, so each
    box is closed and each log folder is removed when its run ends."""
    from concurrent.futures import ThreadPoolExecutor

    def one(index: int) -> str:
        code = (
            f"import sys, time, ctypes; time.sleep({0.2 + index * 0.3}); print('run', {index}); "
            "sys.stdout.flush(); (sys.platform == 'win32' and ctypes.windll.user32.MessageBoxW("
            f"0, 'box {index}', 'Message', 0))"
        )
        result = run_kicad([sys.executable, "-c", code])
        return result.stdout + result.stderr

    with ThreadPoolExecutor(4) as pool:
        outputs = list(pool.map(one, range(6)))
    assert [f"run {index}" in text for index, text in enumerate(outputs)] == [True] * 6
    if sys.platform == "win32":
        assert [f"closed: box {index}" in text for index, text in enumerate(outputs)] == [True] * 6
