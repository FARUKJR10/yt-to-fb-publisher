"""Self-restart for the Refresh button (v1.4.6) — no Qt, no engine.

When the work process hangs (stuck at "downloading..." etc.) the
owner presses Refresh instead of restarting the whole app by hand.
Refresh is a FULL app reboot: this module spawns a detached copy of
the app that waits for the old process to exit, then takes over.

The Facebook login is NEVER touched by any of this: the WebEngine
profile folder (``~/.config/yt-to-fb-publisher/`` on Linux,
``%APPDATA%\\yt-to-fb-publisher`` on Windows) is not deleted,
cleared or re-created anywhere in the restart path — the relaunched
app opens the same profile and still shows the Page as connected,
with no re-login needed. Scheduled parts survive because the caller
persists state.json BEFORE spawning the new instance, and the new
instance restores jobs on start exactly like a normal launch.

Double-instance guard: the new instance is started with
``--restart-from-pid <old pid>`` and, before creating its
QApplication (i.e. before touching the WebEngine profile, whose
Chromium lock a second live process would fight over), it waits for
that PID to disappear (``wait_for_pid_exit``). If the old process
somehow never exits, the new one proceeds after a bounded wait and
logs a warning instead of hanging forever.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

RESTART_FROM_PID_ARG = "--restart-from-pid"
# How long the new instance waits for the old process to die before
# starting anyway (the old process was asked to quit cleanly, so it
# is normally gone in well under a second).
RESTART_WAIT_TIMEOUT_S = 15.0


def parse_restart_pid(argv: list[str] | None = None) -> int | None:
    """The old PID from ``--restart-from-pid=N`` (or ``--restart-from-pid N``).

    Returns None when the flag is absent or malformed — a normal
    launch. Never raises on weird input.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    for i, arg in enumerate(args):
        if arg.startswith(RESTART_FROM_PID_ARG + "="):
            value = arg.split("=", 1)[1]
        elif arg == RESTART_FROM_PID_ARG and i + 1 < len(args):
            value = args[i + 1]
        else:
            continue
        try:
            pid = int(value)
        except (TypeError, ValueError):
            return None
        return pid if pid > 0 else None
    return None


def build_restart_command(pid: int | None = None) -> list[str]:
    """argv that relaunches this app with the restart flag.

    Frozen build (PyInstaller EXE): ``sys.executable`` IS the app, so
    it is relaunched bare. Source run: the same interpreter re-runs
    ``main.py`` next to this file. Extra arguments are NOT carried
    over — the app takes no user arguments besides the restart flag.
    """
    pid = os.getpid() if pid is None else pid
    arg = f"{RESTART_FROM_PID_ARG}={pid}"
    if getattr(sys, "frozen", False):
        return [sys.executable, arg]
    main_py = Path(__file__).resolve().parent / "main.py"
    return [sys.executable, str(main_py), arg]


def pid_alive(pid: int) -> bool:
    """True when a process with ``pid`` still exists (cross-platform)."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        try:
            out = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                capture_output=True,
                text=True,
                timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        for line in out.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1] == str(pid):
                return True
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def wait_for_pid_exit(
    pid: int, timeout_s: float = RESTART_WAIT_TIMEOUT_S, poll_s: float = 0.2
) -> bool:
    """Wait until ``pid`` disappears. True when it exited in time,
    False when the wait expired (caller proceeds anyway and logs)."""
    deadline = time.monotonic() + timeout_s
    while True:
        if not pid_alive(pid):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(min(poll_s, max(0.0, deadline - time.monotonic())))


def spawn_restart_instance(pid: int | None = None) -> subprocess.Popen:
    """Spawn a detached copy of the app that takes over after this
    process exits. The child waits for ``pid`` (default: this
    process) before starting, so the two instances never fight over
    state.json or the WebEngine profile lock.

    Detached: on POSIX a new session (no controlling terminal, no
    SIGHUP when the parent dies); on Windows DETACHED_PROCESS +
    a new process group (no console window, Ctrl-C proof). stdio
    goes to DEVNULL so the child never holds the parent's pipes.
    """
    cmd = build_restart_command(pid)
    kwargs: dict = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = (
            subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        )
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(cmd, **kwargs)
