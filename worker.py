"""Job engine — the sequential pipeline, one job at a time.

Pipeline (strictly sequential, never parallel):
    download -> Gemini metadata -> cut parts (ffmpeg, one at a time)
    -> per part, in order: wait until its 1-hour-apart slot, upload
       through the built-in browser, delete the part file ONLY on
       confirmed success -> delete the original download when all
       parts are done.

Lightweight: between scheduled uploads the worker thread SLEEPS
(``threading.Event.wait(timeout=...)``) — no polling loop, ~zero CPU
when idle. The browser (Qt WebEngine) lives in the GUI thread; the
engine hands the upload to it via a signal and waits for the result.
"""

from __future__ import annotations

import subprocess
import threading
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from config import DOWNLOADS_DIR, PARTS_DIR, SCHEDULE_GAP_HOURS
from cleanup import delete_files, plan_cleanup
from downloader import download_video
from ffmpeg_cmd import (
    build_cut_command,
    build_thumbnail_command,
    crop_filter,
    find_font,
    probe_duration,
)
from gemini_client import generate_metadata
from parts import (
    format_duration,
    next_whole_hour,
    part_count,
    part_windows,
    schedule_times,
)
from titles import build_description, build_part_title

try:
    from PySide6.QtCore import QObject, Signal

    QT_AVAILABLE = True
except ImportError:  # pragma: no cover - Qt not installed
    QT_AVAILABLE = False


# ------------------------------------------------------------------ data

@dataclass
class Part:
    no: int
    start_s: float
    end_s: float
    file: str = ""
    thumb: str = ""
    title: str = ""
    description: str = ""
    hashtags: str = ""
    status: str = "pending"  # pending|cutting|cut|uploading|scheduled|failed
    scheduled_at: str = ""
    published_url: str | None = None
    error: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Part":
        data = {"no": d["no"], "start_s": d["start_s"], "end_s": d["end_s"]}
        for k in (
            "file", "thumb", "title", "description", "hashtags",
            "status", "scheduled_at", "published_url", "error",
        ):
            if k in d:
                data[k] = d[k]
        return cls(**data)


@dataclass
class Job:
    id: str
    url: str
    title: str = ""
    duration_s: float = 0.0
    part_len_s: int = 600
    crop: str = "center"
    status: str = "queued"  # queued|downloading|cutting|uploading|done|done_with_errors|failed
    parts: list = field(default_factory=list)
    source_file: str = ""
    thumb_source: str = ""
    created_at: str = ""
    error: str | None = None

    def to_dict(self) -> dict:
        d = asdict(self)
        d["parts"] = [p.to_dict() if isinstance(p, Part) else p for p in self.parts]
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Job":
        parts = [Part.from_dict(p) if isinstance(p, dict) else p for p in d.get("parts", [])]
        data = {k: v for k, v in d.items() if k != "parts"}
        job = cls(**data)
        job.parts = parts
        return job


def build_parts_for_job(job: Job, short_title: str, description: str, hashtags: str) -> list[Part]:
    """Create the Part list for a job: windows + titles + 1h-apart slots."""
    windows = part_windows(job.duration_s, job.part_len_s)
    total = len(windows)
    start = next_whole_hour(datetime.now())
    slots = schedule_times(start, total, SCHEDULE_GAP_HOURS)
    parts: list[Part] = []
    for i, (s, e) in enumerate(windows):
        no = i + 1
        parts.append(
            Part(
                no=no,
                start_s=s,
                end_s=e,
                title=build_part_title(short_title, no),
                description=build_description(short_title, hashtags, no, total),
                hashtags=hashtags,
                scheduled_at=slots[i].isoformat(timespec="seconds"),
            )
        )
    return parts


# ------------------------------------------------------------------ engine

