"""Configuration for YT to FB Publisher-Faruk.

Single source of truth for paths, defaults and limits.
The app is PERSONAL use only: no Store, no subscription, no licence.
Target machines: Kali Linux, Lenovo IdeaPad 320, 3.6 GB RAM (the Linux
build) and Windows 10, Intel i3 6th gen (the Windows EXE build) — so
every default here is chosen to stay light.

Platform notes: Linux behaviour is unchanged. On Windows the config
dir is %APPDATA% and the cache dir %LOCALAPPDATA% (video work files
must not roam), and ffmpeg/ffprobe resolve to the bundled ffmpeg.exe /
ffprobe.exe shipped next to the EXE (see ffmpeg_exe()/ffprobe_exe()).
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

APP_NAME = "YT to FB Publisher-Faruk"
APP_SLUG = "yt-to-fb-publisher"
VERSION = "1.4.13"

IS_WINDOWS = sys.platform == "win32"

# ---------------------------------------------------------------- paths
# State lives under ~/.config on Linux, %APPDATA% on Windows (login
# session, queue, report log). Work files (downloads + cut parts) live
# under ~/.cache on Linux, %LOCALAPPDATA% on Windows and are deleted
# after a confirmed upload, so storage stays near zero.
if IS_WINDOWS:
    CONFIG_DIR = (
        Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
        / APP_SLUG
    )
    CACHE_DIR = (
        Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        / APP_SLUG
    )
else:
    CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / APP_SLUG
    CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / APP_SLUG

# The Qt WebEngine profile (Facebook login cookies) lives HERE.
# The auto-cleanup code is forbidden from touching this directory —
# see cleanup.py PROTECTED_DIRS and the explicit test for it.
WEBENGINE_PROFILE_DIR = CONFIG_DIR / "webengine"
STATE_FILE = CONFIG_DIR / "state.json"
DOWNLOADS_DIR = CACHE_DIR / "downloads"
PARTS_DIR = CACHE_DIR / "parts"

# ---------------------------------------------------------------- defaults
DEFAULT_PART_LENGTH_MIN = 10
MIN_PART_LENGTH_MIN = 5
MAX_PART_LENGTH_MIN = 30
PART_LENGTH_STEP_MIN = 5

# Video speed (v1.4): how many times faster the parts play.
# Fixed steps only — atempo chains are exact for these values.
SPEED_STEPS = (1.0, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0)
DEFAULT_SPEED = 1.0

# One part publishes per hour, in serial order (Part 1, Part 2, ...).
SCHEDULE_GAP_HOURS = 1.0

# Every part is exported 9:16 vertical for Facebook.
OUT_WIDTH = 1080
OUT_HEIGHT = 1920

# Crop position of the 9:16 window inside the 16:9 source frame.
CROP_LEFT = "left"
CROP_CENTER = "center"
CROP_RIGHT = "right"
CROP_POSITIONS = (CROP_LEFT, CROP_CENTER, CROP_RIGHT)
DEFAULT_CROP = CROP_CENTER

# ffmpeg: stay light on a 3.6 GB machine — few threads, fast preset.
FFMPEG_THREADS = 2
FFMPEG_PRESET = "veryfast"
FFMPEG_CRF = 23

# Thumbnail "Part N" overlay font (present on Debian/Kali).
FONT_FILE = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
# Windows fallback fonts for the same overlay (arialbd = Arial Bold).
WINDOWS_FONT_FILES = ("arialbd.ttf", "arial.ttf")


def app_base_dir() -> Path:
    """Directory holding the running code.

    PyInstaller one-folder build: the folder containing the EXE.
    (Bundled ffmpeg.exe / ffprobe.exe live in its ``_internal``
    subfolder — see _bundled_exe.) Run from source: the project root
    (this file's directory).
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _bundled_exe(name: str) -> Path | None:
    """A ``name`` binary shipped with the app, if any.

    PyInstaller 6 one-folder layout: the bootloader EXE sits at the
    bundle root and everything else — including extra binaries — lives
    in the ``_internal`` subfolder (sys._MEIPASS points there too).
    Check the EXE folder, then _internal, then _MEIPASS.
    """
    bases = [app_base_dir(), app_base_dir() / "_internal"]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        bases.append(Path(meipass))
    for base in bases:
        cand = base / name
        if cand.is_file():
            return cand
    return None


def ffmpeg_exe() -> str:
    """ffmpeg binary to run.

    Windows: the bundled ffmpeg.exe next to the EXE (frozen build),
    else the PATH name. Linux (v1.4.5): the SYSTEM ffmpeg first —
    on Kali it is the maintained apt build, and the bare name
    resolves via PATH at exec time. A ffmpeg binary bundled with the
    app is the fallback, for machines without ffmpeg installed.
    """
    if IS_WINDOWS:
        bundled = _bundled_exe("ffmpeg.exe")
        if bundled is not None:
            return str(bundled)
        return "ffmpeg.exe"
    if shutil.which("ffmpeg") is not None:
        return "ffmpeg"
    bundled = _bundled_exe("ffmpeg")
    if bundled is not None:
        return str(bundled)
    return "ffmpeg"


def ffprobe_exe() -> str:
    """ffprobe binary to run — same resolution as ffmpeg_exe()."""
    if IS_WINDOWS:
        bundled = _bundled_exe("ffprobe.exe")
        if bundled is not None:
            return str(bundled)
        return "ffprobe.exe"
    if shutil.which("ffprobe") is not None:
        return "ffprobe"
    bundled = _bundled_exe("ffprobe")
    if bundled is not None:
        return str(bundled)
    return "ffprobe"


def luts_dir() -> Path:
    """Directory holding the bundled .cube LUT files (v1.4).

    Source tree: <project root>/luts. PyInstaller one-folder build:
    the ``luts`` data folder lands in ``_internal/luts`` (see the spec).
    Falls back to <project root>/luts so a missing bundle still resolves
    to the source-tree path (resolve_lut then returns None if the file
    is not there — grading is optional, never fatal).
    """
    for base in (app_base_dir(), app_base_dir() / "_internal"):
        cand = base / "luts"
        if (cand / "vivid.cube").is_file():
            return cand
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        cand = Path(meipass) / "luts"
        if (cand / "vivid.cube").is_file():
            return cand
    return app_base_dir() / "luts"

# Gemini (BYOK — the owner pastes his own key in Settings).
GEMINI_MODEL = "gemini-2.0-flash"
GEMINI_MODEL_FALLBACK = "gemini-1.5-flash"
GEMINI_API_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
)
GEMINI_TIMEOUT_S = 30

