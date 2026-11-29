"""Configuration for YT to FB Publisher-Faruk (Linux v1).

Single source of truth for paths, defaults and limits.
The app is PERSONAL use only: no Store, no subscription, no licence.
Target machine: Kali Linux, Lenovo IdeaPad 320, 3.6 GB RAM — so every
default here is chosen to stay light.
"""

from __future__ import annotations

import os
from pathlib import Path

APP_NAME = "YT to FB Publisher-Faruk"
APP_SLUG = "yt-to-fb-publisher"
VERSION = "1.3.0"

# ---------------------------------------------------------------- paths
# State lives under ~/.config (login session, queue, report log).
# Work files (downloads + cut parts) live under ~/.cache and are deleted
# after a confirmed upload, so storage stays near zero.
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

FACEBOOK_HOME_URL = "https://www.facebook.com/"
FACEBOOK_PAGES_BOOKMARK_URL = "https://www.facebook.com/bookmarks/pages/"


def ensure_dirs() -> None:
    """Create the config/cache directories (idempotent)."""
    for d in (CONFIG_DIR, WEBENGINE_PROFILE_DIR, DOWNLOADS_DIR, PARTS_DIR):
        d.mkdir(parents=True, exist_ok=True)
