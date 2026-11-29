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
from crashlog import init_crash_logging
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
    ensure_dirs()
    app = QApplication(argv or sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName("FarukDreamshot")
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
