#!/usr/bin/env python3
"""YT to FB Publisher-Faruk — entry point (Linux + Windows EXE).

Personal use only. Paste a YouTube link, the app downloads the video,
cuts it into 9:16 vertical parts (default 10 min each), and uploads
them to the one Facebook Page you selected, one per hour, fully
automatically. Login cookies are never deleted by auto-cleanup.

Run (Linux):  ./run.sh        (or: python3 main.py)
Run (Windows): double-click the EXE from the release zip.
"""

from __future__ import annotations

import os
import sys

from PySide6.QtWidgets import QApplication

from config import APP_NAME, IS_WINDOWS, ensure_dirs
from crashlog import init_crash_logging, log_event
from app_restart import parse_restart_pid, wait_for_pid_exit
from ui import MainWindow


def main(argv: list[str] | None = None) -> int:
    if IS_WINDOWS:
        # Same flags run.sh sets on Linux: the owner's i3 6th-gen
        # graphics + the frozen WebEngine are most stable without the
        # Chromium sandbox and GPU process. setdefault: a user-set
        # value is never overridden.
        os.environ.setdefault(
            "QTWEBENGINE_CHROMIUM_FLAGS", "--no-sandbox --disable-gpu"
        )
    # Crash logging FIRST: a silent crash (menu launch, no terminal)
    # must still leave a traceback + lifecycle log behind.
    init_crash_logging()
    # Refresh reboot (v1.4.6): the relaunched instance waits for the
    # old process to die BEFORE creating its QApplication — two live
    # processes must never fight over state.json or the WebEngine
    # profile lock (the Facebook login lives in that profile and is
    # never deleted or recreated). If the old process never exits,
    # start anyway after a bounded wait and say so in the log.
    old_pid = parse_restart_pid(list(argv) if argv is not None else None)
    if old_pid is not None:
        log_event(f"restart: waiting for old process {old_pid} to exit")
        if wait_for_pid_exit(old_pid):
            log_event(f"restart: old process {old_pid} exited — starting up")
        else:
            log_event(
                f"restart: WARNING old process {old_pid} still alive "
                "after wait — starting anyway"
            )
    ensure_dirs()
    app = QApplication(argv or sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName("FarukDreamshot")
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
