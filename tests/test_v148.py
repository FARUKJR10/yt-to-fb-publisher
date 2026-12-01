"""v1.4.8 — "Upload Now" button: every ready part uploads serially,
one after another, RIGHT NOW — no 1-hour gaps.

The owner asked (2026-11-30 ~23:21) after Parts 1 & 2 of his Hindi
drama sat waiting for their 07:00/08:00 slots: "upload now button e
click dile sob ek sathe serial by upload hobe" — pressing Upload Now
must upload ALL ready parts one after another immediately. Three
changes:

1. JobEngine.upload_now_ready(): moves every uploadable part's slot
   to now — including future slots (unlike Schedule All, which never
   moves them) and parts not cut yet ("pending"/"cutting"), so a cut
   that finishes later uploads at once. Failed parts with an attempt
   left retry now; parts already "scheduled" are never touched; a
   part currently "uploading" keeps its in-flight attempt; a failed
   part that already used both attempts is never re-queued.
2. _wait_until_slot re-reads the slot every SLOT_WAIT_POLL_S (30 s)
   instead of sleeping the whole wait once — so an Upload Now press
   wakes a worker that is already sleeping until a future slot.
3. UI: an "UPLOAD NOW — ALL PARTS, ONE AFTER ANOTHER" button next
   to Schedule All.
"""

import threading
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication, QPushButton

import config
import worker as worker_mod
from config import VERSION
from ui import MainWindow
from worker import MAX_UPLOAD_ATTEMPTS, Job, JobEngine, Part

NOW = datetime(2026, 11, 30, 23, 25)  # fixed "now" for slot math
FUTURE = datetime(2026, 12, 1, 7, 0)  # the 07:00 slot Parts 1 & 2 sat on


# ------------------------------------------------------------------ helpers


class FakeRunner:
    """Pretends ffmpeg succeeded and creates the output file."""

    def __call__(self, cmd):
        out = cmd[-1]
        if out.endswith(".mp4"):
            with open(out, "wb") as fh:
                fh.write(b"fake-media")
        elif out.endswith(".jpg"):
            with open(out, "wb") as fh:
                fh.write(b"fake-thumb")
        return SimpleNamespace(returncode=0, stderr="")


def fake_metadata(title, duration_s, api_key, part_no=1, total_parts=1):
    return {
        "short_title": "Hindi Drama Episode",
        "description": "Hindi Drama Episode",
        "hashtags": "#drama",
        "source": "fake",
    }


@pytest.fixture()
def engine(qapp, tmp_state, tmp_path, monkeypatch):
    monkeypatch.setattr(worker_mod, "DOWNLOADS_DIR", tmp_path)
    monkeypatch.setattr(worker_mod, "PARTS_DIR", tmp_path / "parts")
    eng = JobEngine(
        tmp_state,
        downloader=lambda *a, **k: None,
        metadata_fn=fake_metadata,
        runner=FakeRunner(),
    )
    eng.set_page({"id": "p1", "name": "Test Page", "url": "https://www.facebook.com/p1/"})
    return eng


def _make_job(tmp_path, job_id, parts_spec, status="done_with_errors"):
    """Build a Job with real part files on disk.

    parts_spec: list of (no, status, file_exists, attempts, slot).
    slot is a datetime or None (missing slot).
    """
    src = tmp_path / "video.mp4"
    src.write_bytes(b"fake-source")
    parts = []
    for no, st, exists, attempts, slot in parts_spec:
        f = tmp_path / "parts" / f"{job_id}_part{no:02d}.mp4"
        if exists:
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(b"fake-media")
        parts.append(
            Part(
                no=no,
                start_s=(no - 1) * 600.0,
                end_s=no * 600.0,
                file=str(f),
                status=st,
                scheduled_at=slot.isoformat(timespec="seconds") if slot else "",
                attempts=attempts,
            )
        )
    return Job(
        id=job_id,
        url="https://www.youtube.com/watch?v=abc123",
        title="Hindi Drama Episode",
        duration_s=1500.0,
        part_len_s=600,
        status=status,
        parts=parts,
        source_file=str(src),
        created_at=NOW.isoformat(timespec="seconds"),
    )


# ------------------------------------------------------------------ version


def test_version_is_1_4_12():
    assert VERSION == "1.4.14"
    assert config.SLOT_WAIT_POLL_S == 30


# ------------------------------------------------------------------ upload_now_ready


