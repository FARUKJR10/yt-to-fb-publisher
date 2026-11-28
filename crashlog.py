"""Crash + lifecycle logging — makes a silent crash diagnosable.

Faruk launches from the applications menu (Terminal=false), so a crash
leaves no visible output anywhere. Everything lands in one file instead:

* ``app.log`` under the app config dir (``~/.config/yt-to-fb-publisher/``):
  timestamped lifecycle lines (startup, paste, start, worker stages)
  plus tracebacks from uncaught exceptions (GUI thread and worker
  threads) and faulthandler dumps on native crashes (SIGSEGV/SIGABRT).

The UI shows this path in the report tab and the status bar, and the
desktop launcher prints it and waits for Enter when the app exits
non-zero — so the owner can always find it after a crash.
"""

from __future__ import annotations

import faulthandler
import sys
import threading
import traceback
from datetime import datetime
from pathlib import Path

from config import CONFIG_DIR

LOG_NAME = "app.log"
_MAX_LOG_BYTES = 2 * 1024 * 1024

_lock = threading.Lock()
_log_path: Path | None = None
_fault_file = None
_installed = False


def crash_log_path(log_dir: str | Path | None = None) -> Path:
    """Full path of the log file (default: the app config dir)."""
    base = Path(log_dir) if log_dir else CONFIG_DIR
    return base / LOG_NAME


def log_event(msg: str, log_dir: str | Path | None = None) -> None:
    """Append one timestamped lifecycle line to the log file."""
    path = _log_path if _log_path is not None else crash_log_path(log_dir)
    line = f"{datetime.now().isoformat(timespec='seconds')} {msg}\n"
    try:
        with _lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(line)
    except OSError:
        pass  # logging must never crash the app


def _write_traceback(header: str, exc_info, log_dir: str | Path | None = None) -> None:
    path = _log_path if _log_path is not None else crash_log_path(log_dir)
    try:
        with _lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(
                    f"{datetime.now().isoformat(timespec='seconds')} {header}\n"
                )
                traceback.print_exception(*exc_info, file=fh)
    except OSError:
        pass


def _excepthook(exc_type, exc_value, exc_tb):
    _write_traceback("UNCAUGHT EXCEPTION:", (exc_type, exc_value, exc_tb))
    # Also keep the default behaviour (stderr) when a terminal exists.
    sys.__excepthook__(exc_type, exc_value, exc_tb)


def _thread_excepthook(args: threading.ExceptHookArgs):
    _write_traceback(
        f"UNCAUGHT EXCEPTION in thread {args.thread!r}:",
        (args.exc_type, args.exc_value, args.exc_traceback),
    )


def init_crash_logging(log_dir: str | Path | None = None) -> Path:
    """Install hooks + faulthandler; returns the log path.

    Safe to call more than once. Rotates the log when it grows past
    2 MB so it never fills the disk.
    """
    global _log_path, _fault_file, _installed
    path = crash_log_path(log_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.stat().st_size > _MAX_LOG_BYTES:
        try:
            path.replace(path.with_suffix(".log.1"))
        except OSError:
            pass
    _log_path = path
    if not _installed:
        sys.excepthook = _excepthook
        threading.excepthook = _thread_excepthook
        try:
            _fault_file = open(path, "ab")  # noqa: SIM115 - kept open on purpose
            faulthandler.enable(file=_fault_file)
        except OSError:
            _fault_file = None
        _installed = True
    log_event("startup: YT to FB Publisher-Faruk starting")
    return path
