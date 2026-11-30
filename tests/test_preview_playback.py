"""v1.2 — preview playback: the preview pane must PLAY the video.

v1.0/v1.1 showed only a static 9:16 thumbnail in the preview pane;
the owner reported "PREVIEW TE VIDEO PLAY HOSSE NA". v1.2 embeds the
YouTube player (Qt WebEngine) inside the 9:16 frame so Play works
right after Paste/Continue — no download needed first. The Left/Center/
Right crop is applied live by shifting the 16:9 player inside the frame.

The real QWebEngineView is created lazily on the first Play press and
never in tests: a FakeEmbedView records the HTML/JS instead.
"""

import time
from pathlib import Path

import pytest
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication, QWidget

import config
import downloader
import preview_player as pp
import ui as ui_mod
from preview_player import (
    CROP_OFFSETS,
    PreviewPane,
    build_embed_html,
    extract_video_id,
    format_time,
)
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
    win.close()
    win.deleteLater()
    QApplication.processEvents()


def pump(seconds=2.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.05)
    QApplication.processEvents()


# ------------------------------------------------------------------ fake view


class FakeEmbedView:
    """Test double for _EmbedView: records HTML/JS, answers state polls."""

    def __init__(self, parent=None):
        self.widget = QWidget(parent)
        self.widget.setFixedSize(100, 178)
        self.loaded_html = None
        self.js_calls: list[str] = []
        # Canned answer to window.__previewState().
        self.state_result = {"state": 1, "time": 10.0, "duration": 4320.0, "error": 0}

    def load_html(self, html: str) -> None:
        self.loaded_html = html

    def run_js(self, code: str, callback=None) -> None:
        self.js_calls.append(code)
        if callback is not None:
            if "__previewState" in code:
                callback(dict(self.state_result))
            else:
                callback(None)


@pytest.fixture()
def pane(qapp):
    p = PreviewPane(view_factory=lambda parent: FakeEmbedView(parent))
    p.show()
    QApplication.processEvents()
    yield p
    p.close()
    p.deleteLater()
    QApplication.processEvents()


# ------------------------------------------------------------------ id / html


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://www.youtube.com/watch?v=abc123XYZ12", "abc123XYZ12"),
        ("https://www.youtube.com/watch?v=abc123XYZ12&t=120s", "abc123XYZ12"),
        ("https://youtu.be/abc123XYZ12", "abc123XYZ12"),
        ("https://youtu.be/abc123XYZ12?si=abcdef", "abc123XYZ12"),
        ("https://www.youtube.com/shorts/abc123XYZ12", "abc123XYZ12"),
        ("https://www.youtube.com/embed/abc123XYZ12", "abc123XYZ12"),
        ("https://www.youtube.com/live/abc123XYZ12", "abc123XYZ12"),
        ("https://www.youtube.com/watch?v=", None),
        ("https://www.youtube.com/", None),
        ("https://www.facebook.com/foo", None),
        ("not a url", None),
        ("", None),
    ],
)
def test_extract_video_id(url, expected):
    assert extract_video_id(url) == expected


def test_crop_offsets():
    # 16:9 video at 178 px tall is 316 px wide; the 100 px frame shows
    # the left / centre / right 100 px slice of it.
    assert CROP_OFFSETS == {"left": 0, "center": -108, "right": -216}


@pytest.mark.parametrize("crop,offset", [("left", 0), ("center", -108), ("right", -216)])
def test_embed_html_crops_and_autoplays(crop, offset):
    html = build_embed_html("abc123XYZ12", crop)
    assert "abc123XYZ12" in html
    assert "autoplay:1" in html
    assert "iframe_api" in html
    assert f"left:{offset}px" in html
    assert "316px" in html and "178px" in html
    assert "__previewState" in html
    assert "__previewSeek" in html
    assert "__previewCrop" in html


@pytest.mark.parametrize(
    "seconds,expected",
    [(0, "0:00"), (65, "1:05"), (3599, "59:59"), (4320, "1:12:00"), (7384, "2:03:04")],
)
def test_format_time(seconds, expected):
    assert format_time(seconds) == expected


def test_version_is_1_4_10():
    assert config.VERSION == "1.4.10"


# ------------------------------------------------------------------ pane states


def test_play_disabled_before_any_video(pane):
    assert pane.video_id is None
    assert not pane.play_btn.isEnabled()
    assert "Paste" in pane.play_btn.toolTip()
    assert pane._view is None, "no WebEngine view before first Play"