def test_upload_now_moves_future_slots_to_now(engine, tmp_path, monkeypatch):
    monkeypatch.setattr(JobEngine, "_ensure_running", lambda self: None)
    job = _make_job(
        tmp_path, "job1",
        [
            (1, "cut", True, 0, FUTURE),
            (2, "cut", True, 0, FUTURE + timedelta(hours=1)),
            (3, "cut", True, 0, FUTURE + timedelta(hours=2)),
        ],
    )
    engine.jobs.append(job)
    moved = engine.upload_now_ready(now=NOW)
    assert [(j, n) for j, n, _ in moved] == [("job1", 1), ("job1", 2), ("job1", 3)]
    # All three slots are now — in part order, so the engine uploads
    # them serially, Part 1 then Part 2 then Part 3.
    for part in job.parts:
        assert datetime.fromisoformat(part.scheduled_at) == NOW
        assert part.status == "cut"


def test_upload_now_includes_failed_parts_with_attempts_left(engine, tmp_path, monkeypatch):
    monkeypatch.setattr(JobEngine, "_ensure_running", lambda self: None)
    job = _make_job(
        tmp_path, "job1",
        [
            (1, "cut", True, 0, FUTURE),
            (2, "failed", True, 1, FUTURE + timedelta(hours=1)),
        ],
    )
    job.parts[1].error = "upload timed out"
    engine.jobs.append(job)
    moved = engine.upload_now_ready(now=NOW)
    assert len(moved) == 2
    failed = job.parts[1]
    assert failed.status == "cut"
    assert failed.error is None
    assert datetime.fromisoformat(failed.scheduled_at) == NOW


def test_upload_now_skips_exhausted_failed_parts(engine, tmp_path, monkeypatch):
    monkeypatch.setattr(JobEngine, "_ensure_running", lambda self: None)
    job = _make_job(
        tmp_path, "job1",
        [
            (1, "cut", True, 0, FUTURE),
            (2, "failed", True, MAX_UPLOAD_ATTEMPTS, FUTURE + timedelta(hours=1)),
        ],
    )
    engine.jobs.append(job)
    moved = engine.upload_now_ready(now=NOW)
    assert [(j, n) for j, n, _ in moved] == [("job1", 1)]
    exhausted = job.parts[1]
    assert exhausted.status == "failed"
    assert datetime.fromisoformat(exhausted.scheduled_at) == FUTURE + timedelta(hours=1)


def test_upload_now_never_touches_scheduled_parts(engine, tmp_path, monkeypatch):
    monkeypatch.setattr(JobEngine, "_ensure_running", lambda self: None)
    job = _make_job(
        tmp_path, "job1",
        [
            (1, "scheduled", True, 1, FUTURE),
            (2, "cut", True, 0, FUTURE + timedelta(hours=1)),
        ],
    )
    engine.jobs.append(job)
    moved = engine.upload_now_ready(now=NOW)
    assert [(j, n) for j, n, _ in moved] == [("job1", 2)]
    done = job.parts[0]
    assert done.status == "scheduled"
    assert datetime.fromisoformat(done.scheduled_at) == FUTURE


def test_upload_now_moves_pending_parts_slots_too(engine, tmp_path, monkeypatch):
    """A part still being cut has no file yet — its slot still moves
    to now, so the upload starts at once when the cut finishes."""
    monkeypatch.setattr(JobEngine, "_ensure_running", lambda self: None)
    job = _make_job(
        tmp_path, "job1",
        [
            (1, "cut", True, 0, FUTURE),
            (2, "pending", False, 0, FUTURE + timedelta(hours=1)),
            (3, "cutting", False, 0, FUTURE + timedelta(hours=2)),
        ],
    )
    engine.jobs.append(job)
    moved = engine.upload_now_ready(now=NOW)
    assert [(j, n) for j, n, _ in moved] == [("job1", 1), ("job1", 2), ("job1", 3)]
    for part in job.parts:
        assert datetime.fromisoformat(part.scheduled_at) == NOW


def test_upload_now_skips_cut_part_with_missing_file(engine, tmp_path, monkeypatch):
    monkeypatch.setattr(JobEngine, "_ensure_running", lambda self: None)
    job = _make_job(
        tmp_path, "job1",
        [
            (1, "cut", True, 0, FUTURE),
            (2, "cut", False, 0, FUTURE + timedelta(hours=1)),
        ],
    )
    engine.jobs.append(job)
    moved = engine.upload_now_ready(now=NOW)
    assert [(j, n) for j, n, _ in moved] == [("job1", 1)]
    missing = job.parts[1]
    assert datetime.fromisoformat(missing.scheduled_at) == FUTURE + timedelta(hours=1)


def test_upload_now_leaves_uploading_part_alone(engine, tmp_path, monkeypatch):
    monkeypatch.setattr(JobEngine, "_ensure_running", lambda self: None)
    job = _make_job(
        tmp_path, "job1",
        [
            (1, "uploading", True, 1, FUTURE),
            (2, "cut", True, 0, FUTURE + timedelta(hours=1)),
        ],
    )
    engine.jobs.append(job)
    moved = engine.upload_now_ready(now=NOW)
    assert [(j, n) for j, n, _ in moved] == [("job1", 2)]
    busy = job.parts[0]
    assert busy.status == "uploading"
    assert datetime.fromisoformat(busy.scheduled_at) == FUTURE


