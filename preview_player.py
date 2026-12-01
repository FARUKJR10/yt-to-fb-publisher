"""Preview playback — the 9:16 preview frame, now fully LOCAL (v1.4.12).

v1.2–v1.4.11 played the YouTube video inside the frame with an
embedded YouTube player (Qt WebEngine IFrame API). That can NEVER work
for the owner's videos, proven by a real codec probe in the shipped
PySide6 6.12.0 build: the bundled Qt WebEngine has NO H.264/AAC
(MediaSource.isTypeSupported('avc1') = false, mp4a = false,
canPlayType mp4/avc1 = "") — the open-source Qt WebEngine ships
without proprietary codecs. The owner's Hindi drama is H.264-only, so
the HTML5 player fired IFrame error 5 and the pane showed "Playback
error" forever. VP9 videos might have played; H.264-only ones never
will. Rebuilding Qt WebEngine with proprietary codecs is multi-hour,
multi-GB work that cannot ship via pip/PyInstaller — rejected.

So the pane no longer embeds YouTube at all:

- STILL FRAME FIRST: the YouTube thumbnail is the poster right after
  Paste/Continue, sliced to the 9:16 crop (Left/Center/Right) so the
  frame selection is WYSIWYG. Once the video is downloaded, a real
  frame is extracted with ffmpeg (``-ss 10``) and replaces the
  thumbnail as the poster.
- PLAY IS LOCAL: after the download, Play plays the downloaded file
  in-pane via QMediaPlayer/QVideoWidget — on Windows 10 Media
  Foundation decodes H.264/AAC natively, so the format that broke the
  embed plays fine here. Before the download, Play stays disabled
  with an honest tooltip. The per-part ClipPlayerDialog (player.py)
  remains the fallback for watching cut parts.
- HONEST ERRORS: a playback failure reports the player's real reason
  (never "embedding is disabled" — that mislabel hid the codec
  problem for months) and falls back to the still frame automatically;
  the pane never sits dead with a spinning poller.

The video widget is 316x178 (16:9 at the frame's height) positioned
with the crop offset inside the 100x178 pane, so the visible slice is
exactly the Left/Center/Right window — the same geometry the embed
used, and the same slice crop_frame_image() cuts out of the poster.
"""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from PySide6.QtCore import QObject, Qt, QUrl, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import QLabel, QPushButton, QWidget

from crashlog import log_event

# ------------------------------------------------------------------ geometry
# The preview frame is 100x178 (9:16). A 16:9 video at that height is
# 178 * 16/9 = 316 px wide; the frame shows a 100 px window of it.
FRAME_W = 100
FRAME_H = 178
VIDEO_W = round(FRAME_H * 16 / 9)  # 316
CROP_OFFSETS = {
    "left": 0,
    "center": -(VIDEO_W - FRAME_W) // 2,   # -108
    "right": -(VIDEO_W - FRAME_W),          # -216
}

# YouTube video ids are [A-Za-z0-9_-], 11 chars. Accept 1-20 chars here
# so a bad id degrades gracefully instead of crashing.
_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,20}$")


def extract_video_id(url: str) -> str | None:
    """YouTube video id from a watch / youtu.be / shorts / embed / live URL.

    Returns None when the URL has no usable id.
    """
    if not url:
        return None
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return None
    host = (parsed.netloc or "").lower().replace("www.", "")
    path = parsed.path or ""
    vid = None
    if host in ("youtube.com", "m.youtube.com", "music.youtube.com"):
        if path == "/watch":
            vid = (parse_qs(parsed.query).get("v") or [None])[0]
        elif path.startswith(("/shorts/", "/embed/", "/live/", "/v/")):
            vid = path.split("/")[2] if len(path.split("/")) > 2 else None
    elif host == "youtu.be":
        vid = path.lstrip("/").split("/")[0] or None
    if vid and _VIDEO_ID_RE.match(vid):
        return vid
    return None


