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

import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from config import (
    DOWNLOADS_DIR,
    PARTS_DIR,
    SCHEDULE_GAP_HOURS,
    SLOT_WAIT_POLL_S,
    UPLOAD_MAX_WAIT_S,
    UPLOAD_STALL_S,
    UPLOAD_WAIT_POLL_S,
)
from cleanup import delete_files, plan_cleanup
from crashlog import log_event
from downloader import download_video, normalize_video_url
from playlist import playlist_title_for_job
from ffmpeg_cmd import (
    build_cut_command,
    build_thumbnail_command,
    crop_filter,
    ffmpeg_exe,
    find_font,
    lut_filter,
    probe_duration,
    run_quiet,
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
    attempts: int = 0  # upload attempts used (v1.4.3: max MAX_UPLOAD_ATTEMPTS)
    # v1.4.15: True once this part was added to the job's playlist.
    playlist_added: bool = False
    # Live progress (runtime only): 0-100 within the current stage.
    progress: int = 0
    stage: str = ""  # download|cut|upload — what `progress` measures

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Part":
        data = {"no": d["no"], "start_s": d["start_s"], "end_s": d["end_s"]}
        for k in (
            "file", "thumb", "title", "description", "hashtags",
            "status", "scheduled_at", "published_url", "error",
            "progress", "stage", "attempts", "playlist_added",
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
    speed: float = 1.0  # v1.4: playback speed multiplier (1x–5x)
    lut_path: str = ""  # v1.4: resolved .cube file ("": no grading)
    status: str = "queued"  # queued|downloading|cutting|uploading|done|done_with_errors|failed
    parts: list = field(default_factory=list)
    source_file: str = ""
    thumb_source: str = ""
    created_at: str = ""
    error: str | None = None
    download_pct: int = 0  # live download progress, 0-100
    # v1.4.15 — one playlist per video: the Business Suite playlist
    # this job's parts go into (title = the video title). Stored in
    # state so a restart resumes it instead of creating a duplicate.
    playlist_id: str | None = None
    playlist_url: str | None = None
    playlist_error: str | None = None  # last playlist failure, if any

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
                title=build_part_title(short_title, no, hashtags),
                description=build_description(short_title, hashtags, no, total),
                hashtags=hashtags,
                scheduled_at=slots[i].isoformat(timespec="seconds"),
            )
        )
    return parts


# Upload retries (v1.4.3): a part that fails gets ONE more attempt —
# never an unbounded loop, never a re-upload of a part that already
# succeeded (those are status "scheduled" and are never retried).
MAX_UPLOAD_ATTEMPTS = 2

# v1.4.11 — the attach-failure marker: parts that failed with this
# error burned their attempts on the file-chooser bug (Chromium
# refuses the chooser from programmatic clicks, so NO part could
# attach at all in v1.4.4–v1.4.10). Those attempts are forgiven so
# the parts can retry with the direct attach — other failures
# (timeouts, cut errors, …) are never forgiven.
ATTACH_FAILURE_MARKER = "Video file was not attached"


def reset_attach_failed_attempts(parts: list[Part]) -> int:
    """Forgive attempts burned by the attach bug (v1.4.11).

    Parts that failed with the attach error AND already used up both
    attempts get their attempts reset to 0 so the retry entry points
    (Upload Now, Schedule All, in-run retry, app-start restore) pick
    them up again with the direct attach. Parts with attempts left
    need no reset, and parts that failed for any other reason are
    never touched. Returns how many parts were reset.
    """
    reset = 0
    for p in parts:
        if (
            p.status == "failed"
            and p.attempts >= MAX_UPLOAD_ATTEMPTS
            and ATTACH_FAILURE_MARKER in (p.error or "")
        ):
            p.attempts = 0
            reset += 1
    return reset


def plan_retry_slots(parts: list[Part], after: datetime) -> list[datetime]:
    """Retry slots for failed parts: 1 hour apart, in part order.

    The first retry goes at the next whole hour at/after ``after`` —
    so in-run retries land after the last part's slot, and app-start
    retries land at the next whole hour from now. A slot in the past
    (all original slots already passed) still works: the engine
    uploads immediately instead of waiting.
    """
    if not parts:
        return []
    start = next_whole_hour(after)
    return schedule_times(start, len(parts), SCHEDULE_GAP_HOURS)


# Upload progress is step-based, not byte-based: Facebook's composer
# gives no byte progress, so each real composer step maps to a %.
UPLOAD_STEP_PCT = {
    "open_composer": 10,
    "choose_file": 25,
    "wait_encode": 55,
    "fill_details": 75,
    "set_schedule": 90,
    "publish": 100,
}


