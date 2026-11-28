"""UI smoke test — MainWindow launches offscreen, matches Design 6.

Also grabs a screenshot (tests/_screenshots/main-window.png) for a
human to read — the test itself only asserts structure + behaviour.
"""

from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

import ui as ui_mod
from state import StateStore
from ui import MainWindow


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
    # closeEvent() shuts the WebEngine browser down first (view/page
    # before profile); deleteLater + processEvents makes sure the
    # window is really gone before the next test builds a new one.
    win.close()
    win.deleteLater()
    QApplication.processEvents()


def test_main_window_launches(window):
    assert "YT to FB Publisher-Faruk" in window.windowTitle()
    assert window.slider.value() == 10  # default part length
    assert "Facebook Page not selected" in window.page_pill.text()
    assert window.queue_list.count() == 0


def test_slider_updates_live_part_count(window):
    window._video_info = {"duration": 10800, "title": "Mega Drama Episode"}
    window._on_slider()  # slider already sits at 10; setValue(10) would not fire
    QApplication.processEvents()
    assert "18 parts" in window.bignum.text()
    assert "3:00:00" in window.bignum.text()
    window.slider.setValue(15)
    QApplication.processEvents()
    assert "12 parts" in window.bignum.text()
    window.slider.setValue(5)
    QApplication.processEvents()
    assert "36 parts" in window.bignum.text()


def test_link_info_fills_title_and_count(window):
    window._on_link_info(
        {"title": "Mega Drama Episode", "duration": 4320, "webpage_url": "x", "thumbnail": ""},
        None,
    )
    QApplication.processEvents()
    assert window.vtitle.text() == "Mega Drama Episode"
    assert "1:12:00" in window.vmeta.text()
    assert "8 parts" in window.bignum.text()  # 72 min / 10 min = 8, last part 2 min


def test_crop_buttons_change_selection(window):
    for btn in window.frame_group.buttons():
        if btn.text().startswith("Left"):
            btn.click()
    QApplication.processEvents()
    assert window.state.crop_position == "left"


def test_start_without_page_prompts_for_page(window, monkeypatch):
    calls = []
    monkeypatch.setattr(
        QMessageBox, "information", lambda *a, **k: calls.append(a) or QMessageBox.StandardButton.Ok
    )
    window.link_edit.setText("https://www.youtube.com/watch?v=abc123")
    window._on_start()
    QApplication.processEvents()
    assert calls, "expected a prompt to pick a Facebook Page first"
    assert window.engine.jobs == []


def test_screenshot_for_manual_review(window):
    shot_dir = Path(__file__).parent / "_screenshots"
    shot_dir.mkdir(exist_ok=True)
    shot = shot_dir / "main-window.png"
    QApplication.processEvents()
    pix = window.grab()
    assert not pix.isNull()
    assert pix.save(str(shot), "PNG")
    assert shot.stat().st_size > 10_000
