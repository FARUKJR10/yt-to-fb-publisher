"""Preview playback — play the YouTube video inside the 9:16 preview frame.

Why an embedded YouTube player (Qt WebEngine) instead of the downloaded
file: the owner pastes a link and expects the preview to PLAY right
there, before any download exists. The download only happens after he
presses START AUTO UPLOAD, so "play the downloaded file" would leave
the Play button dead exactly in the moment he complained about
("PREVIEW TE VIDEO PLAY HOSSE NA"). The embed plays the same video
straight after Paste/Continue, and the Left/Center/Right crop is
applied live by positioning the 16:9 player inside the 9:16 frame.

The video itself is never downloaded for the preview — the embed
streams it from YouTube, exactly like watching it in a browser.

Robustness notes:
- The WebEngine view is created LAZILY on the first Play press, never
  at startup, so a machine without WebEngine still launches fine.
- If WebEngine cannot be imported/created, or the video blocks
  embedding (YouTube error 101/150), the Play button is disabled with
  a tooltip explaining why, and the static thumbnail stays. Nothing
  crashes; the upload flow is unaffected.
- Play/Pause/seek go through the YouTube IFrame API (playerVars
  autoplay=1); the seek slider polls the player every 500 ms for
  current time / duration, so the progress is real, never faked.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

from PySide6.QtCore import Qt, QTimer, Signal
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
# so a bad id degrades to YouTube's own error frame instead of a crash.
_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,20}$")

# Player states from the YouTube IFrame API.
STATE_ENDED = 0
STATE_PLAYING = 1
STATE_PAUSED = 2
STATE_UNSTARTED = -1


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


def build_embed_html(video_id: str, crop: str) -> str:
    """Full HTML page for the embedded YouTube player.

    The 16:9 player is 316x178 inside a 100x178 viewport; ``#wrap`` is
    shifted left per the crop so the frame shows the left / centre /
    right slice of the video. The page exposes window.__previewState(),
    __previewPlay(), __previewPause(), __previewSeek(s) and
    __previewCrop(left) for the Python side to drive.
    """
    offset = CROP_OFFSETS.get(crop, CROP_OFFSETS["center"])
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><style>
html,body{{margin:0;padding:0;background:#000;overflow:hidden;height:100%}}
#wrap{{position:absolute;top:0;left:{offset}px;width:{VIDEO_W}px;height:{FRAME_H}px}}
#player{{width:{VIDEO_W}px;height:{FRAME_H}px}}
#err{{display:none;position:absolute;inset:0;color:#A7D8CF;background:#062A31;
  font:13px sans-serif;padding:52px 10px;text-align:center}}
</style></head><body>
<div id="wrap"><div id="player"></div></div>
<div id="err"></div>
<script src="https://www.youtube.com/iframe_api"></script>
<script>
var player=null; window.__ytError=0;
function onYouTubeIframeAPIReady(){{
  player=new YT.Player('player',{{videoId:'{video_id}',
    playerVars:{{autoplay:1,rel:0,modestbranding:1,playsinline:1}},
    events:{{onError:function(e){{
      window.__ytError=e.data;
      var m={{101:'embedding is disabled for this video',
             150:'embedding is disabled for this video',
             100:'video not found',5:'playback error'}}[e.data]||'playback error';
      var el=document.getElementById('err'); el.style.display='block';
      el.textContent='Preview unavailable: '+m+'. It will still upload after START.';
      document.getElementById('wrap').style.display='none';}}}}}});
}}
window.__previewState=function(){{
  if(!player||typeof player.getPlayerState!=='function')
    return {{state:-2,time:0,duration:0,error:window.__ytError}};
  return {{state:player.getPlayerState(),time:player.getCurrentTime()||0,
          duration:player.getDuration()||0,error:window.__ytError}};
}};
window.__previewPlay=function(){{ if(player) player.playVideo(); }};
window.__previewPause=function(){{ if(player) player.pauseVideo(); }};
window.__previewSeek=function(s){{ if(player) player.seekTo(s,true); }};
window.__previewCrop=function(left){{ document.getElementById('wrap').style.left=left+'px'; }};
</script></body></html>"""


