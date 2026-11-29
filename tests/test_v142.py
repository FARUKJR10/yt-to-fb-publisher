"""v1.4.2 — drain ffmpeg's stderr while reading stdout (cut deadlock).

v1.4.0/1.4.1: ``run_ffmpeg_with_progress`` read ffmpeg's stdout
line-by-line for ``-progress pipe:1`` but never read stderr (a PIPE)
until ``communicate()`` in the ``finally`` — after the stdout loop.
If ffmpeg flooded stderr during a long encode, the OS pipe buffer
filled, ffmpeg blocked writing stderr, encoding stalled, stdout
stopped, and ``readline()`` blocked forever. The owner saw exactly
this on v1.4.0 (LUT=None, job b15138c4): Part 1 sat at "Cutting 0%"
for 10 minutes. Proven here with a fake child that writes 200 KB to
stderr (> the 64 KB pipe buffer) before any stdout progress: the old
code hung past a 15 s timeout with zero callbacks; the fixed code
completes in under a second with all callbacks firing.
"""

import sys
import threading
from pathlib import Path

from ffmpeg_cmd import run_ffmpeg_with_progress

FLOOD = 200_000  # bytes of stderr — well over the 64 KB pipe buffer


def _write_flooder(tmp_path, exit_code=0, progress_ms=(1_000_000, 2_000_000,
                                                       3_000_000, 4_000_000,
                                                       5_000_000)):
    """A fake ffmpeg: floods stderr, drips out_time_ms to stdout,
    then exits with ``exit_code``. Unbuffered (-u) so the writes hit
    the pipes immediately, like ffmpeg's own output."""
    child = tmp_path / "flooder.py"
    child.write_text(
        "import sys, time\n"
        f"sys.stderr.write('W' * {FLOOD} + '\\n')\n"
        "sys.stderr.flush()\n"
        + "".join(
            f"sys.stdout.write('out_time_ms={ms}\\n');"
            "sys.stdout.flush(); time.sleep(0.05)\n"
            for ms in progress_ms
        )
        + f"sys.exit({exit_code})\n"
    )
    return child


def _run_guarded(cmd, total_s, callbacks):
    """Run ``run_ffmpeg_with_progress`` in a daemon thread so a
    regression (hang) fails this test instead of hanging the suite.
    Returns the result, or raises AssertionError on timeout."""
    box: dict = {}

    def _target():
        box["res"] = run_ffmpeg_with_progress(cmd, total_s, callbacks.append)

    t = threading.Thread(target=_target, daemon=True)
    t.start()
    t.join(timeout=20)
    assert not t.is_alive(), (
        "run_ffmpeg_with_progress hung: stderr was not drained while "
        "reading stdout (the v1.4.2 deadlock)"
    )
    return box["res"]


def test_stderr_flood_does_not_deadlock(tmp_path):
    # The owner's exact symptom, replayed: 200 KB of stderr before
    # any stdout progress. Must complete, fire every callback, and
    # return the flooded stderr in full.
    child = _write_flooder(tmp_path)
    seen: list[int] = []
    res = _run_guarded(
        [sys.executable, "-u", str(child), "fake_out.mp4"], 5.0, seen
    )
    assert res.returncode == 0
    assert seen == [20, 40, 60, 80, 100]
    assert res.stderr.startswith("W" * FLOOD)
    assert len(res.stderr) == FLOOD + 1


def test_stderr_flood_failure_path_keeps_stderr(tmp_path):
    # A cut that fails AFTER flooding stderr must still report its
    # error: non-zero returncode AND the full flooded stderr.
    child = _write_flooder(tmp_path, exit_code=3,
                           progress_ms=(1_000_000, 2_000_000, 3_000_000))
    seen: list[int] = []
    res = _run_guarded(
        [sys.executable, "-u", str(child), "fake_out.mp4"], 5.0, seen
    )
    assert res.returncode == 3
    assert seen == [20, 40, 60]  # no cb(100): that rule is success-only
    assert res.stderr.startswith("W" * FLOOD)
    assert len(res.stderr) == FLOOD + 1


def test_progress_without_flood_still_works(tmp_path):
    # Happy path, no stderr flood: callbacks fire, returncode 0,
    # empty stderr — and the success-only cb(100) rule still holds
    # when the last progress line stops short of 100%.
    child = tmp_path / "quiet.py"
    child.write_text(
        "import sys, time\n"
        "sys.stdout.write('out_time_ms=1000000\\n'); sys.stdout.flush()\n"
        "sys.stdout.write('out_time_ms=2000000\\n'); sys.stdout.flush()\n"
        "time.sleep(0.05)\n"
    )
    seen: list[int] = []
    res = _run_guarded(
        [sys.executable, "-u", str(child), "fake_out.mp4"], 5.0, seen
    )
    assert res.returncode == 0
    assert seen == [20, 40, 100]  # 100 comes from the end-of-run rule
    assert res.stderr == ""