def overall_progress(job: Job) -> tuple[int, str]:
    """(percent 0-100, label) for the whole job, phase-scoped and honest.

    The bar tracks the CURRENT phase: download %, then parts cut, then
    parts uploaded. Examples: "Downloading 42%", "Cutting Part 3 of 18 —
    17%", "Part 3 of 18 uploading — 62%".
    """
    total = len(job.parts)
    if job.status == "done":
        return 100, "All parts scheduled ✓"
    if job.status in ("failed",):
        return 0, f"Failed — {job.error or ''}"[:60]
    if total == 0:
        if job.status == "downloading":
            return max(0, min(100, job.download_pct)), f"Downloading {job.download_pct}%"
        return 0, "Starting…"
    cut = sum(1 for p in job.parts if p.status in ("cut", "uploading", "scheduled"))
    done = sum(1 for p in job.parts if p.status == "scheduled")
    current = next(
        (p for p in job.parts if p.status in ("cutting", "uploading")), None
    )
    if job.status == "cutting" or (cut < total and done == 0):
        frac = (cut + (current.progress / 100 if current else 0)) / total
        no = current.no if current else cut + 1
        return int(frac * 100), f"Cutting Part {no} of {total} — {int(frac * 100)}%"
    if current is not None:
        frac = (done + current.progress / 100) / total
        return int(frac * 100), f"Part {current.no} of {total} uploading — {int(frac * 100)}%"
    if done:
        pct = int(done / total * 100)
        return pct, f"{done} of {total} parts scheduled — {pct}%"
    return 0, "Starting…"


# ------------------------------------------------------------------ engine