if QT_AVAILABLE:

    class JobEngine(QObject):
        """Runs the queue. Emits Qt signals; heavy work in a worker thread."""

        job_changed = Signal(object)  # Job
        part_changed = Signal(str, int)  # job_id, part_no
        log_entry = Signal(str, object, str, str, object, object)  # job, part, status, detail, url, err
        request_upload = Signal(object, object)  # page dict, part dict
        engine_idle = Signal()

        def __init__(
            self,
            state_store,
            *,
            downloader=download_video,
            metadata_fn=generate_metadata,
            runner=None,
        ):
            super().__init__()
            self.state = state_store
            self._downloader = downloader
            self._metadata_fn = metadata_fn
            self._runner = runner or (lambda cmd: subprocess.run(cmd, capture_output=True, text=True))
            self.jobs: list[Job] = []
            self._thread: threading.Thread | None = None
            self._stop = threading.Event()
            self._upload_event = threading.Event()
            self._upload_result: tuple[bool, str | None] = (False, "no result")
            self._selected_page: dict | None = None

        # ------------------------------------------------------------ public API
        def set_page(self, page: dict | None) -> None:
            self._selected_page = page

        def add_job(self, url: str, part_len_s: int = 600, crop: str = "center") -> Job:
            job = Job(
                id=uuid.uuid4().hex[:12],
                url=url.strip(),
                part_len_s=int(part_len_s),
                crop=crop,
                created_at=datetime.now().isoformat(timespec="seconds"),
            )
            self.jobs.append(job)
            self.state.upsert_job(job.to_dict())
            self._log(job, None, "queued", f"Link queued: {job.url}")
            self._ensure_running()
            return job

        def deliver_upload_result(self, ok: bool, url_or_error: str | None) -> None:
            """Slot: called (GUI thread) when the browser finishes a part."""
            self._upload_result = (ok, url_or_error)
            self._upload_event.set()

        def stop(self) -> None:
            self._stop.set()
            self._upload_event.set()

        # ------------------------------------------------------------ internals
        def _ensure_running(self) -> None:
            if self._thread is None or not self._thread.is_alive():
                self._stop.clear()
                self._thread = threading.Thread(target=self._run_queue, daemon=True)
                self._thread.start()

        def _log(self, job, part_no, status, detail="", url=None, error=None):
            self.state.add_report(job.id, part_no, status, detail, url, error)
            self.log_entry.emit(job.id, part_no, status, detail, url, error)

        def _save(self, job: Job) -> None:
            self.state.upsert_job(job.to_dict())
            self.job_changed.emit(job)

        def _run_queue(self) -> None:
            try:
                while not self._stop.is_set():
                    job = next((j for j in self.jobs if j.status in ("queued",)), None)
                    if job is None:
                        break
                    self._run_job(job)
            finally:
                self.engine_idle.emit()

        def _run_job(self, job: Job) -> None:
            try:
                self._download(job)
                if self._stop.is_set():
                    return
                self._cut_parts(job)
                if self._stop.is_set():
                    return
                self._upload_parts(job)
            except Exception as exc:  # download/metadata failure etc.
                job.status = "failed"
                job.error = str(exc)
                self._log(job, None, "failed", f"Job failed: {exc}", error=str(exc))
            self._save(job)

        # ------------------------------------------------------------ stages
        def _download(self, job: Job) -> None:
            job.status = "downloading"
            self._save(job)
            info = self._downloader(job.url, DOWNLOADS_DIR)
            job.title = info.get("title", "")
            job.duration_s = float(info.get("duration") or 0)
            job.source_file = info.get("filepath", "")
            job.thumb_source = info.get("thumbnail", "")
            if job.duration_s <= 0 and job.source_file:
                job.duration_s = probe_duration(job.source_file)
            if job.duration_s <= 0:
                raise RuntimeError("Could not determine video duration")
            self._log(
                job, None, "downloaded",
                f"Downloaded: {job.title} ({format_duration(job.duration_s)})",
            )
            total = part_count(job.duration_s, job.part_len_s)
            meta = self._metadata_fn(
                job.title, job.duration_s, self.state.gemini_api_key,
                1, total,
            )
            short_title = meta["short_title"]
            hashtags = meta["hashtags"]
            description = meta["description"]
            job.parts = build_parts_for_job(job, short_title, description, hashtags)
            self._log(
                job, None, "planned",
                f"{len(job.parts)} parts planned, 1 per hour, 9:16 vertical",
            )
            self._save(job)

        def _cut_parts(self, job: Job) -> None:
            job.status = "cutting"
            self._save(job)
            PARTS_DIR.mkdir(parents=True, exist_ok=True)
            font = find_font()
            for part in job.parts:
                if self._stop.is_set():
                    return
                part.status = "cutting"
                self.part_changed.emit(job.id, part.no)
                out = PARTS_DIR / f"{job.id}_part{part.no:02d}.mp4"
                cmd = build_cut_command(
                    job.source_file, part.start_s,
                    part.end_s - part.start_s, job.crop, out,
                )
                res = self._runner(cmd)
                if res.returncode != 0:
                    part.status = "failed"
                    part.error = (res.stderr or "ffmpeg failed")[-500:]
                    self._log(job, part.no, "failed", "Cut failed", error=part.error)
                    continue
                part.file = str(out)
                # Thumbnail: main thumbnail reused, "Part N" overlaid.
                if job.thumb_source and Path(job.thumb_source).exists():
                    thumb_out = PARTS_DIR / f"{job.id}_part{part.no:02d}.jpg"
                    if font:
                        tcmd = build_thumbnail_command(
                            job.thumb_source, part.no, thumb_out, font
                        )
                    else:
                        tcmd = [
                            "ffmpeg", "-y", "-i", str(job.thumb_source),
                            "-vf", f"{crop_filter('center')},scale=1080:1920",
                            "-frames:v", "1", str(thumb_out),
                        ]
                    tres = self._runner(tcmd)
                    if tres.returncode == 0:
                        part.thumb = str(thumb_out)
                part.status = "cut"
                self._log(job, part.no, "cut", f"Part {part.no} cut ({part.end_s - part.start_s:.0f}s, 9:16)")
                self.part_changed.emit(job.id, part.no)
                self._save(job)

        def _upload_parts(self, job: Job) -> None:
            job.status = "uploading"
            self._save(job)
            if not self._selected_page:
                raise RuntimeError("No Facebook Page selected — pick a Page first")
            all_ok = True
            for part in job.parts:
                if self._stop.is_set():
                    return
                if part.status != "cut":
                    continue
                self._wait_until_slot(part)
                if self._stop.is_set():
                    return
                part.status = "uploading"
                self.part_changed.emit(job.id, part.no)
                self._upload_event.clear()
                self.request_upload.emit(self._selected_page, part.to_dict())
                # Wait for the browser (GUI thread) to finish this part.
                finished = self._upload_event.wait(timeout=15 * 60)
                ok, result = self._upload_result if finished else (False, "upload timed out")
                if ok:
                    part.status = "scheduled"
                    part.published_url = result
                    self._log(
                        job, part.no, "scheduled",
                        f"Part {part.no} uploaded & scheduled for {part.scheduled_at}",
                        url=result,
                    )
                    # Delete the part file ONLY after confirmed success.
                    doomed = plan_cleanup([part.file, part.thumb], confirmed=True)
                    delete_files(doomed)
                    self._log(job, part.no, "cleaned", "Part files deleted after upload")
                else:
                    all_ok = False
                    part.status = "failed"
                    part.error = result
                    self._log(job, part.no, "failed", f"Upload failed: {result}", error=result)
                    # File is KEPT for retry — never deleted on failure.
                self.part_changed.emit(job.id, part.no)
                self._save(job)
            # Original download goes only when every part succeeded.
            if all_ok and all(p.status == "scheduled" for p in job.parts):
                doomed = plan_cleanup([job.source_file], confirmed=True)
                delete_files(doomed)
                job.status = "done"
                self._log(job, None, "done", "All parts uploaded — original video deleted")
            else:
                job.status = "done_with_errors"
                self._log(job, None, "done_with_errors", "Job finished with failed parts (files kept for retry)")
            self._save(job)

        def _wait_until_slot(self, part: Part) -> None:
            """Sleep until the part's slot time (~zero CPU while waiting)."""
            try:
                slot = datetime.fromisoformat(part.scheduled_at)
            except ValueError:
                return
            seconds = (slot - datetime.now()).total_seconds()
            if seconds > 0:
                self._stop.wait(timeout=seconds)
