"""ffmpeg/ffprobe command construction — pure functions, no Qt.

Every part is exported 9:16 vertical (1080x1920) for Facebook: the 16:9
source frame is cropped to a 9:16 window (Left / Center / Right, chosen
by the owner in preview frame selection) and then scaled to 1080x1920.
Commands are built as argv lists (no shell) so filenames are safe.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
from pathlib import Path

from config import (
    FFMPEG_CRF,
    FFMPEG_PRESET,
    FFMPEG_THREADS,
    FONT_FILE,
    IS_WINDOWS,
    OUT_HEIGHT,
    OUT_WIDTH,
    WINDOWS_FONT_FILES,
    ffmpeg_exe,
    ffprobe_exe,
)
from lut import atempo_chain, speed_video_filter


def run_quiet(cmd, **kwargs):
    """subprocess.run that never flashes a console window on Windows.

    On Windows a plain subprocess.run of a console program (ffmpeg)
    pops a black console window on every cut — CREATE_NO_WINDOW
    suppresses it. On Linux this is a plain subprocess.run.
    """
    if IS_WINDOWS:
        kwargs.setdefault("creationflags", subprocess.CREATE_NO_WINDOW)
    return subprocess.run(cmd, **kwargs)


def escape_filter_path(path: str | Path) -> str:
    """Escape a file path for use inside an ffmpeg filter argument.

    ffmpeg's filter parser treats ':' as an option separator and '\\'
    as an escape character, so a Windows path like
    C:\\Windows\\Fonts\\arial.ttf must become C\\:/Windows/Fonts/arial.ttf
    (backslashes -> slashes, drive colon escaped). Linux paths pass
    through unchanged.
    """
    p = str(path).replace("\\", "/")
    if len(p) >= 2 and p[1] == ":":
        p = p[0] + "\\:" + p[2:]
    return p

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


def lut_filter(lut_path: str | Path) -> str:
    """ffmpeg lut3d filter for a .cube file.

    The path goes through escape_filter_path (a bare ':' inside a
    filter value breaks ffmpeg's filter parser — the same colon
    problem as the Windows font path), and a single quote is escaped
    too so a user-picked .cube under a path with "'" still works.

    The escaped path is wrapped in single quotes: ffmpeg's filter
    parser REJECTS the unquoted escaped-colon form
    (``lut3d=file=C\\:/...`` -> "No option name near '/...'"), while
    the quoted form (``lut3d=file='C\\:/...'``) parses fine — proven
    with the real Windows ffmpeg.exe (v1.4.1).
    """
    p = escape_filter_path(lut_path).replace("'", "\\'")
    return f"lut3d=file='{p}'"


# ---------------------------------------------------------------- commands

def build_cut_command(
    input_path: str | Path,
    start_s: float,
    duration_s: float,
    crop_position: str,
    output_path: str | Path,
    speed: float = 1.0,
    lut_path: str | Path | None = None,
) -> list[str]:
    """ffmpeg argv: cut one part and convert it to 9:16 1080x1920.

    ``-ss`` before ``-i`` = fast keyframe seek; ``-t`` caps the part
    length; threads are capped so a 3.6 GB laptop stays responsive.

    ``speed`` (v1.4): 1x–5x playback speed — video ``setpts`` + chained
    ``atempo`` (no filter at all at 1x). ``lut_path`` (v1.4): a .cube
    file applied with ``lut3d`` (None = no grading). Two ``-t`` caps:
    the input-side one stops reading at the source window end (without
    it, at 2x ffmpeg would read 1200s of source to fill a 600s output
    cap and the part would swallow the next part's content); the
    output-side one is the same cap in output time, harmless at speed.
    """
    if duration_s <= 0:
        raise ValueError("duration must be > 0")
    vf = vertical_filter(crop_position)
    setpts = speed_video_filter(speed)
    if setpts:
        vf += f",{setpts}"
    if lut_path:
        vf += f",{lut_filter(lut_path)}"
    argv = [
        ffmpeg_exe(),
        "-y",
        "-ss",
        f"{start_s:.3f}",
        "-t",
        f"{duration_s:.3f}",
        "-i",
        str(input_path),
        "-t",
        f"{duration_s:.3f}",
        "-vf",
        vf,
    ]
    chain = atempo_chain(speed)
    if chain:
        argv += ["-af", chain]
    argv += [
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
    return argv


def build_thumbnail_command(
    image_path: str | Path,
    part_no: int,
    output_path: str | Path,
    font_file: str = FONT_FILE,
    lut_path: str | Path | None = None,
) -> list[str]:
    """ffmpeg argv: 9:16 thumbnail with a "Part N" label overlaid.

    The main YouTube thumbnail is reused for every part; only the
    "Part N" text changes. If the font file is missing, the caller
    should fall back to a plain crop (see ``thumbnail_filter``).
    ``lut_path`` (v1.4): grades the thumbnail with the same LUT as the
    video, so the Facebook post thumbnail matches the graded video.
    """
    return [
        ffmpeg_exe(),
        "-y",
        "-i",
        str(image_path),
        "-vf",
        thumbnail_filter(part_no, font_file, lut_path),
        "-frames:v",
        "1",
        str(output_path),
    ]


def thumbnail_filter(
    part_no: int,
    font_file: str = FONT_FILE,
    lut_path: str | Path | None = None,
) -> str:
    """9:16 crop + scale + optional LUT grade + "Part N" text box.

    The LUT goes BEFORE drawtext, so the photo is graded but the
    "Part N" label stays clean white on black.
    """
    text = f"Part {part_no}"
    chain = f"{crop_filter('center')},scale={OUT_WIDTH}:{OUT_HEIGHT}"
    if lut_path:
        chain += f",{lut_filter(lut_path)}"
    # fontfile is single-quoted like the lut3d path: the unquoted
    # escaped-colon form (fontfile=C\:/...) is rejected by ffmpeg's
    # filter parser on Windows (v1.4.1). A "'" in the font path is
    # escaped so it survives inside the quotes.
    font = escape_filter_path(font_file).replace("'", "\\'")
    drawtext = (
        f"drawtext=fontfile='{font}':text='{text}':"
        "fontcolor=white:fontsize=96:box=1:boxcolor=black@0.6:"
        "boxborderw=24:x=(w-text_w)/2:y=h-220"
    )
    return f"{chain},{drawtext}"


def build_frame_command(
    input_path: str | Path,
    at_s: float,
    output_path: str | Path,
) -> list[str]:
    """ffmpeg argv: extract ONE still frame at ``at_s`` seconds.

    ``-ss`` before ``-i`` = fast keyframe seek (same as the cut
    command). Used for the local preview poster (v1.4.12): once the
    video is downloaded, the pane shows a REAL frame instead of the
    YouTube thumbnail.
    """
    return [
        ffmpeg_exe(),
        "-y",
        "-ss",
        f"{at_s:.3f}",
        "-i",
        str(input_path),
        "-frames:v",
        "1",
        str(output_path),
    ]


def extract_frame(
    input_path: str | Path,
    at_s: float,
    output_path: str | Path,
    runner=run_quiet,
) -> bool:
    """Extract one frame from ``input_path`` at ``at_s`` seconds.

    Returns True only when ffmpeg succeeded AND the output file
    exists. ``runner`` is injectable for tests (a fake that copies
    the file). A time past the end of the video fails (no frame) —
    callers that need a frame from a short video retry at 1 s.
    """
    res = runner(build_frame_command(input_path, at_s, output_path))
    return res.returncode == 0 and Path(output_path).is_file()


# ---------------------------------------------------------------- LUT preview

def build_lut_preview_command(
    image_path: str | Path,
    lut_path: str | Path,
    output_path: str | Path,
) -> list[str]:
    """ffmpeg argv: grade ONE still image with a .cube LUT (v1.4).

    Used for the live LUT preview: the thumbnail is graded with the
    exact same lut3d filter the cut uses, so the preview is WYSIWYG.
    """
    return [
        ffmpeg_exe(),
        "-y",
        "-i",
        str(image_path),
        "-vf",
        lut_filter(lut_path),
        "-frames:v",
        "1",
        str(output_path),
    ]


def grade_thumbnail(
    image_path: str | Path,
    lut_path: str | Path,
    output_path: str | Path,
    runner=run_quiet,
) -> bool:
    """Grade ``image_path`` with ``lut_path`` into ``output_path``.

    Returns True only when ffmpeg succeeded AND the output file exists.
    ``runner`` is injectable for tests (a fake that copies the file).
    """
    res = runner(build_lut_preview_command(image_path, lut_path, output_path))
    return res.returncode == 0 and Path(output_path).is_file()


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
    popen_kwargs: dict = {}
    if IS_WINDOWS:
        # No black console window flashing on every cut.
        popen_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    proc = subprocess.Popen(
        argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        **popen_kwargs,
    )
    # Drain stderr in a background thread while the main thread reads
    # stdout: stderr is a PIPE that nobody reads during the stdout
    # loop, so if ffmpeg floods it (per-frame warnings on a long
    # video) the OS pipe buffer fills, ffmpeg blocks writing stderr,
    # encoding stalls and readline() on stdout blocks forever — the
    # owner saw Part 1 stuck at "Cutting 0%" for 10 minutes (v1.4.2).
    # The drainer keeps the pipe empty so encoding can proceed; its
    # text is the returned stderr, in full — truncation stays the
    # caller's job (the engine keeps the last 500 chars in part.error).
    stderr_chunks: list[str] = []

    def _drain_stderr() -> None:
        try:
            for chunk in proc.stderr:
                stderr_chunks.append(chunk)
        except Exception:
            pass

    drainer = threading.Thread(target=_drain_stderr, daemon=True)
    drainer.start()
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
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise
        drainer.join(timeout=5)
    if proc.returncode == 0 and last_pct < 100:
        progress_cb(100)
    return SimpleNamespace(
        returncode=proc.returncode, stderr="".join(stderr_chunks)
    )


def probe_duration(path: str | Path) -> float:
    """Video duration in seconds via ffprobe (raises on failure)."""
    cmd = [
        ffprobe_exe(),
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_format",
        str(path),
    ]
    out = run_quiet(cmd, capture_output=True, text=True, check=True)
    data = json.loads(out.stdout)
    return float(data["format"]["duration"])


def find_font() -> str | None:
    """Best available bold font for the thumbnail overlay, or None.

    Linux: the DejaVu Bold shipped with Debian/Kali. Windows: Arial
    Bold, then plain Arial (both ship with every Windows 10 install).
    """
    if IS_WINDOWS:
        windir = Path(os.environ.get("SystemRoot", r"C:\Windows"))
        for name in WINDOWS_FONT_FILES:
            cand = windir / "Fonts" / name
            if cand.is_file():
                return str(cand)
        return None
    if Path(FONT_FILE).exists():
        return FONT_FILE
    return None