def test_set_video_enables_play_without_creating_a_view(pane):
    pane.set_video("abc123XYZ12", 4320)
    assert pane.play_btn.isEnabled()
    assert pane.play_btn.toolTip() == "Play preview in 9:16"
    assert pane._view is None, "view stays lazy until Play is pressed"


def test_set_video_none_disables_play(pane):
    pane.set_video("abc123XYZ12", 4320)
    pane.set_video(None)
    assert not pane.play_btn.isEnabled()


def test_play_loads_embed_and_toggles_to_pause(pane):
    pane.set_video("abc123XYZ12", 4320)
    pane.play_btn.click()
    QApplication.processEvents()
    assert pane._view is not None
    assert pane._view.loaded_html is not None
    assert "abc123XYZ12" in pane._view.loaded_html
    assert "left:-108px" in pane._view.loaded_html  # default crop: center
    assert pane.is_playing
    assert pane.play_btn.text() == "❚❚"
    assert pane._view.widget.isVisible()


def test_pause_calls_js_and_toggles_back(pane):
    pane.set_video("abc123XYZ12", 4320)
    pane.play_btn.click()
    QApplication.processEvents()
    pane.play_btn.click()  # now Pause
    QApplication.processEvents()
    assert not pane.is_playing
    assert pane.play_btn.text() == "▶"
    assert any("__previewPause" in c for c in pane._view.js_calls)


def test_second_play_resumes_without_reload(pane):
    pane.set_video("abc123XYZ12", 4320)
    pane.play_btn.click()
    QApplication.processEvents()
    pane.pause()
    first_html = pane._view.loaded_html
    pane.play()
    QApplication.processEvents()
    assert pane._view.loaded_html is first_html, "resume must not reload the page"
    assert any("__previewPlay" in c for c in pane._view.js_calls)


def test_poll_reports_real_progress(pane):
    got = []
    pane.progress_changed.connect(lambda c, d: got.append((c, d)))
    pane.set_video("abc123XYZ12", 4320)
    pane.play_btn.click()
    QApplication.processEvents()
    pane._view.state_result = {"state": 1, "time": 125.0, "duration": 4320.0, "error": 0}
    pane._poll()
    QApplication.processEvents()
    assert got == [(125.0, 4320.0)]


def test_poll_paused_state_updates_button(pane):
    pane.set_video("abc123XYZ12", 4320)
    pane.play_btn.click()
    QApplication.processEvents()
    assert pane.is_playing
    pane._view.state_result = {"state": 2, "time": 30.0, "duration": 4320.0, "error": 0}
    pane._poll()
    QApplication.processEvents()
    assert not pane.is_playing
    assert pane.play_btn.text() == "▶"


def test_poll_ended_stops_poller(pane):
    pane.set_video("abc123XYZ12", 4320)
    pane.play_btn.click()
    QApplication.processEvents()
    pane._view.state_result = {"state": 0, "time": 4320.0, "duration": 4320.0, "error": 0}
    pane._poll()
    QApplication.processEvents()
    assert not pane.is_playing
    assert not pane._poller.isActive()


def test_seek_calls_js(pane):
    pane.set_video("abc123XYZ12", 4320)
    pane.play_btn.click()
    QApplication.processEvents()
    pane.seek(90)
    assert any("__previewSeek(90" in c for c in pane._view.js_calls)


def test_seek_before_play_is_a_noop(pane):
    pane.set_video("abc123XYZ12", 4320)
    pane.seek(90)  # no view yet — must not crash
    assert pane._view is None


def test_crop_change_while_playing_moves_video_live(pane):
    pane.set_video("abc123XYZ12", 4320)
    pane.play_btn.click()
    QApplication.processEvents()
    pane.set_crop("left")
    assert any("__previewCrop(0)" in c for c in pane._view.js_calls)
    pane.set_crop("right")
    assert any("__previewCrop(-216)" in c for c in pane._view.js_calls)


def test_crop_change_before_play_applies_at_load(pane):
    pane.set_crop("right")
    pane.set_video("abc123XYZ12", 4320)
    pane.play_btn.click()
    QApplication.processEvents()
    assert "left:-216px" in pane._view.loaded_html


def test_set_thumbnail_sets_pixmap(pane):
    img = QImage(100, 178, QImage.Format_RGB32)
    img.fill(0x0E7490)
    pane.set_thumbnail(img)
    pix = pane.thumb_label.pixmap()
    assert pix is not None and not pix.isNull()


