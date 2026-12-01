"""v1.4.12 — local preview: the preview pane is fully local.

v1.2–v1.4.11 embedded the YouTube player (Qt WebEngine IFrame API)
inside the 9:16 frame. The shipped Qt WebEngine has NO H.264/AAC
(proven by a real codec probe), so H.264-only videos — the owner's
Hindi drama — fired IFrame error 5 and the pane showed "Playback
error" forever. v1.4.12 drops the embed: the poster is a still frame
(YouTube thumbnail, then a real ffmpeg-extracted frame once the video
is downloaded), sliced to the 9:16 crop; Play plays the downloaded
file in-pane via QMediaPlayer/QVideoWidget.

The real QMediaPlayer is never created in tests: a FakeMediaPlayer
records calls and emits the same signals instead.
"""

import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication, QWidget

import config
import downloader
import ui as ui_mod
from ffmpeg_cmd import ffmpeg_exe
from preview_player import (
    CROP_OFFSETS,
    PreviewPane,
    crop_frame_image,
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


# ------------------------------------------------------------------ fake media


class FakeMediaPlayer(QObject):
    """Test double for _LocalMediaPlayer: same signals + methods."""

    positionChanged = Signal(int)
    durationChanged = Signal(int)
    errorOccurred = Signal(object, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.video = QWidget(parent)
        self.video.setFixedSize(316, 178)
        self.source = None
        self.calls: list[str] = []
        self.position_ms = 0

    def set_source(self, path):
        self.source = path
        self.calls.append(f"set_source:{path}")

    def play(self):
        self.calls.append("play")

    def pause(self):
        self.calls.append("pause")

    def stop(self):
        self.calls.append("stop")

    def set_position(self, ms):
        self.position_ms = int(ms)
        self.calls.append(f"set_position:{int(ms)}")


@pytest.fixture()
def pane(qapp):
    p = PreviewPane(media_factory=lambda parent: FakeMediaPlayer(parent))
    p.show()
    QApplication.processEvents()
    yield p
    p.close()
    p.deleteLater()
    QApplication.processEvents()


def banded_image():
    """316x178 image: left=red, middle=green, right=blue.

    Slicing it with crop_frame_image must pick the matching band, so
    crop tests can assert on pixel colours instead of geometry.
    """
    img = QImage(316, 178, QImage.Format_RGB32)
    p = QPainter(img)
    p.fillRect(0, 0, 106, 178, QColor("red"))
    p.fillRect(106, 0, 105, 178, QColor("green"))
    p.fillRect(211, 0, 105, 178, QColor("blue"))
    p.end()
    return img


def make_test_video(path: Path, duration_s: int = 12) -> Path:
    """A small H.264 test video (testsrc) — the format the embed
    could not play. Skips when ffmpeg cannot make it."""
    cmd = [
        ffmpeg_exe(), "-y",
        "-f", "lavfi", "-i",
        f"testsrc=duration={duration_s}:size=320x180:rate=10",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an", str(path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0 or not path.is_file():
        pytest.skip(f"ffmpeg test video failed: {res.stderr[-300:]}")
    return path


def poster_pixel(pane, x=50, y=89):
    """Colour of the displayed poster at (x, y), as a hex string."""
    pix = pane.thumb_label.pixmap()
    assert pix is not None and not pix.isNull()
    return pix.toImage().pixelColor(x, y).name()


# ------------------------------------------------------------------ id / crop / time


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


@pytest.mark.parametrize(
    "pos,expected",
    [("left", "#ff0000"), ("center", "#008000"), ("right", "#0000ff")],
)
def test_crop_frame_image_slices(pos, expected):
    cropped = crop_frame_image(banded_image(), pos)
    assert cropped.size().width() == 100
    assert cropped.size().height() == 178
    assert cropped.pixelColor(50, 89).name() == expected


def test_crop_frame_image_passthrough_on_bad_input():
    assert crop_frame_image(None, "left") is None
    assert crop_frame_image(QImage(), "left").isNull()


@pytest.mark.parametrize(
    "seconds,expected",
    [(0, "0:00"), (65, "1:05"), (3599, "59:59"), (4320, "1:12:00"), (7384, "2:03:04")],
)
def test_format_time(seconds, expected):
    assert format_time(seconds) == expected


def test_version_is_1_4_12():
    assert config.VERSION == "1.4.16"


# ------------------------------------------------------------------ pane states


def test_play_disabled_before_any_video(pane):
    assert pane.video_id is None
    assert not pane.play_btn.isEnabled()
    assert "Paste" in pane.play_btn.toolTip()
    assert pane._media is None, "no media player before first Play"


def test_set_video_disables_play_until_download(pane):
    # v1.4.12: the old embed promised "play before download" and could
    # never keep it for H.264. Play stays disabled until the file lands.
    pane.set_video("abc123XYZ12", 4320)
    assert pane.play_btn.isEnabled() is False
    assert "after the download" in pane.play_btn.toolTip()
    assert pane._media is None, "no player created just by loading info"


def test_set_video_none_disables_play(pane):
    pane.set_video("abc123XYZ12", 4320)
    pane.set_video(None)
    assert not pane.play_btn.isEnabled()


def test_set_local_file_enables_play(pane, tmp_path):
    video = tmp_path / "video.mp4"
    video.write_bytes(b"fake")
    pane.set_video("abc123XYZ12", 4320)
    assert not pane.play_btn.isEnabled()
    pane.set_local_file(str(video))
    assert pane.local_file == str(video)
    assert pane.play_btn.isEnabled()
    assert pane.play_btn.toolTip() == "Play preview in 9:16"


def test_set_local_file_missing_file_stays_disabled(pane):
    pane.set_video("abc123XYZ12", 4320)
    pane.set_local_file("/nonexistent/video.mp4")
    assert not pane.play_btn.isEnabled()
    assert "deleted" in pane.play_btn.toolTip()


def test_play_plays_local_file(pane, tmp_path):
    video = tmp_path / "video.mp4"
    video.write_bytes(b"fake")
    pane.set_video("abc123XYZ12", 4320)
    pane.set_local_file(str(video))
    pane.play_btn.click()
    QApplication.processEvents()
    assert pane._media is not None
    assert pane._media.source == str(video)
    assert "play" in pane._media.calls
    assert pane.is_playing
    assert pane.play_btn.text() == "❚❚"
    assert pane._media.video.isVisible()
    # centre crop: the 316 px video sits at x=-108 inside the frame.
    assert pane._media.video.geometry().x() == -108


def test_pause_calls_media_and_toggles_back(pane, tmp_path):
    video = tmp_path / "video.mp4"
    video.write_bytes(b"fake")
    pane.set_video("abc123XYZ12", 4320)
    pane.set_local_file(str(video))
    pane.play_btn.click()
    QApplication.processEvents()
    pane.play_btn.click()  # now Pause
    QApplication.processEvents()
    assert not pane.is_playing
    assert pane.play_btn.text() == "▶"
    assert "pause" in pane._media.calls


def test_second_play_resumes_without_recreating_media(pane, tmp_path):
    video = tmp_path / "video.mp4"
    video.write_bytes(b"fake")
    pane.set_video("abc123XYZ12", 4320)
    pane.set_local_file(str(video))
    pane.play_btn.click()
    QApplication.processEvents()
    media = pane._media
    pane.pause()
    pane.play()
    QApplication.processEvents()
    assert pane._media is media, "resume must reuse the player"
    assert [c for c in media.calls if c.startswith("set_source")] == [
        f"set_source:{video}"
    ]


def test_position_reports_real_progress(pane, tmp_path):
    got = []
    pane.progress_changed.connect(lambda c, d: got.append((c, d)))
    video = tmp_path / "video.mp4"
    video.write_bytes(b"fake")
    pane.set_video("abc123XYZ12", 4320)
    pane.set_local_file(str(video))
    pane.play_btn.click()
    QApplication.processEvents()
    pane._media.positionChanged.emit(125_000)
    QApplication.processEvents()
    assert got == [(125.0, 4320.0)]


def test_duration_signal_updates_progress(pane, tmp_path):
    got = []
    pane.progress_changed.connect(lambda c, d: got.append((c, d)))
    video = tmp_path / "video.mp4"
    video.write_bytes(b"fake")
    pane.set_video("abc123XYZ12", 4320)
    pane.set_local_file(str(video))
    pane.play_btn.click()
    QApplication.processEvents()
    pane._media.durationChanged.emit(4_320_000)
    QApplication.processEvents()
    assert got == [(0.0, 4320.0)]


def test_seek_calls_media_set_position(pane, tmp_path):
    video = tmp_path / "video.mp4"
    video.write_bytes(b"fake")
    pane.set_video("abc123XYZ12", 4320)
    pane.set_local_file(str(video))
    pane.play_btn.click()
    QApplication.processEvents()
    pane.seek(90)
    assert "set_position:90000" in pane._media.calls


def test_seek_before_play_is_a_noop(pane, tmp_path):
    video = tmp_path / "video.mp4"
    video.write_bytes(b"fake")
    pane.set_video("abc123XYZ12", 4320)
    pane.set_local_file(str(video))
    pane.seek(90)  # no player yet — must not crash
    assert pane._media is None


def test_media_error_falls_back_to_still_frame(pane, tmp_path):
    errors = []
    pane.error_occurred.connect(errors.append)
    pane.set_thumbnail(banded_image())
    video = tmp_path / "video.mp4"
    video.write_bytes(b"fake")
    pane.set_video("abc123XYZ12", 4320)
    pane.set_local_file(str(video))
    pane.play_btn.click()
    QApplication.processEvents()
    pane._media.errorOccurred.emit(None, "Unsupported format")
    QApplication.processEvents()
    assert errors
    # The REAL reason, never the old "embedding is disabled" mislabel.
    assert "Unsupported format" in errors[0]
    assert "embedding" not in errors[0]
    assert not pane.is_playing
    assert not pane.play_btn.isEnabled()
    assert not pane._media.video.isVisible()
    # The still poster is still there underneath.
    assert poster_pixel(pane) == "#008000"


def test_crop_change_while_playing_moves_video(pane, tmp_path):
    video = tmp_path / "video.mp4"
    video.write_bytes(b"fake")
    pane.set_video("abc123XYZ12", 4320)
    pane.set_local_file(str(video))
    pane.play_btn.click()
    QApplication.processEvents()
    pane.set_crop("left")
    assert pane._media.video.geometry().x() == 0
    pane.set_crop("right")
    assert pane._media.video.geometry().x() == -216


def test_crop_change_before_play_reslices_poster(pane):
    pane.set_thumbnail(banded_image())
    assert poster_pixel(pane) == "#008000"  # default crop: center
    pane.set_crop("right")
    assert poster_pixel(pane) == "#0000ff"
    pane.set_crop("left")
    assert poster_pixel(pane) == "#ff0000"


def test_set_thumbnail_slices_to_current_crop(pane):
    pane.set_crop("left")
    pane.set_thumbnail(banded_image())
    assert poster_pixel(pane) == "#ff0000"


def test_set_video_new_id_clears_local_file(pane, tmp_path):
    video = tmp_path / "video.mp4"
    video.write_bytes(b"fake")
    pane.set_video("abc123XYZ12", 4320)
    pane.set_local_file(str(video))
    assert pane.play_btn.isEnabled()
    pane.set_video("otherVID4567", 3600)
    assert pane.local_file is None
    assert not pane.play_btn.isEnabled()
    assert "after the download" in pane.play_btn.toolTip()


def test_set_video_same_id_keeps_local_file(pane, tmp_path):
    video = tmp_path / "video.mp4"
    video.write_bytes(b"fake")
    pane.set_video("abc123XYZ12", 4320)
    pane.set_local_file(str(video))
    pane.set_video("abc123XYZ12", 4320)  # re-armed, same video
    assert pane.local_file == str(video)
    assert pane.play_btn.isEnabled()


def test_media_factory_none_disables_play_without_crash(qapp):
    p = PreviewPane(media_factory=lambda parent: None)
    p.show()
    QApplication.processEvents()
    errors = []
    p.error_occurred.connect(errors.append)
    video = Path(__file__).parent / "does-not-matter.mp4"
    p.set_video("abc123XYZ12", 4320)
    p.set_local_file(str(video))  # missing file -> stays disabled anyway
    assert not p.play_btn.isEnabled()
    # Now with a real (empty) file the click must degrade gracefully.
    import tempfile

    with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as f:
        real = f.name
    try:
        p.set_local_file(real)
        assert p.play_btn.isEnabled()
        p.play_btn.click()
        QApplication.processEvents()
        assert not p.play_btn.isEnabled()
        assert "not available" in p.play_btn.toolTip()
        assert not p.is_playing
        assert errors, "expected an error_occurred signal"
        assert p.playback_available is False
    finally:
        Path(real).unlink(missing_ok=True)
    p.close()
    p.deleteLater()
    QApplication.processEvents()


def test_stop_hides_video_and_shows_poster(pane, tmp_path):
    video = tmp_path / "video.mp4"
    video.write_bytes(b"fake")
    pane.set_thumbnail(banded_image())
    pane.set_video("abc123XYZ12", 4320)
    pane.set_local_file(str(video))
    pane.play_btn.click()
    QApplication.processEvents()
    assert pane._media.video.isVisible()
    pane.stop()
    QApplication.processEvents()
    assert not pane.is_playing
    assert "stop" in pane._media.calls
    assert not pane._media.video.isVisible()
    assert poster_pixel(pane) == "#008000"


# ------------------------------------------------------------------ MainWindow wiring


def test_link_info_arms_preview_but_play_waits_for_download(window):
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
    # v1.4.12: Play is DISABLED until the download lands — the embed
    # that used to enable it here could never play H.264.
    assert not window.preview.play_btn.isEnabled()
    assert "after the download" in window.preview.play_btn.toolTip()
    assert window.preview._media is None
    assert "after the download" in window.preview_hint.text()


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
    window._on_preview_error(
        "Preview can't play this video here (unsupported format)."
    )
    QApplication.processEvents()
    assert "unsupported format" in window.preview_hint.text()
    assert "unsupported format" in window.report_box.toPlainText()


def test_extract_preview_frame_real_video(window, tmp_path, monkeypatch):
    """Real ffmpeg proof: a frame comes out of a real H.264 file."""
    monkeypatch.setattr(ui_mod, "CACHE_DIR", tmp_path)
    video = make_test_video(tmp_path / "video.mp4", duration_s=12)
    out = tmp_path / "frame.png"
    img = MainWindow._extract_preview_frame(str(video), str(out))
    assert img is not None and not img.isNull()
    assert img.width() == 320 and img.height() == 180
    # A 2 s video is shorter than the 10 s first try — the 1 s
    # fallback must still produce a frame.
    short = make_test_video(tmp_path / "short.mp4", duration_s=2)
    img2 = MainWindow._extract_preview_frame(str(short), str(tmp_path / "f2.png"))
    assert img2 is not None and not img2.isNull()
    # A missing file extracts nothing.
    assert (
        MainWindow._extract_preview_frame(
            str(tmp_path / "nope.mp4"), str(tmp_path / "f3.png")
        )
        is None
    )


def test_maybe_arm_local_preview_arms_play_and_extracts_frame(
    window, tmp_path, monkeypatch
):
    """Download done -> pane armed + real frame becomes the poster."""
    monkeypatch.setattr(ui_mod, "CACHE_DIR", tmp_path)
    video = make_test_video(tmp_path / "video.mp4", duration_s=12)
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
    job = SimpleNamespace(id="job1", source_file=str(video))
    window._current_job = job
    window._maybe_arm_local_preview(job)
    QApplication.processEvents()
    assert window.preview.local_file == str(video)
    assert window.preview.play_btn.isEnabled()
    assert window.preview.play_btn.toolTip() == "Play preview in 9:16"
    assert "Press ▶" in window.preview_hint.text()
    pump(3.0)  # async ffmpeg extraction + callback
    assert window._frame_img is not None and not window._frame_img.isNull()
    assert window.preview.thumb_label.pixmap() is not None
    # Second call for the same file is a no-op (guarded).
    window._maybe_arm_local_preview(job)
    assert window._preview_local_file == str(video)


def test_refresh_preview_thumb_prefers_frame_over_thumbnail(window):
    """The real extracted frame is the poster source, not the thumbnail."""
    red = QImage(316, 178, QImage.Format_RGB32)
    red.fill(QColor("red"))
    green = QImage(316, 178, QImage.Format_RGB32)
    green.fill(QColor("green"))
    window._thumb_img = red
    window._frame_img = green
    window._refresh_preview_thumb()
    QApplication.processEvents()
    pix = window.preview.thumb_label.pixmap()
    assert pix is not None and not pix.isNull()
    assert pix.toImage().pixelColor(50, 89).name() == "#008000"


def test_screenshot_v1412_for_manual_review(window, monkeypatch):
    """v1.4.12 screen: still poster + Play disabled until download."""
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
    assert not window.preview.play_btn.isEnabled()
    assert "after the download" in window.preview.play_btn.toolTip()
    window._on_preview_progress(125.0, 4320.0)
    QApplication.processEvents()
    shot_dir = Path(__file__).parent / "_screenshots"
    shot_dir.mkdir(exist_ok=True)
    shot = shot_dir / "v1412-preview-local.png"
    pix = window.grab()
    assert not pix.isNull()
    assert pix.save(str(shot), "PNG")
    assert shot.stat().st_size > 10_000
