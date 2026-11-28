"""ffmpeg/ffprobe command construction — pure functions, no Qt.

Every part is exported 9:16 vertical (1080x1920) for Facebook: the 16:9
source frame is cropped to a 9:16 window (Left / Center / Right, chosen
by the owner in preview frame selection) and then scaled to 1080x1920.
Commands are built as argv lists (no shell) so filenames are safe.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from config import (
    FFMPEG_CRF,
    FFMPEG_PRESET,
    FFMPEG_THREADS,
    FONT_FILE,
    OUT_HEIGHT,
    OUT_WIDTH,
)

# ---------------------------------------------------------------- crop
# crop=ih*9/16:ih:x:0  — window height = full frame height, window width
# = height * 9/16 (a 9:16 slice of the frame). x picks the slice:
#   left   -> 0
#   center -> (iw-ow)/2
#   right  -> iw-ow


def crop_filter(position: str) -> str:
    """ffmpeg crop filter for the 9:16 window at ``position``."""
    if position == "left":
        x = "0"
    elif position == "right":
        x = "iw-ow"
    elif position == "center":
        x = "(iw-ow)/2"
    else:
        raise ValueError(f"unknown crop position: {position!r}")
    return f"crop=ih*9/16:ih:{x}:0"


def vertical_filter(position: str) -> str:
    """Full video filter: 9:16 crop, then scale to 1080x1920."""
    return f"{crop_filter(position)},scale={OUT_WIDTH}:{OUT_HEIGHT}"


# ---------------------------------------------------------------- commands

def build_cut_command(
    input_path: str | Path,
    start_s: float,
    duration_s: float,
    crop_position: str,
    output_path: str | Path,
) -> list[str]:
    """ffmpeg argv: cut one part and convert it to 9:16 1080x1920.

    ``-ss`` before ``-i`` = fast keyframe seek; ``-t`` caps the part
    length; threads are capped so a 3.6 GB laptop stays responsive.
    """
    if duration_s <= 0:
        raise ValueError("duration must be > 0")
    return [
        "ffmpeg",
        "-y",
        "-ss",
        f"{start_s:.3f}",
        "-i",
        str(input_path),
        "-t",
        f"{duration_s:.3f}",
        "-vf",
        vertical_filter(crop_position),
        "-c:v",
        "libx264",
        "-preset",
        FFMPEG_PRESET,
        "-crf",
        str(FFMPEG_CRF),
        "-threads",
        str(FFMPEG_THREADS),
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-movflags",
        "+faststart",
        str(output_path),
    ]


def build_thumbnail_command(
    image_path: str | Path,
    part_no: int,
    output_path: str | Path,
    font_file: str = FONT_FILE,
) -> list[str]:
    """ffmpeg argv: 9:16 thumbnail with a "Part N" label overlaid.

    The main YouTube thumbnail is reused for every part; only the
    "Part N" text changes. If the font file is missing, the caller
    should fall back to a plain crop (see ``thumbnail_filter``).
    """
    return [
        "ffmpeg",
        "-y",
        "-i",
        str(image_path),
        "-vf",
        thumbnail_filter(part_no, font_file),
        "-frames:v",
        "1",
        str(output_path),
    ]


def thumbnail_filter(part_no: int, font_file: str = FONT_FILE) -> str:
    """9:16 crop + scale + "Part N" text box at the bottom."""
    text = f"Part {part_no}"
    drawtext = (
        f"drawtext=fontfile={font_file}:text='{text}':"
        "fontcolor=white:fontsize=96:box=1:boxcolor=black@0.6:"
        "boxborderw=24:x=(w-text_w)/2:y=h-220"
    )
    return f"{crop_filter('center')},scale={OUT_WIDTH}:{OUT_HEIGHT},{drawtext}"


# ---------------------------------------------------------------- probe

def run_ffmpeg_with_progress(cmd, total_s: float, progress_cb, timeout=None):
    """Run an ffmpeg cut command, calling ``progress_cb(pct)`` live.

    Adds ``-progress pipe:1`` so ffmpeg reports ``out_time_ms`` as it
    encodes; pct = encoded time / total part time. This is REAL progress
    (bytes/seconds actually encoded), not a timer animation. Returns an
    object with ``returncode`` and ``stderr`` like subprocess.run.
    """
    from types import SimpleNamespace

    if total_s <= 0:
        raise ValueError("total_s must be > 0")
    argv = list(cmd)
    # Insert the progress flags before the output path (last arg).
    argv[-1:-1] = ["-progress", "pipe:1", "-nostats"]
    proc = subprocess.Popen(
        argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    last_pct = -1
    try:
        # readline() (not `for line in proc.stdout`) so progress lines
        # arrive as ffmpeg writes them instead of waiting for a buffer.
        for line in iter(proc.stdout.readline, ""):
            line = line.strip()
            if line.startswith("out_time_ms="):
                try:
                    ms = float(line.split("=", 1)[1])
                except ValueError:
                    continue
                pct = max(0, min(100, int(ms / 1_000_000 / total_s * 100)))
                if pct != last_pct:
                    last_pct = pct
                    progress_cb(pct)
    finally:
        _, stderr = proc.communicate(timeout=timeout)
    if proc.returncode == 0 and last_pct < 100:
        progress_cb(100)
    return SimpleNamespace(returncode=proc.returncode, stderr=stderr or "")


def probe_duration(path: str | Path) -> float:
    """Video duration in seconds via ffprobe (raises on failure)."""
    cmd = [
        "ffprobe",
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_format",
        str(path),
    ]
    out = subprocess.run(cmd, capture_output=True, text=True, check=True)
    data = json.loads(out.stdout)
    return float(data["format"]["duration"])


def find_font() -> str | None:
    """Best available bold font for the thumbnail overlay, or None."""
    if Path(FONT_FILE).exists():
        return FONT_FILE
    return None