def crop_frame_image(img: QImage | None, pos: str) -> QImage | None:
    """Slice the 100 px 9:16 window out of a 16:9 frame image.

    The source (YouTube thumbnail or ffmpeg-extracted frame) is scaled
    to 316x178, then the window at CROP_OFFSETS[pos] is copied out —
    the same slice the playing video shows, so the still poster is
    WYSIWYG for the Left/Center/Right crop choice. Returns the input
    unchanged when it is None or null.
    """
    if img is None or img.isNull():
        return img
    scaled = img.scaled(
        VIDEO_W, FRAME_H,
        Qt.AspectRatioMode.IgnoreAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    x = -CROP_OFFSETS.get(pos, CROP_OFFSETS["center"])
    return scaled.copy(x, 0, FRAME_W, FRAME_H)


def format_time(seconds: float) -> str:
    """m:ss, or h:mm:ss for videos over an hour."""
    s = max(0, int(seconds))
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


# ------------------------------------------------------------------ local media


class _LocalMediaPlayer(QObject):
    """QMediaPlayer + QVideoWidget for in-pane local playback.

    The small interface the pane (and the fake in tests) deals with:
    positionChanged/durationChanged in milliseconds, and
    errorOccurred(error, message). The video widget is 316x178 and is
    positioned by the pane with the crop offset.
    """

    positionChanged = Signal(int)
    durationChanged = Signal(int)
    errorOccurred = Signal(object, str)

    def __init__(self, parent):
        super().__init__(parent)
        from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
        from PySide6.QtMultimediaWidgets import QVideoWidget

        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        self.video = QVideoWidget(parent)
        self.video.setFixedSize(VIDEO_W, FRAME_H)
        self.video.hide()
        self.player.setVideoOutput(self.video)
        self.player.positionChanged.connect(self.positionChanged.emit)
        self.player.durationChanged.connect(self.durationChanged.emit)
        self.player.errorOccurred.connect(self.errorOccurred.emit)

    def set_source(self, path: str) -> None:
        self.player.setSource(QUrl.fromLocalFile(path))

    def play(self) -> None:
        self.player.play()

    def pause(self) -> None:
        self.player.pause()

    def stop(self) -> None:
        self.player.stop()

    def set_position(self, ms: float) -> None:
        self.player.setPosition(int(ms))


def _default_media_factory(parent):
    """Create the real local player, or None when multimedia is missing.

    QtMultimedia can be absent (minimal install) or fail to start on a
    machine — either way the pane degrades to the still frame instead
    of crashing. Imported lazily so a machine without QtMultimedia
    still launches the app.
    """
    try:
        from player import MULTIMEDIA_OK

        if not MULTIMEDIA_OK:
            return None
        return _LocalMediaPlayer(parent)
    except Exception as exc:  # noqa: BLE001 - any failure means no playback
        log_event(f"preview: local media player unavailable: {exc}")
        return None


# ------------------------------------------------------------------ preview pane


class PreviewPane(QWidget):
    """The 9:16 preview frame: still poster + local Play/Pause.

    ``media_factory`` is injectable for tests (a fake media player
    records calls instead of creating a real QMediaPlayer — tests must
    never depend on a multimedia backend). The real player is only
    created on the first Play press, after a file is downloaded.
    """

    state_changed = Signal(bool)  # playing?
    progress_changed = Signal(float, float)  # current_s, duration_s
    error_occurred = Signal(str)

    def __init__(self, parent=None, media_factory=None):
        super().__init__(parent)
        self._media_factory = media_factory or _default_media_factory
        self._video_id: str | None = None
        self._local_file: str | None = None
        self._duration = 0.0
        self._duration_ms = 0
        self._position_ms = 0
        self._crop = "center"
        self._media = None  # created lazily on first Play
        self._playing = False
        self._unavailable = False
        self._poster_img: QImage | None = None
        self.setFixedSize(FRAME_W, FRAME_H)

        self.thumb_label = QLabel(self)
        self.thumb_label.setGeometry(0, 0, FRAME_W, FRAME_H)
        self.thumb_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.thumb_label.setText("9:16\npreview")
        self.thumb_label.setStyleSheet(
            "background: qlineargradient(160deg, #0E7490, #134E4A 60%, #0F766E);"
            "border: 1px solid rgba(45,212,191,0.4); border-radius: 12px; color: #BFEDE4;"
        )
        self._badge = QLabel("9:16", self)
        self._badge.setGeometry(8, 8, 34, 20)
        self._badge.setStyleSheet(
            "background: #2DD4BF; color: #03211D; border-radius: 6px;"
            "font-size: 11px; font-weight: 800;"
        )
        self._badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._badge.raise_()

        # LUT badge (v1.4): shows which grade the preview is showing,
        # e.g. "LUT: Vivid". Hidden when no LUT is active.
        self.lut_badge = QLabel(self)
        self.lut_badge.setGeometry(6, FRAME_H - 26, 88, 20)
        self.lut_badge.setStyleSheet(
            "background: rgba(3,22,27,0.75); color: #5EEAD4; border: 1px solid"
            " rgba(45,212,191,0.5); border-radius: 6px; font-size: 10px;"
            " font-weight: 700;"
        )
        self.lut_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lut_badge.hide()
        self.lut_badge.raise_()

        # Play/Pause overlay — plays the DOWNLOADED file (v1.4.12).
        # Disabled until the download exists: the old YouTube embed
        # could not play H.264 at all, so "play before download" was
        # a promise the app could never keep.
        self.play_btn = QPushButton("▶", self)
        self.play_btn.setObjectName("previewplay")
        self.play_btn.setFixedSize(46, 46)
        self.play_btn.move((FRAME_W - 46) // 2, (FRAME_H - 46) // 2)
        self.play_btn.setStyleSheet(
            "background: rgba(45,212,191,0.85); color: #03211D; border: none;"
            "border-radius: 23px; font-size: 18px; font-weight: 800;"
        )
        self.play_btn.setEnabled(False)
        self.play_btn.setToolTip("Paste a YouTube link first")
        self.play_btn.clicked.connect(self.toggle)
        self.play_btn.raise_()

    # ------------------------------------------------------------ public API
    @property
    def video_id(self) -> str | None:
        return self._video_id

    @property
    def local_file(self) -> str | None:
        return self._local_file

    @property
    def is_playing(self) -> bool:
        return self._playing

    @property
    def playback_available(self) -> bool:
        """False only when the media player cannot be used on this machine."""
        return not self._unavailable

    def set_video(self, video_id: str | None, duration_s: float = 0.0) -> None:
        """A new video was loaded (Paste/Continue). (Re)arms the Play button.

        A different video clears the downloaded file: Play stays
        disabled until the new video is downloaded. Re-arming the same
        video keeps the file, so the button stays enabled.
        """
        if video_id != self._video_id:
            self.stop()
            self._local_file = None
        self._video_id = video_id
        self._duration = float(duration_s or 0)
        if not video_id:
            self.play_btn.setEnabled(False)
            self.play_btn.setToolTip("Paste a YouTube link first")
            return
        if self._unavailable:
            self.play_btn.setEnabled(False)
            self.play_btn.setToolTip(
                "In-app playback is not available on this system — "
                "open the clip in your default player instead."
            )
            return
        if self._local_file and Path(self._local_file).is_file():
            self.play_btn.setEnabled(True)
            self.play_btn.setToolTip("Play preview in 9:16")
        else:
            self.play_btn.setEnabled(False)
            self.play_btn.setToolTip(
                "Preview plays after the download — press START AUTO UPLOAD"
            )

    def set_local_file(self, path: str | None) -> None:
        """The video was downloaded — Play can now play the local file."""
        self._local_file = path or None
        if not self._video_id:
            return
        if self._local_file and Path(self._local_file).is_file():
            self.play_btn.setEnabled(True)
            self.play_btn.setToolTip("Play preview in 9:16")
        elif self._local_file:
            self.play_btn.setEnabled(False)
            self.play_btn.setToolTip(
                "The downloaded video was deleted after upload — "
                "preview is no longer available."
            )
        else:
            self.play_btn.setEnabled(False)
            self.play_btn.setToolTip(
                "Preview plays after the download — press START AUTO UPLOAD"
            )

    def set_thumbnail(self, img: QImage) -> None:
        """Poster image (GUI thread only — QPixmap is GUI-thread-only).

        The poster is the thumbnail or a real extracted frame; it is
        sliced to the current crop before display (see
        crop_frame_image), so the still frame shows exactly the slice
        the cut will use.
        """
        if img is not None and not img.isNull():
            self._poster_img = img
            self._show_poster()

    def _show_poster(self) -> None:
        if self._poster_img is None or self._poster_img.isNull():
            return
        cropped = crop_frame_image(self._poster_img, self._crop)
        self.thumb_label.setPixmap(QPixmap.fromImage(cropped))

    def set_crop(self, pos: str) -> None:
        """Left/Center/Right — repositions the playing video, re-slices the poster."""
        self._crop = pos
        if self._media is not None:
            self._media.video.setGeometry(
                CROP_OFFSETS.get(pos, CROP_OFFSETS["center"]), 0, VIDEO_W, FRAME_H
            )
        self._show_poster()

    def set_lut_badge(self, name: str | None) -> None:
        """Show which LUT the preview poster is graded with (v1.4).

        ``name`` is the preset/custom label ("Vivid", "Cinematic",
        "my-look", ...) or None to hide the badge.
        """
        if name:
            self.lut_badge.setText(f"LUT: {name}")
            self.lut_badge.show()
        else:
            self.lut_badge.hide()

    def toggle(self) -> None:
        if self._playing:
            self.pause()
        else:
            self.play()

    def play(self) -> None:
        if not self._video_id or self._unavailable or not self._local_file:
            return
        if not Path(self._local_file).is_file():
            self.play_btn.setEnabled(False)
            self.play_btn.setToolTip(
                "The downloaded video was deleted after upload — "
                "preview is no longer available."
            )
            self.error_occurred.emit(
                "Preview unavailable: the downloaded video was deleted "
                "after upload."
            )
            log_event("preview: local file missing at Play")
            return
        if self._media is None:
            self._media = self._media_factory(self)
            if self._media is None:
                self._unavailable = True
                self.play_btn.setEnabled(False)
                self.play_btn.setToolTip(
                    "In-app playback is not available on this system — "
                    "open the clip in your default player instead."
                )
                self.error_occurred.emit(
                    "Preview playback unavailable: the media player could "
                    "not start on this system. The video will still upload "
                    "after START."
                )
                log_event("preview: local media player creation failed")
                return
            self._media.positionChanged.connect(self._on_media_position)
            self._media.durationChanged.connect(self._on_media_duration)
            self._media.errorOccurred.connect(self._on_media_error)
            self._media.set_source(self._local_file)
            log_event(
                f"preview: playing local file {self._local_file} (crop {self._crop})"
            )
        self._media.video.setGeometry(
            CROP_OFFSETS.get(self._crop, CROP_OFFSETS["center"]), 0, VIDEO_W, FRAME_H
        )
        self._media.video.show()
        self._media.video.raise_()
        self._badge.raise_()
        self.lut_badge.raise_()
        self.play_btn.raise_()
        self._media.play()
        self._set_playing(True)

    def pause(self) -> None:
        if self._media is not None:
            self._media.pause()
        self._set_playing(False)

    def seek(self, seconds: float) -> None:
        """Jump to a time (from the seek slider). No-op until playing."""
        if self._media is not None:
            self._media.set_position(max(0.0, float(seconds)) * 1000)

    def stop(self) -> None:
        """Hide the player and show the still poster again."""
        if self._media is not None:
            self._media.stop()
            self._media.video.hide()
        self._set_playing(False)

    # ------------------------------------------------------------ internals
    def _set_playing(self, playing: bool) -> None:
        if self._playing == playing:
            return
        self._playing = playing
        self.play_btn.setText("❚❚" if playing else "▶")
        self.play_btn.setToolTip("Pause preview" if playing else "Play preview in 9:16")
        self.state_changed.emit(playing)

    def _on_media_position(self, ms: int) -> None:
        self._position_ms = int(ms)
        duration = self._duration_ms / 1000.0 if self._duration_ms > 0 else self._duration
        if duration > 0:
            self.progress_changed.emit(self._position_ms / 1000.0, duration)

    def _on_media_duration(self, ms: int) -> None:
        self._duration_ms = int(ms)
        if self._duration_ms > 0:
            self.progress_changed.emit(
                self._position_ms / 1000.0, self._duration_ms / 1000.0
            )

    def _on_media_error(self, error, message: str) -> None:
        # Never leave a dead frame: hide the player (the still poster
        # is underneath it), and report the REAL reason. The old code
        # blamed "embedding is disabled" for every failure — that
        # mislabel hid the H.264 codec problem for months.
        if self._media is not None:
            self._media.video.hide()
        self._set_playing(False)
        self.play_btn.setEnabled(False)
        self.play_btn.setToolTip(
            "This video can't play in the built-in player — "
            "the still frame above still shows the crop."
        )
        reason = (message or "unsupported video format").strip()
        msg = (
            f"Preview can't play this video here ({reason}). "
            "The still frame above shows the crop — "
            "it will still upload after START."
        )
        self.error_occurred.emit(msg)
        log_event(f"preview: local playback error — {reason}")