# YouTube download: best 1080p MP4 (+ audio), merged to MP4.
YTDLP_FORMAT = (
    "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/"
    "bestvideo[height<=1080]+bestaudio/"
    "best[height<=1080][ext=mp4]/best"
)

# YouTube download (v1.4.6): yt-dlp's socket timeout defaults to None
# — NO timeout at all — so a stalled connection to YouTube blocks
# forever inside urllib with no progress and no error: the owner saw
# "downloading..." hang forever on both Windows and Kali for the same
# video. Bound every read, retry a bounded number of times, and fail
# the job when no progress arrives for a long stretch instead of
# hanging forever (the partial file is kept, yt-dlp resumes it).
DOWNLOAD_SOCKET_TIMEOUT_S = 30
DOWNLOAD_RETRIES = 10
DOWNLOAD_NO_PROGRESS_TIMEOUT_S = 600  # 10 minutes without progress -> fail
DOWNLOAD_PROGRESS_LOG_EVERY_PCT = 5  # log one line per 5% (throttled)

# Facebook upload wait (v1.4.7): the old worker wait was a FIXED 15
# minutes for the browser to finish a part — an 11-minute 1080p part
# is several hundred MB, and on a slow connection Facebook needs
# longer than 15 minutes to accept + process it, so Parts 3 and 4 of
# the owner's 13-part job both died with "upload timed out" while the
# upload was still going. The wait is now stall-based instead: it
# lasts up to UPLOAD_MAX_WAIT_S as long as the browser keeps
# reporting steps (the encode heartbeat reports every 60 s), and
# fails only when nothing has been heard for UPLOAD_STALL_S (a stuck
# composer or a lost JS callback) or when the absolute cap is hit.
UPLOAD_MAX_WAIT_S = 2 * 60 * 60  # 2 hours absolute cap per part
UPLOAD_STALL_S = 20 * 60  # 20 minutes without a browser step -> stalled
UPLOAD_WAIT_POLL_S = 30  # wait slice while watching for the result
SLOT_WAIT_POLL_S = 30  # slot wait re-read slice (Upload Now wakes it)
UPLOAD_ENCODE_WAIT_S = 900  # 15 min for Facebook's "video ready" state

FACEBOOK_HOME_URL = "https://www.facebook.com/"
FACEBOOK_PAGES_BOOKMARK_URL = "https://www.facebook.com/bookmarks/pages/"


def ensure_dirs() -> None:
    """Create the config/cache directories (idempotent)."""
    for d in (CONFIG_DIR, WEBENGINE_PROFILE_DIR, DOWNLOADS_DIR, PARTS_DIR):
        d.mkdir(parents=True, exist_ok=True)
