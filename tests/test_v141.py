"""v1.4.1 — quote the escaped filter paths (Windows cut failure).

v1.4.0 shipped lut3d/drawtext filter values with the drive colon
escaped but UNQUOTED (``lut3d=file=C\\:/...``). ffmpeg's filter
parser rejects that form — "[AVFilterGraph] No option name near
'/...'" — so every part failed to cut on Windows with the misleading
"Error opening output file ... Invalid argument". The quoted form
(``lut3d=file='C\\:/...'``) parses fine; proven with the real
bundled Windows ffmpeg.exe. These tests pin the quoted form in
strings AND on real ffmpeg.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

import config
from ffmpeg_cmd import (
    build_cut_command,
    build_thumbnail_command,
    lut_filter,
    thumbnail_filter,
)

ROOT = Path(__file__).resolve().parent.parent
LUTS_DIR = ROOT / "luts"

# The owner's exact failing shape: a Windows path with a drive colon
# AND spaces (C:\Users\Md Faruk Ahmed\...).
WIN_LUT = (
    r"C:\Users\Md Faruk Ahmed\AppData\Local\yt-to-fb-publisher"
    r"\luts\cinematic.cube"
)
WIN_LUT_QUOTED = (
    "lut3d=file='C\\:/Users/Md Faruk Ahmed/AppData/Local/"
    "yt-to-fb-publisher/luts/cinematic.cube'"
)


# ------------------------------------------------------------------ lut_filter


def test_lut_filter_windows_path_quoted_and_escaped():
    assert lut_filter(WIN_LUT) == WIN_LUT_QUOTED


def test_lut_filter_linux_path_quoted_too():
    assert lut_filter("/home/faruk/luts/vivid.cube") == (
        "lut3d=file='/home/faruk/luts/vivid.cube'"
    )


def test_lut_filter_single_quote_escaped_inside_quotes():
    assert lut_filter("/tmp/it's/lut.cube") == (
        "lut3d=file='/tmp/it\\'s/lut.cube'"
    )


# ------------------------------------------------------------------ thumbnail_filter


def test_thumbnail_filter_windows_font_quoted():
    vf = thumbnail_filter(2, r"C:\Windows\Fonts\arial.ttf")
    assert "fontfile='C\\:/Windows/Fonts/arial.ttf'" in vf
    assert "Part 2" in vf


def test_thumbnail_filter_linux_font_quoted():
    vf = thumbnail_filter(2)
    assert (
        "fontfile='/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf'"
        in vf
    )


def test_thumbnail_filter_font_single_quote_escaped():
    vf = thumbnail_filter(2, "/tmp/it's/font.ttf")
    assert "fontfile='/tmp/it\\'s/font.ttf'" in vf


def test_thumbnail_filter_lut_and_font_both_quoted():
    vf = thumbnail_filter(
        3,
        r"C:\Windows\Fonts\arialbd.ttf",
        lut_path=WIN_LUT,
    )
    assert WIN_LUT_QUOTED in vf
    assert "fontfile='C\\:/Windows/Fonts/arialbd.ttf'" in vf
    # LUT before drawtext: the photo is graded, the label stays clean.
    assert vf.index("lut3d") < vf.index("drawtext")


# ------------------------------------------------------------------ real ffmpeg


def _probe_dims(path):
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height",
         "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True,
    )
    w, h = r.stdout.strip().split(",")
    return int(w), int(h)


def _make_source_video(tmp_path):
    """2s 1280x720 test video WITH audio (the cut encodes aac)."""
    src = tmp_path / "src.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error",
         "-f", "lavfi", "-i", "testsrc=size=1280x720:rate=30:duration=2",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
         "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p",
         "-c:a", "aac", str(src)],
        check=True,
    )
    return src


def _space_lut(tmp_path):
    """A real .cube under a SPACE-containing directory path."""
    d = tmp_path / "my dir with spaces"
    d.mkdir()
    lut = d / "cinematic.cube"
    shutil.copy(LUTS_DIR / "cinematic.cube", lut)
    return lut


def test_real_cut_with_lut_under_space_path(tmp_path):
    # The owner's exact failure, replayed on real ffmpeg: LUT under
    # a space-containing path, speed 1.0 — must exit 0 and produce a
    # valid 1080x1920 part.
    src = _make_source_video(tmp_path)
    out = tmp_path / "part1.mp4"
    cmd = build_cut_command(
        src, 0, 2, "center", out, speed=1.0, lut_path=_space_lut(tmp_path),
    )
    vf = cmd[cmd.index("-vf") + 1]
    assert "lut3d=file='" in vf  # quoted, not the old unquoted form
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr[-2000:]
    assert out.is_file() and out.stat().st_size > 0
    assert _probe_dims(out) == (config.OUT_WIDTH, config.OUT_HEIGHT)


def test_real_cut_without_lut_still_works(tmp_path):
    src = _make_source_video(tmp_path)
    out = tmp_path / "part1.mp4"
    cmd = build_cut_command(src, 0, 2, "center", out, speed=1.0)
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr[-2000:]
    assert _probe_dims(out) == (config.OUT_WIDTH, config.OUT_HEIGHT)


def _make_still(tmp_path):
    still = tmp_path / "still.png"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
         "-i", "color=c=0x204080:size=1280x720:duration=0.1",
         "-frames:v", "1", str(still)],
        check=True,
    )
    return still


def test_real_thumbnail_with_quoted_fontfile(tmp_path):
    # The drawtext fontfile is quoted too (same Windows failure as
    # the LUT path): real ffmpeg must accept it and emit 1080x1920.
    font = config.FONT_FILE
    assert Path(font).is_file(), "DejaVu Bold missing on this VM"
    still = _make_still(tmp_path)
    out = tmp_path / "thumb12.jpg"
    cmd = build_thumbnail_command(
        still, 12, out, font_file=font, lut_path=_space_lut(tmp_path),
    )
    vf = cmd[cmd.index("-vf") + 1]
    assert "fontfile='" in vf
    assert "lut3d=file='" in vf
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr[-2000:]
    assert out.is_file() and out.stat().st_size > 0
    assert _probe_dims(out) == (config.OUT_WIDTH, config.OUT_HEIGHT)
