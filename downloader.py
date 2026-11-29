"""YouTube download via yt-dlp — no Qt, subprocess-free (Python API).

Downloads the full video in high quality (best 1080p MP4 + audio,
merged to MP4) plus the main thumbnail. One video at a time, sequential
— the job engine never runs two downloads in parallel.
"""

from __future__ import annotations

from pathlib import Path

from config import DOWNLOADS_DIR, YTDLP_FORMAT, ffmpeg_exe


def build_ydl_opts(out_dir: str | Path, progress_cb=None) -> dict:
    """yt-dlp options for a single high-quality MP4 download."""
    out_dir = Path(out_dir)
    opts = {
        "format": YTDLP_FORMAT,
        "outtmpl": str(out_dir / "%(id)s.%(ext)s"),
        "writethumbnail": True,
        "merge_output_format": "mp4",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "progress_hooks": [progress_cb] if progress_cb else [],
        "postprocessors": [
            {"key": "FFmpegThumbnailsConvertor", "format": "jpg"},
        ],
    }
    # yt-dlp shells out to ffmpeg for the merge + thumbnail conversion.
    # When a bundled ffmpeg exists (Windows EXE), point yt-dlp at its
    # folder; otherwise leave it to PATH (Linux / dev runs).
    bundled = Path(ffmpeg_exe())
    if bundled.is_file():
        opts["ffmpeg_location"] = str(bundled.parent)
    return opts


def download_video(url: str, out_dir: str | Path = DOWNLOADS_DIR, progress_cb=None) -> dict:
    """Download ``url``. Returns info: title, duration, file, thumbnail.

    Raises the underlying yt-dlp error on failure — the caller records
    it in the report and moves on to the next queued link.
    """
    import yt_dlp

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    opts = build_ydl_opts(out_dir, progress_cb)
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
        filepath = Path(ydl.prepare_filename(info))
        # The merge may change the extension to .mp4; prefer the real file.
        if not filepath.exists():
            for ext in (".mp4", ".mkv", ".webm"):
                cand = filepath.with_suffix(ext)
                if cand.exists():
                    filepath = cand
                    break
        thumb = _find_thumbnail(out_dir, info.get("id", ""))
    return {
        "video_id": info.get("id", ""),
        "title": info.get("title", ""),
        "duration": float(info.get("duration") or 0),
        "webpage_url": info.get("webpage_url", url),
        "filepath": str(filepath),
        "thumbnail": str(thumb) if thumb else (info.get("thumbnail") or ""),
    }


def _find_thumbnail(out_dir: Path, video_id: str) -> Path | None:
    for ext in (".jpg", ".png", ".webp"):
        cand = out_dir / f"{video_id}{ext}"
        if cand.exists():
            return cand
    return None


def extract_info(url: str) -> dict:
    """Title/duration without downloading (used to validate a pasted link)."""
    import yt_dlp

    with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True}) as ydl:
        info = ydl.extract_info(url, download=False)
    return {
        "video_id": info.get("id", ""),
        "title": info.get("title", ""),
        "duration": float(info.get("duration") or 0),
        "webpage_url": info.get("webpage_url", url),
        "thumbnail": info.get("thumbnail") or "",
    }