if QT_AVAILABLE:

    class JobEngine(QObject):
        """Runs the queue. Emits Qt signals; heavy work in a worker thread."""

        job_changed = Signal(object)  # Job
        part_changed = Signal(str, int)  # job_id, part_no
        progress_changed = Signal(str, object, str, int)  # job_id, part_no|None, stage, pct
        overall_changed = Signal(str, int, str)  # job_id, pct, label
        log_entry = Signal(str, object, str, str, object, object)  # job, part, status, detail, url, err
        request_upload = Signal(object, object)  # page dict, part dict
        # v1.4.15 — one playlist per video. Fire-and-forget: the
        # engine never waits for a playlist result (a slow Business
        # Suite page must never stall uploads); the browser answers
        # via deliver_playlist_create / deliver_playlist_add, and
        # every failure is advisory only — the part stays published.
        request_playlist_create = Signal(object, object)  # page dict, {job_id, title}
        request_playlist_add = Signal(object, object)  # page dict, {job_id, part_no, title, url, playlist_id, playlist_url, playlist_title}
        engine_idle = Signal()

        def __init__(
            self,
            state_store,
            *,
            downloader=download_video,
            metadata_fn=generate_metadata,
            runner=None,
            cut_runner=None,
        ):
            super().__init__()
            self.state = state_store
            self._downloader = downloader
            self._metadata_fn = metadata_fn
            # run_quiet: plain subprocess.run on Linux, and on Windows it
            # also hides the ffmpeg console window (CREATE_NO_WINDOW).
            self._runner = runner or run_quiet
            # cut_runner(cmd, duration_s, progress_cb) -> result with
            # returncode/stderr; when None, cuts run via _runner with no
            # live % (progress jumps to 100% on success instead).
            self._cut_runner = cut_runner
            self.jobs: list[Job] = []
            self._thread: threading.Thread | None = None
            self._stop = threading.Event()
            self._upload_event = threading.Event()
            self._upload_result: tuple[bool, str | None] = (False, "no result")
            # v1.4.7 — stall-based upload wait: monotonic time of the
            # last browser step for the part now uploading (any step,
            # including the encode heartbeat, proves the browser is
            # alive). None until the first step of an attempt arrives.
            self._last_upload_step_at: float | None = None
            self._selected_page: dict | None = None
            self._uploading_job: Job | None = None
            self._uploading_part_no: int | None = None
            # v1.4.15 — playlist bookkeeping. RLock (not Lock): the
            # deliver slots run on the GUI thread in production but
            # synchronously inside emit() in tests, so the same
            # thread re-enters these methods while holding the lock.
            self._playlist_lock = threading.RLock()
            self._playlist_creating: set[str] = set()  # job ids with a create in flight
            self._playlist_pending: dict[str, list[dict]] = {}  # job id -> adds waiting for the playlist

        # ------------------------------------------------------------ public API
        def set_page(self, page: dict | None) -> None:
            self._selected_page = page

        # A job still being worked on: queued, downloading, cutting or
        # uploading. Done/failed jobs are NOT active — the owner may
        # re-paste a failed link to retry it, or a finished one to
        # run it again.
        ACTIVE_JOB_STATUSES = ("queued", "downloading", "cutting", "uploading")

        def find_active_job(self, url: str) -> Job | None:
            """The in-progress job for ``url``, if any.

            Compared by video id when the URL parses (``?v=abc123`` and
            ``?v=abc123&t=10s`` are the same video), else by the exact
            URL string. Only in-memory jobs are checked: after an app
            restart the memory is empty, so re-pasting a link whose
            download died with the old process is never blocked.
            """
            key = normalize_video_url(url)
            for job in self.jobs:
                if job.status in self.ACTIVE_JOB_STATUSES and (
                    normalize_video_url(job.url) == key
                ):
                    return job
            return None

        def add_job(
            self,
            url: str,
            part_len_s: int = 600,
            crop: str = "center",
            speed: float = 1.0,
            lut_path: str = "",
        ) -> Job:
            # v1.4.6 — duplicate-link guard: the owner pasted the same
            # link 2–3 times while the first download was stuck, and
            # got 2–3 jobs all stuck at "downloading...". One job per
            # URL: return the job that is already running and say so
            # in the report instead of creating another one.
            existing = self.find_active_job(url)
            if existing is not None:
                log_event(
                    f"duplicate link ignored — job {existing.id[:8]} "
                    f"already {existing.status}: {url.strip()}"
                )
                self._log(
                    existing, None, "duplicate", "This link is already downloading."
                )
                return existing
            job = Job(
                id=uuid.uuid4().hex[:12],
                url=url.strip(),
                part_len_s=int(part_len_s),
                crop=crop,
                speed=float(speed),
                lut_path=lut_path or "",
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

        # ------------------------------------------------------------ playlist (v1.4.15)
        # One playlist per video: the first published part triggers
        # creation (title = the video title); every published part is
        # then added to it, in part order. FAIL-SOFT throughout: a
        # playlist failure is logged + reported, never touches a part
        # or job status, and creation is retried on the next publish.
        def _playlist_page(self) -> dict | None:
            return self._selected_page or self.state.selected_page

        def reset_playlist_state(self) -> None:
            """Clear in-flight playlist creation flags (browser recreated).

            Called when the browser window was closed and recreated:
            any playlist op that was running in the dead window will
            never answer, so without this the job would never retry
            creating its playlist. Pending adds stay queued — they
            flush when the next creation succeeds.
            """
            with self._playlist_lock:
                self._playlist_creating.clear()

        def _playlist_after_publish(self, job: Job, part: Part, published_url: str | None) -> None:
            """Queue a published part for the job's playlist (fail-soft).

            Called after a part is confirmed published. Never raises:
            anything unexpected here is logged and the upload result
            stands exactly as it was.
            """
            try:
                with self._playlist_lock:
                    entry = {
                        "part_no": part.no,
                        "title": part.title,
                        "url": published_url,
                    }
                    if job.playlist_id:
                        self._emit_playlist_add(job, entry)
                        return
                    self._playlist_pending.setdefault(job.id, []).append(entry)
                    if job.id in self._playlist_creating:
                        return  # create already running; delivery flushes this
                    self._playlist_creating.add(job.id)
                    self.request_playlist_create.emit(
                        self._playlist_page(),
                        {
                            "job_id": job.id,
                            "title": playlist_title_for_job(job.title),
                        },
                    )
            except Exception as exc:  # noqa: BLE001 — playlist must never break uploads
                log_event(f"job {job.id[:8]}: playlist step failed (non-fatal) — {exc}")

        def _emit_playlist_add(self, job: Job, entry: dict) -> None:
            """Ask the browser to add one published part to the playlist."""
            try:
                self.request_playlist_add.emit(
                    self._playlist_page(),
                    {
                        "job_id": job.id,
                        "part_no": entry["part_no"],
                        "title": entry["title"],
                        "url": entry.get("url"),
                        "playlist_id": job.playlist_id,
                        "playlist_url": job.playlist_url,
                        "playlist_title": playlist_title_for_job(job.title),
                    },
                )
            except Exception as exc:  # noqa: BLE001 — advisory only
                log_event(
                    f"job {job.id[:8]}: playlist add request failed "
                    f"(non-fatal) — {exc}"
                )

        def _flush_playlist_pending(self, job: Job) -> None:
            """Send every queued add for a job, in part order."""
            pending = self._playlist_pending.pop(job.id, [])
            for entry in pending:
                self._emit_playlist_add(job, entry)

        def deliver_playlist_create(self, job_id, playlist_id, playlist_url=None) -> None:
            """Slot: the browser finished creating the playlist.

            ``playlist_id`` None means creation failed — the job
            continues, the parts stay published, and the next
            published part retries the creation.
            """
            try:
                with self._playlist_lock:
                    job = next((j for j in self.jobs if j.id == job_id), None)
                    self._playlist_creating.discard(job_id)
                    if job is None:
                        return
                    if playlist_id:
                        job.playlist_id = playlist_id
                        job.playlist_url = playlist_url
                        job.playlist_error = None
                        self._log(
                            job, None, "playlist",
                            f"Playlist created: {playlist_title_for_job(job.title)}",
                            url=playlist_url,
                        )
                        log_event(f"job {job.id[:8]}: playlist created — {playlist_id}")
                        self._save(job)
                        self._flush_playlist_pending(job)
                    else:
                        job.playlist_error = "Playlist could not be created"
                        self._log(
                            job, None, "playlist",
                            "Playlist could not be created — will retry "
                            "when the next part publishes",
                            error="playlist create failed",
                        )
                        log_event(
                            f"job {job.id[:8]}: playlist creation failed "
                            "— will retry on next part"
                        )
                        self._save(job)
            except Exception as exc:  # noqa: BLE001 — never break the engine
                log_event(f"playlist create delivery failed (non-fatal) — {exc}")

        def deliver_playlist_add(self, job_id, part_no, ok) -> None:
            """Slot: the browser finished adding one part to the playlist.

            A failed add changes nothing: the part stays published,
            the job continues, and the failure is only logged.
            """
            try:
                with self._playlist_lock:
                    job = next((j for j in self.jobs if j.id == job_id), None)
                    if job is None:
                        return
                    part = next((p for p in job.parts if p.no == part_no), None)
                    if ok:
                        if part is not None:
                            part.playlist_added = True
                        self._log(
                            job, part_no, "playlist",
                            f"Part {part_no} added to playlist",
                        )
                        self._save(job)
                    else:
                        self._log(
                            job, part_no, "playlist",
                            f"Could not add Part {part_no} to playlist "
                            "— video stays published",
                            error="playlist add failed",
                        )
                        log_event(
                            f"job {job.id[:8]}: could not add Part "
                            f"{part_no} to playlist (non-fatal)"
                        )
            except Exception as exc:  # noqa: BLE001 — never break the engine
                log_event(f"playlist add delivery failed (non-fatal) — {exc}")

        def _playlist_resume(self, job: Job) -> None:
            """Re-attach already-published parts after a restart.

            Parts that published before the app closed but were never
            added to the playlist (creation failed, or the app closed
            mid-add) are queued again. When the playlist already
            exists they are sent at once; otherwise they wait for the
            next creation — the next newly published part triggers it.
            Never raises.
            """
            try:
                with self._playlist_lock:
                    pending = [
                        {
                            "part_no": p.no,
                            "title": p.title,
                            "url": p.published_url,
                        }
                        for p in job.parts
                        if p.status == "scheduled" and not p.playlist_added
                    ]
                    if not pending:
                        return
                    self._playlist_pending.setdefault(job.id, []).extend(pending)
                    if job.playlist_id:
                        self._flush_playlist_pending(job)
            except Exception as exc:  # noqa: BLE001 — advisory only
                log_event(f"job {job.id[:8]}: playlist resume failed (non-fatal) — {exc}")

        def stop(self) -> None:
            self._stop.set()
            self._upload_event.set()

        # ------------------------------------------------------------ progress
        def _emit_progress(self, job: Job, part_no, stage: str, pct: int) -> None:
            """Record + emit one progress update (thread-safe via signals)."""
            pct = max(0, min(100, int(pct)))
            if part_no is None:
                job.download_pct = pct
            else:
                part = next((p for p in job.parts if p.no == part_no), None)
                if part is not None:
                    part.progress = pct
                    part.stage = stage
            self.progress_changed.emit(job.id, part_no, stage, pct)
            overall_pct, label = overall_progress(job)
            self.overall_changed.emit(job.id, overall_pct, label)

        def _download_progress_cb(self, job: Job):
            """yt-dlp progress hook -> download % (job-level, parts don't exist yet)."""

            def cb(hook: dict) -> None:
                if hook.get("status") == "finished":
                    self._emit_progress(job, None, "download", 100)
                    return
                total = hook.get("total_bytes") or hook.get("total_bytes_estimate")
                done = hook.get("downloaded_bytes") or 0
                pct = int(done / total * 100) if total else 0
                self._emit_progress(job, None, "download", pct)

            return cb

        def note_upload_step(self, step: str, detail: str = "") -> None:
            """Called (GUI thread) from the browser's upload_step signal.

            Maps the real composer step to a % for the part currently
            uploading — step-based, never faked: the % only moves when
            Facebook's composer actually reaches the next step.

            v1.4.7: EVERY step (including the encode heartbeat, which
            has no % of its own) refreshes the stall timer — a step
            is proof the browser is alive, even while it waits.
            """
            # Proof of life first, before the %-mapping early return.
            self._last_upload_step_at = time.monotonic()
            job = self._uploading_job
            part_no = self._uploading_part_no
            if job is None or part_no is None:
                return
            pct = UPLOAD_STEP_PCT.get(step)
            if pct is None:
                return
            self._emit_progress(job, part_no, "upload", pct)

        def _wait_for_upload_result(self) -> tuple[bool, str | None]:
            """Stall-based wait for the browser's upload result (v1.4.7).

            The old fixed 15-minute wait killed big uploads on slow
            connections: an 11-minute 1080p part can take longer than
            15 minutes for Facebook to accept + process, and the owner
            saw two parts die with "upload timed out" while the upload
            was still going. Now the wait lasts up to UPLOAD_MAX_WAIT_S
            as long as the browser keeps reporting steps, and fails
            only when nothing has been heard for UPLOAD_STALL_S (a
            stuck composer or a lost JS callback) or when the absolute
            cap is hit. Sleeps in short slices (~zero CPU while idle).
            """
            started = time.monotonic()
            while True:
                if self._upload_event.wait(timeout=UPLOAD_WAIT_POLL_S):
                    return self._upload_result
                if self._stop.is_set():
                    return (False, "stopped")
                now = time.monotonic()
                last = self._last_upload_step_at or started
                if now - last >= UPLOAD_STALL_S:
                    return (
                        False,
                        f"upload stalled — no progress for "
                        f"{UPLOAD_STALL_S // 60} min",
                    )
                if now - started >= UPLOAD_MAX_WAIT_S:
                    return (False, "upload timed out")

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
                log_event(f"job {job.id[:8]}: FAILED — {exc}")
                self._log(job, None, "failed", f"Job failed: {exc}", error=str(exc))
            self._save(job)

        # ------------------------------------------------------------ stages
        def _download(self, job: Job) -> None:
            # Resumed job (v1.4.3 restore): the source video is already
            # on disk and the part plan already exists — never
            # re-download a 2-hour video just because the app restarted.
            if (
                job.source_file
                and Path(job.source_file).exists()
                and job.duration_s > 0
                and job.parts
            ):
                job.status = "downloading"
                log_event(
                    f"job {job.id[:8]}: resuming — source and part plan "
                    "already on disk, skipping download"
                )
                self._log(
                    job, None, "resumed",
                    "Resuming job — source video and part plan already on disk",
                )
                self._save(job)
                return
            job.status = "downloading"
            log_event(f"job {job.id[:8]}: download started — {job.url}")
            self._save(job)
            info = self._downloader(
                job.url, DOWNLOADS_DIR, self._download_progress_cb(job)
            )
            job.title = info.get("title", "")
            job.duration_s = float(info.get("duration") or 0)
            job.source_file = info.get("filepath", "")
            job.thumb_source = info.get("thumbnail", "")
            if job.duration_s <= 0 and job.source_file:
                job.duration_s = probe_duration(job.source_file)
            if job.duration_s <= 0:
                raise RuntimeError("Could not determine video duration")
            self._emit_progress(job, None, "download", 100)
            log_event(
                f"job {job.id[:8]}: downloaded {job.title} "
                f"({format_duration(job.duration_s)})"
            )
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
            log_event(f"job {job.id[:8]}: cutting {len(job.parts)} parts")
            self._save(job)
            PARTS_DIR.mkdir(parents=True, exist_ok=True)
            font = find_font()
            for part in job.parts:
                if self._stop.is_set():
                    return
                if part.status == "scheduled":
                    # Already published/scheduled — never re-cut.
                    continue
                if (
                    part.status == "cut"
                    and part.file
                    and Path(part.file).exists()
                ):
                    # Already cut and the file is on disk (resumed job)
                    # — never re-cut.
                    continue
                part.status = "cutting"
                part.stage = "cut"
                part.progress = 0
                self.part_changed.emit(job.id, part.no)
                self._emit_progress(job, part.no, "cut", 0)
                out = PARTS_DIR / f"{job.id}_part{part.no:02d}.mp4"
                dur = part.end_s - part.start_s
                cmd = build_cut_command(
                    job.source_file, part.start_s, dur, job.crop, out,
                    speed=job.speed,
                    lut_path=job.lut_path or None,
                )
                if self._cut_runner is not None:
                    # Progress is measured in OUTPUT time: at 2x a 600s
                    # part encodes to 300s, so the total is dur / speed.
                    res = self._cut_runner(
                        cmd, dur / job.speed,
                        lambda pct: self._emit_progress(job, part.no, "cut", pct),
                    )
                else:
                    res = self._runner(cmd)
                if res.returncode != 0:
                    part.status = "failed"
                    part.error = (res.stderr or "ffmpeg failed")[-500:]
                    self._log(job, part.no, "failed", "Cut failed", error=part.error)
                    continue
                part.file = str(out)
                # Thumbnail: main thumbnail reused, "Part N" overlaid —
                # graded with the same LUT as the video (v1.4) so the
                # Facebook post thumbnail matches the graded video.
                if job.thumb_source and Path(job.thumb_source).exists():
                    thumb_out = PARTS_DIR / f"{job.id}_part{part.no:02d}.jpg"
                    if font:
                        tcmd = build_thumbnail_command(
                            job.thumb_source, part.no, thumb_out, font,
                            lut_path=job.lut_path or None,
                        )
                    else:
                        thumb_vf = f"{crop_filter('center')},scale=1080:1920"
                        if job.lut_path:
                            thumb_vf += f",{lut_filter(job.lut_path)}"
                        tcmd = [
                            ffmpeg_exe(), "-y", "-i", str(job.thumb_source),
                            "-vf", thumb_vf,
                            "-frames:v", "1", str(thumb_out),
                        ]
                    tres = self._runner(tcmd)
                    if tres.returncode == 0:
                        part.thumb = str(thumb_out)
                part.status = "cut"
                part.progress = 100
                self._emit_progress(job, part.no, "cut", 100)
                self._log(job, part.no, "cut", f"Part {part.no} cut ({part.end_s - part.start_s:.0f}s, 9:16)")
                self.part_changed.emit(job.id, part.no)
                self._save(job)

        def _upload_parts(self, job: Job) -> None:
            job.status = "uploading"
            log_event(f"job {job.id[:8]}: uploading {len(job.parts)} parts")
            self._save(job)
            # The UI sets the page when the browser window opens; a
            # restored job (app start) may run before that — fall back
            # to the persisted Page choice.
            page = self._selected_page or self.state.selected_page
            if not page:
                raise RuntimeError("No Facebook Page selected — pick a Page first")
            self._selected_page = page
            # v1.4.15 — resume the playlist: already-published parts
            # that were never added get queued again (no duplicate
            # playlist is ever created — the stored id is reused).
            self._playlist_resume(job)
            for part in job.parts:
                if self._stop.is_set():
                    return
                if part.status != "cut":
                    continue
                self._attempt_upload(job, part)
            # Retry pass (v1.4.3): failed parts get ONE more attempt at
            # new 1-hour-apart slots after the last part's slot.
            # Parts that already succeeded are never touched.
            if not self._stop.is_set():
                self._retry_failed_parts(job)
            # Original download goes only when every part succeeded.
            if all(p.status == "scheduled" for p in job.parts):
                doomed = plan_cleanup([job.source_file], confirmed=True)
                delete_files(doomed)
                job.status = "done"
                self._log(job, None, "done", "All parts uploaded — original video deleted")
            else:
                job.status = "done_with_errors"
                self._log(job, None, "done_with_errors", "Job finished with failed parts (files kept for retry)")
            # v1.4.15 — if parts published but the playlist never got
            # created (and no creation is still in flight), say so
            # plainly: the parts are published, there is just no
            # playlist. The job still completes normally.
            published = [p for p in job.parts if p.status == "scheduled"]
            if published and not job.playlist_id and job.id not in self._playlist_creating:
                self._log(
                    job, None, "playlist",
                    "Playlist could not be created for this video "
                    "— parts are published, no playlist",
                    error="playlist not created",
                )
            self._save(job)

        def _attempt_upload(self, job: Job, part: Part) -> bool:
            """One upload attempt for one part; True on confirmed success.

            Waits for the part's slot, hands it to the browser (GUI
            thread) and waits for the result. On success the part file
            is deleted; on failure the file is KEPT for retry and the
            part keeps its error. Returns False without marking the
            part failed when the engine was stopped mid-attempt.
            """
            self._wait_until_slot(part)
            if self._stop.is_set():
                return False
            part.attempts += 1
            part.status = "uploading"
            part.stage = "upload"
            part.progress = 0
            self._uploading_job = job
            self._uploading_part_no = part.no
            self.part_changed.emit(job.id, part.no)
            self._emit_progress(job, part.no, "upload", 0)
            self._upload_event.clear()
            self._last_upload_step_at = time.monotonic()
            self.request_upload.emit(self._selected_page, part.to_dict())
            # Wait for the browser (GUI thread) to finish this part.
            # v1.4.7 — stall-based, not the old fixed 15-minute wall
            # that killed big uploads on slow connections.
            ok, result = self._wait_for_upload_result()
            self._uploading_job = None
            self._uploading_part_no = None
            if ok:
                part.status = "scheduled"
                part.published_url = result
                part.progress = 100
                self._emit_progress(job, part.no, "upload", 100)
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
                part.status = "failed"
                part.error = result
                self._log(job, part.no, "failed", f"Upload failed: {result}", error=result)
                # File is KEPT for retry — never deleted on failure.
            self.part_changed.emit(job.id, part.no)
            self._save(job)
            if ok:
                # v1.4.15 — one playlist per video. Fail-soft: this
                # never changes the upload result above.
                self._playlist_after_publish(job, part, result)
            return ok

        def _retry_failed_parts(self, job: Job) -> int:
            """One retry pass for upload-failed parts (v1.4.3).

            Only parts that failed to upload, still have their cut file
            on disk, and have attempts left are retried — at new
            1-hour-apart slots after the last part's slot, in part
            order. Returns how many parts were retried.
            """
            # v1.4.11 — forgive attempts burned by the attach bug so
            # those parts can retry with the direct attach.
            forgiven = reset_attach_failed_attempts(job.parts)
            if forgiven:
                self._log(
                    job, None, "retrying",
                    f"Forgave {forgiven} part(s) whose attempts were "
                    "burned by the attach bug — retrying with direct attach",
                )
            failed = [
                p for p in job.parts
                if p.status == "failed"
                and p.attempts < MAX_UPLOAD_ATTEMPTS
                and p.file
                and Path(p.file).exists()
            ]
            if not failed:
                return 0
            last_slot = datetime.now()
            for p in job.parts:
                try:
                    slot = datetime.fromisoformat(p.scheduled_at)
                except (ValueError, TypeError):
                    continue
                if slot > last_slot:
                    last_slot = slot
            slots = plan_retry_slots(failed, last_slot)
            for part, slot in zip(failed, slots):
                part.scheduled_at = slot.isoformat(timespec="seconds")
                part.status = "cut"
                part.error = None
            self._log(
                job, None, "retrying",
                f"Retrying {len(failed)} failed part(s) at 1-hour-apart "
                f"slots from {slots[0].strftime('%H:%M')}",
            )
            self._save(job)
            for part in failed:
                if self._stop.is_set():
                    break
                self._attempt_upload(job, part)
            return len(failed)

        def schedule_all_ready(self, now: datetime | None = None) -> list[tuple[str, int, datetime]]:
            """Schedule every ready part across all jobs, in ONE batch.

            v1.4.5 — the owner's "Schedule All" button: as many parts as
            are ready, ONE press schedules them ALL together (1 hour
            apart) instead of per-part handling.

            Eligible: parts in "cut" status with the cut file on disk,
            and parts in "failed" status with the file on disk and
            attempts left (same MAX_UPLOAD_ATTEMPTS bound as the v1.4.3
            retry — a part that already used both attempts is NOT
            re-scheduled). A part whose slot is still in the future is
            ALREADY scheduled and is left alone — so pressing the
            button twice never moves a slot or double-schedules
            anything; each part has at most one active slot.

            Slots: 1 hour apart, in job order then part order,
            starting at the next whole hour — skipping any hour
            already taken by a part that keeps its slot, so two parts
            never share an hour. The schedule is persisted in state
            (survives an app restart) and jobs that were
            "done_with_errors" are re-queued so the engine picks the
            parts up. Returns the scheduled list of
            (job_id, part_no, slot) — empty when nothing needed
            scheduling.
            """
            now = now or datetime.now()
            # v1.4.11 — forgive attempts burned by the attach bug so
            # those parts can be scheduled again with the direct attach.
            for _job in self.jobs:
                if reset_attach_failed_attempts(_job.parts):
                    self._save(_job)
            # Hours already taken by parts that keep their slot:
            # confirmed uploads, uploads in progress, and ready parts
            # whose slot is still in the future (already scheduled).
            occupied: set[datetime] = set()
            for job in self.jobs:
                for p in job.parts:
                    if p.status not in ("scheduled", "uploading", "cut", "failed"):
                        continue
                    try:
                        slot = datetime.fromisoformat(p.scheduled_at)
                    except (ValueError, TypeError):
                        continue
                    if slot > now:
                        occupied.add(
                            slot.replace(minute=0, second=0, microsecond=0)
                        )
            scheduled: list[tuple[str, int, datetime]] = []
            cursor = next_whole_hour(now)
            requeued = False
            for job in self.jobs:
                eligible: list[Part] = []
                for p in job.parts:
                    if p.status == "cut":
                        pass
                    elif (
                        p.status == "failed"
                        and p.attempts < MAX_UPLOAD_ATTEMPTS
                    ):
                        pass
                    else:
                        continue
                    if not p.file or not Path(p.file).exists():
                        continue
                    # A future slot means "already scheduled" — never
                    # move it, never give the part a second slot.
                    try:
                        if datetime.fromisoformat(p.scheduled_at) > now:
                            continue
                    except (ValueError, TypeError):
                        pass  # missing/broken slot: schedule it now
                    eligible.append(p)
                if not eligible:
                    continue
                job_slots: list[tuple[Part, datetime]] = []
                for part in eligible:
                    while cursor in occupied:
                        cursor += timedelta(hours=1)
                    slot = cursor
                    occupied.add(slot)
                    cursor += timedelta(hours=1)
                    part.scheduled_at = slot.isoformat(timespec="seconds")
                    if part.status == "failed":
                        part.status = "cut"
                        part.error = None
                    job_slots.append((part, slot))
                    scheduled.append((job.id, part.no, slot))
                detail = ", ".join(
                    f"Part {part.no} at {slot.strftime('%H:%M')}"
                    for part, slot in job_slots
                )
                self._log(
                    job, None, "scheduled",
                    f"Scheduled {len(job_slots)} ready part(s) together: {detail}",
                )
                if job.status == "done_with_errors":
                    job.status = "queued"
                    requeued = True
                self._save(job)
            if requeued:
                self._ensure_running()
            return scheduled

        def upload_now_ready(self, now: datetime | None = None) -> list[tuple[str, int, datetime]]:
            """Upload every ready part NOW, serially, one after another.

            v1.4.8 — the owner's "Upload Now" button: he wants all
            parts to go up one after another immediately, with NO
            1-hour gaps between them. Every part that can upload gets
            its slot moved to ``now`` (a slot in the past means
            "upload immediately" — the engine processes parts
            strictly in order, one at a time, so the parts still go
            up serially, Part 1 then Part 2, never in parallel).

            Eligible: parts in "cut" status with the cut file on
            disk, and parts in "failed" status with the file on disk
            and attempts left (same MAX_UPLOAD_ATTEMPTS bound as the
            v1.4.3 retry — a part that already used both attempts is
            NOT re-queued). Unlike Schedule All, future slots are
            MOVED to now — that is the whole point of the button.
            Parts not cut yet ("pending"/"cutting") also get their
            slot moved to now, so when the cut finishes the upload
            starts at once instead of waiting for the old slot.
            Parts already "scheduled" (confirmed uploads) are never
            touched, and a part currently "uploading" keeps its
            in-flight attempt. Jobs that were "done_with_errors"
            are re-queued so the engine picks the parts up.
            Returns the moved list of (job_id, part_no, slot) —
            empty when nothing needed moving.
            """
            now = now or datetime.now()
            # v1.4.11 — forgive attempts burned by the attach bug so
            # those parts can upload now with the direct attach.
            for _job in self.jobs:
                if reset_attach_failed_attempts(_job.parts):
                    self._save(_job)
            moved: list[tuple[str, int, datetime]] = []
            requeued = False
            for job in self.jobs:
                job_moved = 0
                for p in job.parts:
                    if p.status == "scheduled":
                        continue  # confirmed upload — never re-upload
                    if p.status == "uploading":
                        continue  # in-flight attempt — leave it alone
                    if p.status == "failed":
                        if p.attempts >= MAX_UPLOAD_ATTEMPTS:
                            continue  # both attempts used — never again
                        if not p.file or not Path(p.file).exists():
                            continue  # nothing to upload
                        p.status = "cut"
                        p.error = None
                    elif p.status == "cut":
                        if not p.file or not Path(p.file).exists():
                            continue  # file gone — cannot upload
                    elif p.status in ("pending", "cutting"):
                        pass  # not cut yet — move the slot so it uploads at once when cut
                    else:
                        continue
                    p.scheduled_at = now.isoformat(timespec="seconds")
                    moved.append((job.id, p.no, now))
                    job_moved += 1
                if job_moved:
                    self._log(
                        job, None, "upload-now",
                        f"Upload Now: {job_moved} part(s) uploading serially from now — no 1-hour gaps",
                    )
                    if job.status == "done_with_errors":
                        job.status = "queued"
                        requeued = True
                    self._save(job)
            if requeued:
                self._ensure_running()
            return moved

        def restore_failed_jobs(self) -> list[str]:
            """Re-queue persisted jobs with failed parts (app-start retry).

            On startup the engine is empty — jobs saved in state.json
            are NOT loaded. This restores jobs that ended
            ``done_with_errors`` (or were interrupted mid-upload):
            parts that failed to upload (or were uploading when the
            app closed) and still have their cut file on disk are
            re-queued at new 1-hour-apart slots starting at the next
            whole hour; parts still "cut" with their file on disk
            resume at their original slots; parts already scheduled
            are NEVER re-uploaded.
            Returns the restored job ids. Skips everything when no
            Facebook Page is selected (uploading without a Page would
            just fail the job again).
            """
            restored: list[str] = []
            page = self._selected_page or self.state.selected_page
            if not page:
                log_event("restore: no Page selected — failed parts not re-queued")
                return restored
            now = datetime.now()
            for job_dict in self.state.data.get("jobs", []):
                if job_dict.get("status") not in ("done_with_errors", "uploading"):
                    continue
                if any(j.id == job_dict.get("id") for j in self.jobs):
                    continue
                job = Job.from_dict(job_dict)
                # v1.4.11 — forgive attempts burned by the attach bug
                # so those parts can retry with the direct attach.
                reset_attach_failed_attempts(job.parts)
                retryable = [
                    p for p in job.parts
                    if p.status in ("failed", "uploading")
                    and p.file
                    and Path(p.file).exists()
                    and p.attempts < MAX_UPLOAD_ATTEMPTS
                ]
                # Parts still "cut" with their file on disk (job was
                # interrupted before they were attempted) resume at
                # their original slots — they need no new slot.
                pending = [
                    p for p in job.parts
                    if p.status == "cut"
                    and p.file
                    and Path(p.file).exists()
                ]
                if not retryable and not pending:
                    continue
                slots = plan_retry_slots(retryable, now)
                for part, slot in zip(retryable, slots):
                    part.status = "cut"
                    part.error = None
                    part.scheduled_at = slot.isoformat(timespec="seconds")
                job.status = "queued"
                job.error = None
                self.jobs.append(job)
                self.state.upsert_job(job.to_dict())
                restored.append(job.id)
                log_event(
                    f"restore: job {job.id[:8]} re-queued — "
                    f"{len(retryable)} failed part(s) retry from "
                    f"{slots[0].strftime('%H:%M') if slots else '—'}"
                    + (f", {len(pending)} part(s) resume at original slots"
                       if pending else "")
                )
            if restored:
                self._ensure_running()
            return restored

        def _wait_until_slot(self, part: Part) -> None:
            """Sleep until the part's slot time (~zero CPU while waiting).

            v1.4.8 — re-reads the slot every SLOT_WAIT_POLL_S so an
            Upload Now press (which moves the slot to now) wakes the
            wait early instead of sleeping until the old slot.
            """
            while True:
                try:
                    slot = datetime.fromisoformat(part.scheduled_at)
                except ValueError:
                    return
                seconds = (slot - datetime.now()).total_seconds()
                if seconds <= 0:
                    return
                if self._stop.wait(timeout=min(seconds, SLOT_WAIT_POLL_S)):
                    return
