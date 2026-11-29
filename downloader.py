"""YouTube download via yt-dlp — no Qt, subprocess-free (Python API).

Downloads the full video in high quality (best 1080p MP4 + audio,
merged to MP4) plus the main thumbnail. One video at a time, sequential
— the job engine never runs two downloads in parallel.

v1.4.6 — the download hang. The owner pasted a link and the job sat
at "downloading..." FOREVER on both Windows and Kali, no parts ever
created, no error anywhere. Root cause, verified against the
installed yt-dlp 2026.11.23 source: the app never set
``socket_timeout``, and yt-dlp's default is None — NO timeout at all
(``options.py``: ``default=None``; it maps to the request ``timeout``
in ``YoutubeDL.py``). A stalled TCP connection to YouTube then blocks
forever inside urllib: no progress hook fires, no exception is ever
raised, so yt-dlp's retry loop (which only triggers on a raised
``TransportError``) never runs either. The v1.4.2-style stderr-pipe
deadlock does NOT apply here — the downloader uses the Python API
(no subprocess at all) and yt-dlp's own ffmpeg postprocessor uses
``subprocess.run``/``communicate()``, which drains both pipes.

The fix has three layers, so a stall can no longer hang forever:
1. ``socket_timeout`` (30 s) + ``retries`` (10) in the yt-dlp options
   — a stalled read fails fast and is retried a bounded number of
   times, then raises a real DownloadError.
2. A no-progress watchdog: the download runs in a daemon thread and
   the caller watches the progress-hook clock — no progress for
   ``DOWNLOAD_NO_PROGRESS_TIMEOUT_S`` (10 min) raises
   ``DownloadTimeoutError`` with a clear message. The partial file
   is KEPT (yt-dlp resumes it on the next attempt).
3. Progress is logged (throttled, one line per 5%) plus the exact
   yt-dlp options at start, so the next hang is diagnosable from
   app.log instead of a silent "downloading...".
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from config import (
    DOWNLOAD_NO_PROGRESS_TIMEOUT_S,
    DOWNLOAD_PROGRESS_LOG_EVERY_PCT,
    DOWNLOAD_RETRIES,
    DOWNLOAD_SOCKET_TIMEOUT_S,
    DOWNLOADS_DIR,
    YTDLP_FORMAT,
    ffmpeg_exe,
)
from crashlog import log_event


class DownloadTimeoutError(RuntimeError):
    """Raised when a download makes no progress for the timeout."""


def _format_timeout(seconds: float) -> str:
    """Human duration for the timeout message ("10 minutes", "30 seconds")."""
    seconds = int(seconds)
    if seconds >= 60 and seconds % 60 == 0:
        minutes = seconds // 60
        return f"{minutes} minute{'s' if minutes != 1 else ''}"
    return f"{seconds} second{'s' if seconds != 1 else ''}"


def video_id_from_url(url: str) -> str:
    """The YouTube video id for ``url``, or "" when it cannot be parsed.

    watch?v=ID, youtu.be/ID, /shorts/ID and /embed/ID are covered.
    Used by the duplicate-link guard: the same video pasted as
    ``?v=abc123`` and ``?v=abc123&t=10s`` is the SAME video.
    """
    try:
        parsed = urlparse(url.strip())
    except (ValueError, AttributeError):
        return ""
    host = (parsed.netloc or "").lower()
    if "youtu.be" in host:
        return parsed.path.strip("/").split("/")[0]
    if "youtube.com" in host or "youtube-nocookie.com" in host:
        if parsed.path.startswith(("/shorts/", "/embed/", "/live/")):
            parts = parsed.path.strip("/").split("/")
            if len(parts) >= 2:
                return parts[1]
        qs = parse_qs(parsed.query)
        ids = qs.get("v") or []
        if ids:
            return ids[0]
    return ""


def normalize_video_url(url: str) -> str:
    """Identity key for duplicate detection: the video id when it
    parses, else the stripped URL itself."""
    return video_id_from_url(url) or url.strip()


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
        # v1.4.6: a stalled connection must fail fast instead of
        # blocking forever (yt-dlp's socket_timeout default is None —
        # no timeout at all). Retries are bounded; a persistently
        # dead connection raises DownloadError instead of hanging.
        "socket_timeout": DOWNLOAD_SOCKET_TIMEOUT_S,
        "retries": DOWNLOAD_RETRIES,
        # Keep the partial file so a timed-out download resumes
        # instead of starting over from zero.
        "continuedl": True,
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


def _ydl_command_line(url: str, opts: dict) -> str:
    """The equivalent yt-dlp CLI for the log (the app uses the Python
    API, so no real argv exists — this is the diagnosable equivalent,
    labelled as such in the log line)."""
    return (
        "yt-dlp (Python API; equivalent CLI) "
        f"--format '{opts['format']}' --merge-output-format mp4 "
        f"--no-playlist --write-thumbnail "
        f"--socket-timeout {opts['socket_timeout']} "
        f"--retries {opts['retries']} --continuedl '{url}'"
    )


def download_video(
    url: str,
    out_dir: str | Path = DOWNLOADS_DIR,
    progress_cb=None,
    no_progress_timeout_s: float = DOWNLOAD_NO_PROGRESS_TIMEOUT_S,
    log_fn=None,
) -> dict:
    """Download ``url``. Returns info: title, duration, file, thumbnail.

    The yt-dlp call runs in a daemon thread while this thread watches
    the progress-hook clock: if no progress arrives for
    ``no_progress_timeout_s`` (default 10 minutes), the job fails
    with ``DownloadTimeoutError`` ("Download timed out — no progress
    for 10 minutes") instead of hanging forever. The partial file is
    kept for resume. Raises the underlying yt-dlp error on failure —
    the caller records it in the report and moves on.
    """
    import yt_dlp

    log = log_fn or log_event
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    last_progress = [time.monotonic()]
    last_logged_pct = [-1]
    cancelled = threading.Event()

    def tracking_hook(hook: dict) -> None:
        # A zombie thread from a timed-out download must never touch
        # the (already failed) job's state again.
        if cancelled.is_set():
            return
        last_progress[0] = time.monotonic()
        status = hook.get("status")
        if status == "finished":
            log(f"download finished: {hook.get('filename', '')} — merging…")
        elif status == "downloading":
            total = hook.get("total_bytes") or hook.get("total_bytes_estimate")
            done = hook.get("downloaded_bytes") or 0
            pct = int(done / total * 100) if total else 0
            if pct >= last_logged_pct[0] + DOWNLOAD_PROGRESS_LOG_EVERY_PCT:
                last_logged_pct[0] = pct
                speed = hook.get("speed")
                speed_txt = f" @ {speed / 1024:.0f} KiB/s" if speed else ""
                total_txt = f"{done}/{total}" if total else f"{done} bytes"
                log(f"download {pct}% — {total_txt}{speed_txt}")
        if progress_cb is not None:
            progress_cb(hook)

    opts = build_ydl_opts(out_dir, tracking_hook)
    log(f"download start: {_ydl_command_line(url, opts)}")

    result: dict = {}
    errors: list[BaseException] = []

    def _run() -> None:
        try:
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
            result.update(
                {
                    "video_id": info.get("id", ""),
                    "title": info.get("title", ""),
                    "duration": float(info.get("duration") or 0),
                    "webpage_url": info.get("webpage_url", url),
                    "filepath": str(filepath),
                    "thumbnail": str(thumb) if thumb else (info.get("thumbnail") or ""),
                }
            )
        except BaseException as exc:  # noqa: BLE001 - re-raised by the caller
            errors.append(exc)

    thread = threading.Thread(target=_run, daemon=True, name="yt-dlp-download")
    thread.start()
    while True:
        thread.join(timeout=0.5)
        if not thread.is_alive():
            break
        if time.monotonic() - last_progress[0] > no_progress_timeout_s:
            # The download thread is stuck (stalled connection, hung
            # merge, …). It is a daemon thread: it dies on its own
            # once yt-dlp's socket timeout fires, and the cancelled
            # flag stops its progress hook from touching the job.
            cancelled.set()
            msg = (
                "Download timed out — no progress for "
                f"{_format_timeout(no_progress_timeout_s)}"
            )
            log(
                f"download TIMEOUT: {url} — {msg}; "
                "partial file kept for resume, job failed"
            )
            raise DownloadTimeoutError(msg)
    if errors:
        exc = errors[0]
        log(f"download FAILED: {url} — {type(exc).__name__}: {exc}")
        raise exc
    log(
        f"download OK: {result.get('title', '')} "
        f"({result.get('duration', 0):.0f}s) -> {result.get('filepath', '')}"
    )
    return result


def _find_thumbnail(out_dir: Path, video_id: str) -> Path | None:
    for ext in (".jpg", ".png", ".webp"):
        cand = out_dir / f"{video_id}{ext}"
        if cand.exists():
            return cand
    return None


def extract_info(url: str) -> dict:
    """Title/duration without downloading (used to validate a pasted link).

    Same socket timeout as the download: a stalled page fetch used to
    block this call forever too (the UI showed "Reading video info…"
    and never came back).
    """
    import yt_dlp

    with yt_dlp.YoutubeDL(
        {
            "quiet": True,
            "no_warnings": True,
            "socket_timeout": DOWNLOAD_SOCKET_TIMEOUT_S,
            "retries": DOWNLOAD_RETRIES,
        }
    ) as ydl:
        info = ydl.extract_info(url, download=False)
    return {
        "video_id": info.get("id", ""),
        "title": info.get("title", ""),
        "duration": float(info.get("duration") or 0),
        "webpage_url": info.get("webpage_url", url),
        "thumbnail": info.get("thumbnail") or "",
    }
