"""v1.4.13 — dead-browser crash: the Facebook window can be closed while
uploads run, and the old code kept the dead window.

Root cause (owner's app.log 2026-12-01): BrowserWindow.closeEvent runs
FacebookBrowser.shutdown(), which sets view/page to None. _ensure_browser
only created a window when self._browser_window was None, so every
upload_part crashed at ``self.page.chooser_calls`` (uploader.py:984)
before emitting any step — and the worker reported each crash as a
20-minute "upload stalled" (Parts 1, 2, 3, one crash each). v1.4.13:
_ensure_browser recreates a dead browser, upload_part fails fast with a
clear message instead of crashing, _on_request_upload delivers the
failure to the engine instead of raising, and _run_js / open_facebook /
open_pages_bookmark no-op (or answer None) on a shut-down browser.
"""

import pytest
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QApplication

import config
import ui as ui_mod
from state import StateStore
from ui import MainWindow


def test_version_is_1_4_13():
    assert config.VERSION == "1.4.16"


@pytest.fixture()
def window(qapp, tmp_path, monkeypatch):
    """MainWindow with state + WebEngine profile redirected to a temp dir."""
    monkeypatch.setattr(
        ui_mod, "StateStore", lambda *a, **k: StateStore(tmp_path / "state.json")
    )
    # Never touch the real ~/.config profile (Facebook login cookies)
    # from a test — the browser profile lives under this dir.
    monkeypatch.setattr(ui_mod, "WEBENGINE_PROFILE_DIR", tmp_path / "webengine")
    win = MainWindow()
    win.show()
    QApplication.processEvents()
    yield win
    win.close()
    win.deleteLater()
    QApplication.processEvents()


def _part(no=1):
    return {
        "no": no,
        "file": "/tmp/part1.mp4",
        "thumb": None,
        "title": "Test Part",
        "description": "",
        "hashtags": [],
        "scheduled_at": None,
    }


def test_ensure_browser_recreates_after_close(window):
    """(a) Closing the Facebook window, then asking for the browser
    again, returns a NEW window whose browser is alive — not the dead
    one whose page is None (the v1.4.12 crash)."""
    bw1 = window._ensure_browser()
    assert bw1.browser.page is not None
    assert bw1.browser._shutdown is False

    bw1.close()
    QApplication.processEvents()
    # The close tore the WebEngine view/page down, but MainWindow still
    # holds the dead window — exactly the state the owner was in.
    assert bw1.browser._shutdown is True
    assert bw1.browser.page is None

    bw2 = window._ensure_browser()
    assert bw2 is not bw1
    assert bw2.browser.page is not None
    assert bw2.browser._shutdown is False


def test_upload_part_on_shutdown_browser_fails_fast(window):
    """(b) upload_part on a shut-down browser emits upload_finished
    (False, ...) and does NOT raise AttributeError."""
    bw = window._ensure_browser()
    browser = bw.browser
    spy = QSignalSpy(browser.upload_finished)

    bw.close()
    QApplication.processEvents()
    assert browser.page is None

    browser.upload_part({"id": "123"}, _part())
    assert spy.count() == 1
    ok, error = spy.at(0)
    assert ok is False
    assert "closed" in error


def test_on_request_upload_failure_delivered_not_raised(window, monkeypatch):
    """(c) If upload_part raises, _on_request_upload delivers the
    failure to the engine at once (no 20-minute stall) and does not
    raise out of the GUI slot."""
    bw = window._ensure_browser()

    def boom(page, part):
        raise RuntimeError("boom")

    monkeypatch.setattr(bw.browser, "upload_part", boom)
    window._on_request_upload({"id": "1"}, _part())
    ok, error = window.engine._upload_result
    assert ok is False
    assert "upload could not start" in error
    assert "boom" in error


def test_run_js_on_shutdown_browser_calls_back_none(window):
    """(d) _run_js on a shut-down browser answers the callback with
    None (pollers treat it as "not found") instead of raising."""
    bw = window._ensure_browser()
    browser = bw.browser
    bw.close()
    QApplication.processEvents()
    assert browser.page is None

    seen = []
    browser._run_js("1+1", seen.append)
    assert seen == [None]