def test_webengine_unavailable_disables_play_without_crash(pane, monkeypatch):
    def no_view(parent):
        return None

    p = PreviewPane(view_factory=no_view)
    p.show()
    QApplication.processEvents()
    errors = []
    p.error_occurred.connect(errors.append)
    p.set_video("abc123XYZ12", 4320)
    p.play_btn.click()
    QApplication.processEvents()
    assert not p.play_btn.isEnabled()
    assert "WebEngine" in p.play_btn.toolTip()
    assert not p.is_playing
    assert errors, "expected an error_occurred signal"
    assert p.playback_available is False
    p.close()
    p.deleteLater()
    QApplication.processEvents()


def test_embed_blocked_video_disables_play(pane):
    errors = []
    pane.error_occurred.connect(errors.append)
    pane.set_video("abc123XYZ12", 4320)
    pane.play_btn.click()
    QApplication.processEvents()
    pane._view.state_result = {"state": -1, "time": 0.0, "duration": 0.0, "error": 101}
    pane._poll()
    QApplication.processEvents()
    assert errors
    assert "embedding" in errors[0]
    assert not pane.play_btn.isEnabled()
    assert not pane.is_playing


# ------------------------------------------------------------------ MainWindow wiring


def test_link_info_arms_preview_play(window):
    assert not window.preview.play_btn.isEnabled()
    window._on_link_info(
        {
            "id": "abc123XYZ12",
            "title": "Mega Drama Episode",
            "duration": 4320,
            "webpage_url": "https://www.youtube.com/watch?v=abc123XYZ12",
            "thumbnail": "",
        },
        None,
    )
    QApplication.processEvents()
    assert window.preview.video_id == "abc123XYZ12"
    assert window.preview.play_btn.isEnabled()
    assert window.preview.play_btn.toolTip() == "Play preview in 9:16"
    # Still lazy: no real WebEngine view is created just by loading info.
    assert window.preview._view is None


def test_link_info_without_video_id_keeps_play_disabled(window):
    window._on_link_info(
        {"title": "Mega Drama Episode", "duration": 4320, "webpage_url": "x", "thumbnail": ""},
        None,
    )
    QApplication.processEvents()
    assert not window.preview.play_btn.isEnabled()


def test_crop_buttons_forward_to_preview(window):
    window._on_link_info(
        {"id": "abc123XYZ12", "title": "T", "duration": 4320,
         "webpage_url": "x", "thumbnail": ""},
        None,
    )
    for btn in window.frame_group.buttons():
        if btn.text().startswith("Left"):
            btn.click()
    QApplication.processEvents()
    assert window.state.crop_position == "left"
    assert window.preview._crop == "left"


def test_preview_progress_updates_seek_row(window):
    window._on_preview_progress(125.0, 4320.0)
    QApplication.processEvents()
    assert window.preview_seek.isEnabled()
    assert window.preview_seek.maximum() == 4320
    assert window.preview_seek.value() == 125
    assert window.preview_time.text() == "2:05 / 1:12:00"


def test_preview_error_shows_in_hint_and_report(window):
    window._on_preview_error("Preview unavailable: embedding is disabled.")
    QApplication.processEvents()
    assert "embedding" in window.preview_hint.text()
    assert "embedding" in window.report_box.toPlainText()


def test_screenshot_v12_for_manual_review(window, monkeypatch):
    """v1.2 screen: preview Play overlay + seek row + hint."""
    monkeypatch.setattr(
        downloader,
        "extract_info",
        lambda url: {
            "id": "abc123XYZ12",
            "title": "Mega Drama Episode",
            "duration": 4320,
            "webpage_url": url,
            "thumbnail": "",
        },
    )
    window.link_edit.setText("https://www.youtube.com/watch?v=abc123XYZ12")
    QApplication.processEvents()
    window.continue_btn.click()
    pump(2.0)
    assert window.preview.play_btn.isEnabled()
    window._on_preview_progress(125.0, 4320.0)
    QApplication.processEvents()
    shot_dir = Path(__file__).parent / "_screenshots"
    shot_dir.mkdir(exist_ok=True)
    shot = shot_dir / "v12-preview-play.png"
    pix = window.grab()
    assert not pix.isNull()
    assert pix.save(str(shot), "PNG")
    assert shot.stat().st_size > 10_000
