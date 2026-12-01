"""v1.4.5 — "Schedule All" button + Linux build.

PART A — the owner asked (2026-11-30 ~02:13) for ONE button that
schedules ALL ready parts together: "as many parts as are ready,
one button schedules all of them". The engine already scheduled
parts implicitly at plan time, but after the v1.4.2/1.4.3 failures
there was no way to take everything ready (cut, or failed with the
file still on disk) and batch-schedule it at once. Now
JobEngine.schedule_all_ready() does exactly that: 1-hour-apart
slots from the next whole hour, in job order then part order.
Parts that already have a future slot keep it (pressing twice never
moves a slot or double-schedules anything), parts already
"scheduled" are never touched, and failed parts reuse the v1.4.3
attempt bound (MAX_UPLOAD_ATTEMPTS).

PART B — the Linux (Kali) build: the workflow + spec are covered by
the local PyInstaller smoke test (run by hand, not pytest) and by
the config tests in test_windows_compat.py (system ffmpeg first on
Linux, bundled only as fallback). This file also checks the version
bump and the button's presence in the UI.
"""

import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication, QPushButton

import ui as ui_mod
import worker as worker_mod
from config import VERSION
from state import StateStore
from ui import MainWindow
from worker import MAX_UPLOAD_ATTEMPTS, Job, JobEngine, Part

NOW = datetime(2026, 11, 30, 2, 20)  # fixed "now" for slot math


# ------------------------------------------------------------------ helpers
# Same fake pattern as test_v143/test_worker: 25 min video, 3 parts.


class FakeRunner:
    """Pretends ffmpeg succeeded and creates the output file."""

    def __init__(self):
        self.cut_calls = 0

    def __call__(self, cmd):
        out = cmd[-1]
        if out.endswith(".mp4"):
            self.cut_calls += 1
            with open(out, "wb") as fh:
                fh.write(b"fake-media")
        elif out.endswith(".jpg"):
            with open(out, "wb") as fh:
                fh.write(b"fake-thumb")
        return SimpleNamespace(returncode=0, stderr="")