def test_upload_now_requeues_done_with_errors(engine, tmp_path, monkeypatch):
    monkeypatch.setattr(JobEngine, "_ensure_running", lambda self: None)
    job = _make_job(
        tmp_path, "job1",
        [(1, "failed", True, 1, FUTURE)],
        status="done_with_errors",
    )
    engine.jobs.append(job)
    engine.upload_now_ready(now=NOW)
    assert job.status == "queued"


def test_upload_now_persists_in_state(engine, tmp_path, tmp_state, monkeypatch):
    monkeypatch.setattr(JobEngine, "_ensure_running", lambda self: None)
    job = _make_job(
        tmp_path, "job1",
        [(1, "cut", True, 0, FUTURE), (2, "cut", True, 0, FUTURE + timedelta(hours=1))],
    )
    engine.jobs.append(job)
    engine.upload_now_ready(now=NOW)
    saved = next(j for j in tmp_state.data["jobs"] if j["id"] == "job1")
    for part in saved["parts"]:
        assert datetime.fromisoformat(part["scheduled_at"]) == NOW


# ------------------------------------------------------------------ _wait_until_slot


def test_wait_until_slot_returns_immediately_for_past_slot(engine, tmp_path):
    job = _make_job(tmp_path, "job1", [(1, "cut", True, 0, NOW - timedelta(hours=1))])
    started = time.monotonic()
    engine._wait_until_slot(job.parts[0])
    assert time.monotonic() - started < 1


def test_wait_until_slot_wakes_early_when_slot_moves(engine, tmp_path, monkeypatch):
    """The worker may already be sleeping until a future slot (07:00)
    when Upload Now moves it to now — the wait must end within one
    poll slice, not at the old slot."""
    monkeypatch.setattr(worker_mod, "SLOT_WAIT_POLL_S", 0.05)
    job = _make_job(tmp_path, "job1", [(1, "cut", True, 0, NOW + timedelta(hours=8))])
    part = job.parts[0]
    done = threading.Event()
    result: dict[str, float] = {}

    def waiter():
        started = time.monotonic()
        engine._wait_until_slot(part)
        result["elapsed"] = time.monotonic() - started
        done.set()

    t = threading.Thread(target=waiter, daemon=True)
    t.start()
    time.sleep(0.2)
    # Upload Now moves the slot to now while the wait is in progress.
    part.scheduled_at = datetime.now().isoformat(timespec="seconds")
    assert done.wait(timeout=5)
    t.join(timeout=5)
    assert result["elapsed"] < 2  # the old code would have slept 8 hours here


# ------------------------------------------------------------------ UI button


@pytest.fixture()
def window(qapp, tmp_path, monkeypatch):
    """MainWindow with state redirected to a temp dir (test_ui_smoke pattern)."""
    import ui as ui_mod
    from state import StateStore

    monkeypatch.setattr(
        ui_mod, "StateStore", lambda *a, **k: StateStore(tmp_path / "state.json")
    )
    win = MainWindow()
    win.show()
    QApplication.processEvents()
    yield win
    win.close()
    win.deleteLater()
    QApplication.processEvents()


def test_upload_now_button_present(window):
    btn = window.findChild(QPushButton, "uploadnow")
    assert btn is not None
    assert btn.text() == "⏱   UPLOAD NOW — ALL PARTS, ONE AFTER ANOTHER"


def test_upload_now_button_uploads_ready_parts_now(window, tmp_path, monkeypatch):
    window.state.select_page("p1", "Test Page", "https://www.facebook.com/p1/")
    window.engine.set_page(window.state.selected_page)
    future = datetime.now() + timedelta(hours=8)
    job = _make_job(
        tmp_path, "job1",
        [(1, "cut", True, 0, future), (2, "cut", True, 0, future + timedelta(hours=1))],
        status="done_with_errors",
    )
    window.engine.jobs.append(job)
    window._current_job = job
    # Hold the engine thread still: the click re-queues the job, and
    # the thread would otherwise race ahead and change job.status.
    monkeypatch.setattr(JobEngine, "_ensure_running", lambda self: None)
    btn = window.findChild(QPushButton, "uploadnow")
    btn.click()
    QApplication.processEvents()
    assert job.status == "queued"
    slots = [datetime.fromisoformat(p.scheduled_at) for p in job.parts]
    # Both slots moved to now — no 1-hour gap between them.
    assert (slots[1] - slots[0]).total_seconds() == 0
    assert slots[0] <= datetime.now()
    assert "Upload Now: 2 part(s) uploading one after another" in window.report_box.toPlainText()
