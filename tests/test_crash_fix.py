"""Regression tests for the v1.1 Paste/Start crash (2026-11-29).

Root cause (reproduced on this VM): run_async() returned the
_AsyncRunner QThread, both callers discarded it, CPython freed it at
once, and Qt aborted the process — "QThread: Destroyed while thread ''
is still running" (exit 134). The fix keeps every runner referenced
until its `finished` signal fires. A second crash vector was
_fetch_thumb() building a QPixmap in the worker thread (QPixmap is
GUI-thread-only); it now returns a QImage and the GUI thread converts.

These tests would ABORT the whole pytest process before the fix — the
test process surviving IS the regression check.
"""

import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

import crashlog
import downloader
import ui as ui_mod
from state import StateStore
from ui import MainWindow, _ACTIVE_RUNNERS, run_async


@pytest.fixture()
def window(qapp, tmp_path, monkeypatch):
    """MainWindow with state redirected to a temp dir."""
    monkeypatch.setattr(
        ui_mod, "StateStore", lambda *a, **k: StateStore(tmp_path / "state.json")
    )
    win = MainWindow()
    win.show()
    QApplication.processEvents()
    yield win
    win.close()
    win.deleteLater()
    QApplication.processEvents()


def pump(seconds=3.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.05)
    QApplication.processEvents()


def test_paste_with_slow_extract_info_does_not_crash(window, monkeypatch):
    """The Paste crash: _on_link_entered via run_async with a slow fn.

    Pre-fix this aborted the process (exit 134) before the title ever
    appeared. Post-fix the title loads and the process stays alive.
    """

    def slow_extract(url):
        time.sleep(0.5)
        return {
            "video_id": "x",
            "title": "Slow Drama Episode",
            "duration": 4320,
            "webpage_url": url,
            "thumbnail": "",
        }

    monkeypatch.setattr(downloader, "extract_info", slow_extract)
    window.link_edit.setText("https://www.youtube.com/watch?v=abc123")
    window._on_link_entered()
    pump(3.0)
    assert window.vtitle.text() == "Slow Drama Episode"
    assert "8 parts" in window.bignum.text()
    assert not _ACTIVE_RUNNERS, "runner should be released after finishing"


def test_run_async_delivers_result_and_releases_runner(qapp):
    got = []
    run_async(lambda: (time.sleep(0.3), 42)[1], lambda v, e: got.append((v, e)))
    pump(2.0)
    assert got == [(42, None)]
    assert not _ACTIVE_RUNNERS


def test_thumbnail_fetch_returns_qimage_and_sets_pixmap(window, monkeypatch):
    """_fetch_thumb must not build a QPixmap off the GUI thread."""
    img = QImage(100, 178, QImage.Format_RGB32)
    img.fill(0x0E7490)
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    png_bytes = bytes(buf.data())

    def fake_get(url, timeout=20):
        return SimpleNamespace(content=png_bytes, raise_for_status=lambda: None)

    monkeypatch.setattr("requests.get", fake_get)
    window._on_link_info(
        {
            "title": "Thumb Drama",
            "duration": 4320,
            "webpage_url": "https://www.youtube.com/watch?v=abc123",
            "thumbnail": "https://i.ytimg.com/vi/abc123/hqdefault.jpg",
        },
        None,
    )
    pump(3.0)
    pix = window.thumb_label.pixmap()
    assert pix is not None and not pix.isNull()
    assert pix.width() > 0


def test_crash_log_records_lifecycle_and_exceptions(tmp_path):
    log = crashlog.init_crash_logging(tmp_path)
    crashlog.log_event("paste clicked")
    crashlog.log_event("start clicked")
    text = log.read_text(encoding="utf-8")
    assert "startup" in text
    assert "paste clicked" in text
    assert "start clicked" in text
    try:
        raise RuntimeError("boom-test")
    except RuntimeError:
        crashlog._excepthook(*sys.exc_info())
    text = log.read_text(encoding="utf-8")
    assert "UNCAUGHT EXCEPTION" in text
    assert "boom-test" in text
    assert log.parent == tmp_path
    assert log.name == "app.log"


def test_faulthandler_enabled_after_init(tmp_path):
    import faulthandler

    crashlog.init_crash_logging(tmp_path)
    assert faulthandler.is_enabled()


def test_install_sh_installs_webengine_system_libs():
    """Guard: the Kali WebEngine crash — install.sh must pull the libs."""
    text = (Path(__file__).parent.parent / "install.sh").read_text()
    for lib in ("libnss3", "libnspr4", "libasound2", "libgbm1", "libegl1"):
        assert lib in text, f"install.sh is missing {lib}"


def test_run_sh_sets_webengine_flags():
    text = (Path(__file__).parent.parent / "run.sh").read_text()
    assert "QTWEBENGINE_CHROMIUM_FLAGS" in text
    assert "--disable-gpu" in text


def test_desktop_launcher_shows_terminal_on_crash():
    """Guard: menu launches must leave a visible terminal on crash."""
    text = (Path(__file__).parent.parent / "install.sh").read_text()
    assert "Terminal=true" in text
    assert "app.log" in text  # launcher prints the log path on crash