def format_time(seconds: float) -> str:
    """m:ss, or h:mm:ss for videos over an hour."""
    s = max(0, int(seconds))
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


# ------------------------------------------------------------------ embed view


class _EmbedView:
    """Thin wrapper around a real QWebEngineView (created lazily)."""

    def __init__(self, parent: QWidget):
        from PySide6.QtCore import QUrl
        from PySide6.QtWebEngineWidgets import QWebEngineView

        self._url_cls = QUrl
        self.widget = QWebEngineView(parent)
        self.widget.setFixedSize(FRAME_W, FRAME_H)

    def load_html(self, html: str) -> None:
        self.widget.setHtml(html, self._url_cls("https://www.youtube.com/"))

    def run_js(self, code: str, callback=None) -> None:
        self.widget.page().runJavaScript(
            code, callback if callback is not None else (lambda _r: None)
        )


def _default_view_factory(parent: QWidget):
    """Create the real embed view, or None when WebEngine is unavailable."""
    try:
        return _EmbedView(parent)
    except Exception as exc:  # noqa: BLE001 - WebEngine missing/broken
        log_event(f"preview: WebEngine unavailable: {exc}")
        return None


# ------------------------------------------------------------------ preview pane


class PreviewPane(QWidget):
    """The 9:16 preview frame: thumbnail poster + Play/Pause + embed.

    ``view_factory`` is injectable for tests (a fake view records the
    HTML/JS instead of creating a real QWebEngineView — tests must never
    spin up Chromium). The real view is only created on the first Play.
    """

    state_changed = Signal(bool)  # playing?
    progress_changed = Signal(float, float)  # current_s, duration_s
    error_occurred = Signal(str)

    def __init__(self, parent=None, view_factory=None):
        super().__init__(parent)
        self._view_factory = view_factory or _default_view_factory
        self._video_id: str | None = None
        self._duration = 0.0
        self._crop = "center"
        self._view = None  # created lazily on first Play
        self._loaded = False
        self._playing = False
        self._unavailable = False
        self.setFixedSize(FRAME_W, FRAME_H)

        self.thumb_label = QLabel(self)
        self.thumb_label.setGeometry(0, 0, FRAME_W, FRAME_H)
        self.thumb_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.thumb_label.setText("9:16\npreview")
        self.thumb_label.setStyleSheet(
            "background: qlineargradient(160deg, #0E7490, #134E4A 60%, #0F766E);"
            "border: 1px solid rgba(45,212,191,0.4); border-radius: 12px; color: #BFEDE4;"
        )
        badge = QLabel("9:16", self)
        badge.setGeometry(8, 8, 34, 20)
        badge.setStyleSheet(
            "background: #2DD4BF; color: #03211D; border-radius: 6px;"
            "font-size: 11px; font-weight: 800;"
        )
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.raise_()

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

        # Play/Pause overlay — the control the owner was missing.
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

        self._poller = QTimer(self)
        self._poller.setInterval(500)
        self._poller.timeout.connect(self._poll)

    # ------------------------------------------------------------ public API
    @property
    def video_id(self) -> str | None:
        return self._video_id

    @property
    def is_playing(self) -> bool:
        return self._playing

    @property
    def playback_available(self) -> bool:
        """False only when WebEngine cannot be used on this machine."""
        return not self._unavailable

    def set_video(self, video_id: str | None, duration_s: float = 0.0) -> None:
        """A new video was loaded (Paste/Continue). (Re)arms the Play button."""
        self.stop()
        self._video_id = video_id
        self._duration = float(duration_s or 0)
        if not video_id:
            self.play_btn.setEnabled(False)
            self.play_btn.setToolTip("Paste a YouTube link first")
            return
        if self._unavailable:
            self.play_btn.setEnabled(False)
            self.play_btn.setToolTip(
                "Preview playback needs the built-in browser "
                "(Qt WebEngine) — not available on this system."
            )
            return
        self.play_btn.setEnabled(True)
        self.play_btn.setToolTip("Play preview in 9:16")

    def set_thumbnail(self, img: QImage) -> None:
        """Poster image (GUI thread only — QPixmap is GUI-thread-only)."""
        if img is not None and not img.isNull():
            self.thumb_label.setPixmap(
                QPixmap.fromImage(img).scaled(
                    FRAME_W, FRAME_H, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )

    def set_crop(self, pos: str) -> None:
        """Left/Center/Right — repositions the playing video live."""
        self._crop = pos
        if self._loaded and self._view is not None:
            self._view.run_js(
                f"window.__previewCrop({CROP_OFFSETS.get(pos, CROP_OFFSETS['center'])})"
            )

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
        if not self._video_id or self._unavailable:
            return
        if self._view is None:
            self._view = self._view_factory(self)
            if self._view is None:
                self._unavailable = True
                self.play_btn.setEnabled(False)
                self.play_btn.setToolTip(
                    "Preview playback needs the built-in browser "
                    "(Qt WebEngine) — not available on this system."
                )
                self.error_occurred.emit(
                    "Preview playback unavailable: the built-in browser "
                    "(Qt WebEngine) could not start on this system."
                )
                log_event("preview: WebEngine view creation failed")
                return
            self._view.widget.setGeometry(0, 0, FRAME_W, FRAME_H)
            self._view.widget.hide()
        if not self._loaded:
            self._view.load_html(build_embed_html(self._video_id, self._crop))
            self._loaded = True
            log_event(f"preview: playing video {self._video_id} (crop {self._crop})")
        else:
            self._view.run_js("window.__previewPlay()")
        self._view.widget.show()
        self._view.widget.raise_()
        self.play_btn.raise_()
        self._set_playing(True)
        self._poller.start()

    def pause(self) -> None:
        if self._view is not None and self._loaded:
            self._view.run_js("window.__previewPause()")
        self._set_playing(False)
        self._poller.stop()

    def seek(self, seconds: float) -> None:
        """Jump to a time (from the seek slider). No-op until playing."""
        if self._view is not None and self._loaded:
            self._view.run_js(f"window.__previewSeek({max(0.0, float(seconds))})")

    def stop(self) -> None:
        """Hide the player and stop polling (e.g. new link, window close)."""
        self._poller.stop()
        if self._view is not None:
            self._view.widget.hide()
        self._set_playing(False)
        self._loaded = False

    # ------------------------------------------------------------ internals
    def _set_playing(self, playing: bool) -> None:
        if self._playing == playing:
            return
        self._playing = playing
        self.play_btn.setText("❚❚" if playing else "▶")
        self.play_btn.setToolTip("Pause preview" if playing else "Play preview in 9:16")
        self.state_changed.emit(playing)

    def _poll(self) -> None:
        if self._view is None:
            return
        self._view.run_js("window.__previewState()", self._on_state)

    def _on_state(self, result) -> None:
        if not isinstance(result, dict):
            return
        if result.get("error"):
            self._poller.stop()
            self._set_playing(False)
            self.play_btn.setEnabled(False)
            self.play_btn.setToolTip(
                "This video can't be previewed here (embedding is off). "
                "It will still upload after START."
            )
            msg = (
                "Preview unavailable: embedding is disabled for this video. "
                "It will still upload after START."
            )
            self.error_occurred.emit(msg)
            log_event("preview: embed error — video blocks embedding")
            return
        duration = float(result.get("duration") or 0)
        current = float(result.get("time") or 0)
        state = result.get("state")
        if duration > 0:
            self.progress_changed.emit(current, duration)
        if state == STATE_PLAYING and not self._playing:
            self._set_playing(True)
        elif state in (STATE_PAUSED, STATE_ENDED, STATE_UNSTARTED) and self._playing:
            self._set_playing(False)
            if state == STATE_ENDED:
                self._poller.stop()
