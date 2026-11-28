#!/usr/bin/env python3
"""YT to FB Publisher-Faruk — Linux v1 entry point.

Personal use only. Paste a YouTube link, the app downloads the video,
cuts it into 9:16 vertical parts (default 10 min each), and uploads
them to the one Facebook Page you selected, one per hour, fully
automatically. Login cookies are never deleted by auto-cleanup.

Run:  ./run.sh        (or: python3 main.py)
"""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from config import APP_NAME, ensure_dirs
from crashlog import init_crash_logging
from ui import MainWindow


def main(argv: list[str] | None = None) -> int:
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