def fake_downloader_factory(tmp_path, calls):
    def fake(url, out_dir, progress_cb=None):
        calls.append(url)
        if progress_cb is not None:
            progress_cb({"status": "finished"})
        src = tmp_path / "video.mp4"
        src.write_bytes(b"fake-source")
        return {
            "video_id": "abc123",
            "title": "Hindi Drama Episode",
            "duration": 1500,
            "webpage_url": url,
            "filepath": str(src),
            "thumbnail": "",
        }

    return fake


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
    monkeypatch.setattr(JobEngine, "_wait_until_slot", lambda self, part: None)
    eng = JobEngine(
        tmp_state,
        downloader=fake_downloader_factory(tmp_path, []),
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


def wait_until(predicate, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if predicate():
            return True
        time.sleep(0.05)
    QApplication.processEvents()
    return predicate()


# ------------------------------------------------------------------ version


def test_version_is_1_4_12():
    assert VERSION == "1.4.15"


# ------------------------------------------------------------------ scheduling


def test_schedule_all_slots_cut_parts_from_next_whole_hour(engine, tmp_path):
    past = NOW - timedelta(hours=2)
    job = _make_job(
        tmp_path, "job1",
        [
            (1, "cut", True, 0, past),
            (2, "cut", True, 0, past),
            (3, "cut", True, 0, None),  # missing slot: scheduled too
        ],
    )
    engine.jobs.append(job)
    scheduled = engine.schedule_all_ready(now=NOW)
    assert scheduled == [
        ("job1", 1, datetime(2026, 11, 30, 3, 0)),
        ("job1", 2, datetime(2026, 11, 30, 4, 0)),
        ("job1", 3, datetime(2026, 11, 30, 5, 0)),
    ]
    slots = [datetime.fromisoformat(p.scheduled_at) for p in job.parts]
    assert all((slots[i + 1] - slots[i]).total_seconds() == 3600 for i in range(2))
    assert all(p.status == "cut" for p in job.parts)


def test_schedule_all_skips_scheduled_parts_and_their_hours(engine, tmp_path):
    past = NOW - timedelta(hours=2)
    job = _make_job(
        tmp_path, "job1",
        [
            (1, "scheduled", False, 1, datetime(2026, 11, 30, 3, 0)),
            (2, "cut", True, 0, past),
            (3, "cut", True, 0, past),
        ],
    )
    engine.jobs.append(job)
    scheduled = engine.schedule_all_ready(now=NOW)
    # Part 1 keeps its 03:00 slot; the new batch skips that hour.
    assert scheduled == [
        ("job1", 2, datetime(2026, 11, 30, 4, 0)),
        ("job1", 3, datetime(2026, 11, 30, 5, 0)),
    ]
    assert job.parts[0].status == "scheduled"
    assert job.parts[0].scheduled_at == datetime(2026, 11, 30, 3, 0).isoformat(
        timespec="seconds"
    )


def test_schedule_all_retries_failed_parts_with_file(engine, tmp_path):
    past = NOW - timedelta(hours=2)
    job = _make_job(
        tmp_path, "job1",
        [
            (1, "failed", True, 1, past),  # one attempt left: retried
            (2, "failed", False, 1, past),  # file gone: skipped
            (3, "failed", True, 2, past),  # attempts exhausted: skipped
            (4, "cut", True, 0, past),
        ],
    )
    engine.jobs.append(job)
    scheduled = engine.schedule_all_ready(now=NOW)
    assert scheduled == [
        ("job1", 1, datetime(2026, 11, 30, 3, 0)),
        ("job1", 4, datetime(2026, 11, 30, 4, 0)),
    ]
    assert job.parts[0].status == "cut"  # failed -> re-queued as cut
    assert job.parts[1].status == "failed"
    assert job.parts[2].status == "failed"
    assert job.parts[2].attempts == MAX_UPLOAD_ATTEMPTS


def test_schedule_all_second_press_is_noop(engine, tmp_path):
    past = NOW - timedelta(hours=2)
    job = _make_job(
        tmp_path, "job1",
        [(1, "cut", True, 0, past), (2, "cut", True, 0, past)],
    )
    engine.jobs.append(job)
    first = engine.schedule_all_ready(now=NOW)
    assert len(first) == 2
    slots_before = [p.scheduled_at for p in job.parts]
    # Nothing left unscheduled: the second press schedules nothing
    # and never moves the slots the first press assigned.
    assert engine.schedule_all_ready(now=NOW) == []
    assert [p.scheduled_at for p in job.parts] == slots_before


def test_schedule_all_skips_in_progress_and_pending_parts(engine, tmp_path):
    past = NOW - timedelta(hours=2)
    job = _make_job(
        tmp_path, "job1",
        [
            (1, "cutting", True, 0, past),
            (2, "uploading", True, 0, datetime(2026, 11, 30, 3, 0)),
            (3, "pending", False, 0, None),
            (4, "cut", True, 0, past),
        ],
    )
    engine.jobs.append(job)
    scheduled = engine.schedule_all_ready(now=NOW)
    # Part 2's future 03:00 slot is occupied, so Part 4 goes to 04:00.
    assert scheduled == [("job1", 4, datetime(2026, 11, 30, 4, 0))]
    assert job.parts[0].status == "cutting"
    assert job.parts[1].status == "uploading"
    assert job.parts[2].status == "pending"


def test_schedule_all_persists_in_state(engine, tmp_state, tmp_path):
    past = NOW - timedelta(hours=2)
    job = _make_job(
        tmp_path, "job1",
        [(1, "cut", True, 0, past), (2, "cut", True, 0, past)],
    )
    engine.jobs.append(job)
    engine.schedule_all_ready(now=NOW)
    saved = next(j for j in tmp_state.data["jobs"] if j["id"] == "job1")
    assert [p["scheduled_at"] for p in saved["parts"]] == [
        datetime(2026, 11, 30, 3, 0).isoformat(timespec="seconds"),
        datetime(2026, 11, 30, 4, 0).isoformat(timespec="seconds"),
    ]


def test_schedule_all_across_jobs_is_one_sequence(engine, tmp_path):
    past = NOW - timedelta(hours=2)
    job1 = _make_job(tmp_path, "job1", [(1, "cut", True, 0, past)])
    job2 = _make_job(tmp_path, "job2", [(1, "cut", True, 0, past), (2, "cut", True, 0, past)])
    engine.jobs.extend([job1, job2])
    scheduled = engine.schedule_all_ready(now=NOW)
    assert scheduled == [
        ("job1", 1, datetime(2026, 11, 30, 3, 0)),
        ("job2", 1, datetime(2026, 11, 30, 4, 0)),
        ("job2", 2, datetime(2026, 11, 30, 5, 0)),
    ]


def test_schedule_all_requeues_and_uploads_to_done(
    qapp, engine, tmp_path, monkeypatch
):
    """The owner's situation, end to end: a job finished with errors
    (Part 1 failed once, Part 2 cut and waiting). The owner presses
    Schedule All; the job is re-queued and every part uploads."""
    past = NOW - timedelta(hours=2)
    job = _make_job(
        tmp_path, "job1",
        [
            (1, "failed", True, 1, past),
            (2, "cut", True, 0, past),
            (3, "scheduled", False, 1, datetime(2026, 11, 30, 1, 0)),
        ],
        status="done_with_errors",
    )
    engine.jobs.append(job)
    engine.request_upload.connect(
        lambda page, part: engine.deliver_upload_result(True, "https://fb/post/1")
    )
    # Hold the engine thread still while we check the scheduling
    # itself — otherwise it races ahead and changes job.status first.
    real_ensure_running = JobEngine._ensure_running
    monkeypatch.setattr(JobEngine, "_ensure_running", lambda self: None)
    scheduled = engine.schedule_all_ready(now=NOW)
    assert scheduled == [
        ("job1", 1, datetime(2026, 11, 30, 3, 0)),
        ("job1", 2, datetime(2026, 11, 30, 4, 0)),
    ]
    assert job.status == "queued"  # re-queued for the engine to pick up
    # Now let the engine run: every part uploads, job finishes done.
    monkeypatch.setattr(JobEngine, "_ensure_running", real_ensure_running)
    engine._ensure_running()
    assert wait_until(lambda: job.status in ("done", "done_with_errors", "failed"))
    assert job.status == "done"
    assert all(p.status == "scheduled" for p in job.parts)


# ------------------------------------------------------------------ UI button


@pytest.fixture()
def window(qapp, tmp_path, monkeypatch):
    """MainWindow with state redirected to a temp dir (test_ui_smoke pattern)."""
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


def test_schedule_all_button_present(window):
    btn = window.findChild(QPushButton, "schedall")
    assert btn is not None
    assert btn.text() == "▦   SCHEDULE ALL READY PARTS"


def test_schedule_all_button_schedules_ready_parts(window, tmp_path, monkeypatch):
    window.state.select_page("p1", "Test Page", "https://www.facebook.com/p1/")
    window.engine.set_page(window.state.selected_page)
    past = datetime.now() - timedelta(hours=2)
    job = _make_job(
        tmp_path, "job1",
        [(1, "cut", True, 0, past), (2, "cut", True, 0, past)],
        status="done_with_errors",
    )
    window.engine.jobs.append(job)
    window._current_job = job
    # Hold the engine thread still: the click re-queues the job, and
    # the thread would otherwise race ahead and change job.status.
    monkeypatch.setattr(JobEngine, "_ensure_running", lambda self: None)
    btn = window.findChild(QPushButton, "schedall")
    btn.click()
    QApplication.processEvents()
    assert job.status == "queued"
    slots = [datetime.fromisoformat(p.scheduled_at) for p in job.parts]
    assert (slots[1] - slots[0]).total_seconds() == 3600
    assert "Scheduled 2 ready part(s) together" in window.report_box.toPlainText()
