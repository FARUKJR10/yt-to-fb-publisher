"""v1.4.3 — robust composer detection + failed-part retry.

The owner's v1.4.2 run (2026-11-29 ~00:07, Hindi drama 1:50:03,
12 parts, Page "Mukta Editing"): cutting worked, but Parts 1 and 2
both failed with "Composer button not found" — the app opens
Facebook and cannot find the post-composer button. Two causes were
addressed here:

1. Composer detection: the old code tried only 4 English aria-label
   selectors on the Page /videos/ tab, once, with no fallback and no
   diagnostic. Now the hunt is two-phase (videos tab, then Page home
   with the post composer opened first), tries language-independent
   selectors (data-testid / role / structural) BEFORE English-text
   fallbacks, logs which strategy matched, and names the page URL it
   died on.
2. Failed-part retry: there was NO retry at all — "files kept for
   retry" was only a comment, and jobs were never restored on app
   start. Now a failed part gets one more attempt at a new 1-hour-
   apart slot after the last part (in-run), and on the next app start
   persisted jobs with failed parts are re-queued. Parts that already
   succeeded are never re-uploaded.

Pure tests for the uploader helpers (no browser) + engine tests with
the same fakes as test_worker (no network, slots never waited on).
"""

import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication

import worker as worker_mod
from uploader import (
    COMPOSER_OPEN_STRATEGIES,
    MEDIA_BUTTON_STRATEGIES,
    _FIND_COMPOSER_OPEN_JS,
    _FIND_MEDIA_BUTTON_JS,
    composer_attempt_plan,
    composer_failure_detail,
    page_home_url,
)
from worker import (
    MAX_UPLOAD_ATTEMPTS,
    Job,
    JobEngine,
    Part,
    plan_retry_slots,
)

# ------------------------------------------------------------------ uploader


def test_page_home_url_prefers_stored_url():
    page = {
        "id": "123",
        "name": "Mukta Editing",
        "url": "https://www.facebook.com/profile.php?id=123/",
    }
    assert page_home_url(page) == "https://www.facebook.com/profile.php?id=123/"


def test_page_home_url_builds_from_id():
    assert page_home_url({"id": "mukta-editing", "name": "Mukta Editing"}) == (
        "https://www.facebook.com/mukta-editing/"
    )


def test_page_home_url_rejects_offsite_url():
    # A stored URL that is not facebook.com must never be navigated to.
    assert page_home_url(
        {"id": "p1", "url": "https://evil.example.com/p1/"}
    ) == "https://www.facebook.com/p1/"


def test_composer_attempt_plan_order():
    page = {"id": "mukta-editing", "url": "https://www.facebook.com/mukta-editing/"}
    assert composer_attempt_plan(page) == [
        "https://www.facebook.com/mukta-editing/videos/",
        "https://www.facebook.com/mukta-editing/",
    ]


def test_composer_failure_detail_names_page():
    detail = composer_failure_detail("https://www.facebook.com/login/")
    assert "https://www.facebook.com/login/" in detail
    assert "Composer button not found" in detail


def test_media_button_strategies_language_independent_first():
    # data-testid (language-independent) first, English text last.
    assert MEDIA_BUTTON_STRATEGIES[0] == "testid-composer"
    assert MEDIA_BUTTON_STRATEGIES[-1] == "text-media"
    assert "aria-label-media" in MEDIA_BUTTON_STRATEGIES


def test_composer_open_strategies_order():
    assert COMPOSER_OPEN_STRATEGIES[0] == "testid-create-post"
    assert COMPOSER_OPEN_STRATEGIES[1] == "text-create-post"
    assert COMPOSER_OPEN_STRATEGIES[-1] == "contenteditable-textbox"


def test_find_media_button_js_contains_every_strategy():
    for name in MEDIA_BUTTON_STRATEGIES:
        assert f"'{name}'" in _FIND_MEDIA_BUTTON_JS
    # The old English aria-labels are still in the list — as a
    # fallback, not the only try.
    for sel in ("Photo/video", "Add photos/videos", "Add video", "Create a video"):
        assert sel in _FIND_MEDIA_BUTTON_JS
    assert 'data-testid*="composer"' in _FIND_MEDIA_BUTTON_JS


def test_find_composer_open_js_contains_english_fallbacks():
    for name in COMPOSER_OPEN_STRATEGIES:
        assert f"'{name}'" in _FIND_COMPOSER_OPEN_JS
    js_lower = _FIND_COMPOSER_OPEN_JS.lower()
    assert "create a post" in js_lower
    assert "on your mind" in js_lower
    assert 'contenteditable="true"' in _FIND_COMPOSER_OPEN_JS


# ------------------------------------------------------------------ retry slots


def test_plan_retry_slots_one_hour_apart_from_next_whole_hour():
    parts = [Part(no=1, start_s=0, end_s=600), Part(no=2, start_s=600, end_s=1200)]
    slots = plan_retry_slots(parts, datetime(2026, 11, 30, 0, 37))
    assert slots == [datetime(2026, 11, 30, 1, 0), datetime(2026, 11, 30, 2, 0)]


def test_plan_retry_slots_after_last_slot():
    # "after" exactly on the hour -> the next whole hour (+1h), not the same one.
    parts = [Part(no=1, start_s=0, end_s=600)]
    assert plan_retry_slots(parts, datetime(2026, 11, 30, 10, 0)) == [
        datetime(2026, 11, 30, 11, 0)
    ]


def test_plan_retry_slots_empty():
    assert plan_retry_slots([], datetime(2026, 11, 30, 10, 0)) == []


# ------------------------------------------------------------------ engine
# Same fake pattern as test_worker: 25 min video -> 3 parts at 10 min.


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
            "duration": 1500,  # 25 min -> 3 parts at 10 min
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


def wait_until(predicate, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if predicate():
            return True
        time.sleep(0.05)
    QApplication.processEvents()
    return predicate()


def test_failed_upload_retried_once_then_succeeds(qapp, engine, tmp_path):
    # The owner's exact failure, replayed: first attempt of every part
    # fails with "Composer button not found", the retry succeeds.
    seen: dict[int, int] = {}

    def on_upload(page, part):
        seen[part["no"]] = seen.get(part["no"], 0) + 1
        if seen[part["no"]] == 1:
            engine.deliver_upload_result(False, "Composer button not found")
        else:
            engine.deliver_upload_result(True, "https://fb/post/1")

    engine.request_upload.connect(on_upload)
    job = engine.add_job("https://www.youtube.com/watch?v=abc123", part_len_s=600)
    assert wait_until(lambda: job.status in ("done", "done_with_errors", "failed"))
    assert job.status == "done"
    assert all(p.status == "scheduled" for p in job.parts)
    assert all(p.attempts == 2 for p in job.parts)
    assert seen == {1: 2, 2: 2, 3: 2}
    # Retry slots really are 1 hour apart (replanned after the last part).
    slots = [datetime.fromisoformat(p.scheduled_at) for p in job.parts]
    assert (slots[1] - slots[0]).total_seconds() == 3600
    assert (slots[2] - slots[1]).total_seconds() == 3600


def test_failed_upload_twice_stays_failed_with_files_kept(qapp, engine, tmp_path):
    engine.request_upload.connect(
        lambda page, part: engine.deliver_upload_result(
            False, "Composer button not found"
        )
    )
    job = engine.add_job("https://www.youtube.com/watch?v=abc123", part_len_s=600)
    assert wait_until(lambda: job.status in ("done", "done_with_errors", "failed"))
    assert job.status == "done_with_errors"
    assert all(p.status == "failed" for p in job.parts)
    # Bounded: exactly MAX_UPLOAD_ATTEMPTS attempts, no infinite loop.
    assert all(p.attempts == MAX_UPLOAD_ATTEMPTS for p in job.parts)
    assert (tmp_path / "video.mp4").exists()
    for p in job.parts:
        assert p.file and __import__("pathlib").Path(p.file).exists()


def test_scheduled_parts_never_reuploaded(qapp, engine, tmp_path):
    # Part 1 succeeds at once; Parts 2-3 fail twice. Part 1 must be
    # attempted exactly once — the retry pass must never touch it.
    seen: dict[int, int] = {}

    def on_upload(page, part):
        seen[part["no"]] = seen.get(part["no"], 0) + 1
        if part["no"] == 1:
            engine.deliver_upload_result(True, "https://fb/post/1")
        else:
            engine.deliver_upload_result(False, "Composer button not found")

    engine.request_upload.connect(on_upload)
    job = engine.add_job("https://www.youtube.com/watch?v=abc123", part_len_s=600)
    assert wait_until(lambda: job.status in ("done", "done_with_errors", "failed"))
    assert job.status == "done_with_errors"
    assert seen == {1: 1, 2: 2, 3: 2}
    assert job.parts[0].status == "scheduled"
    assert job.parts[0].attempts == 1
    # Part 1's file was deleted after its confirmed success.
    assert not __import__("pathlib").Path(job.parts[0].file).exists()
    assert job.parts[1].status == "failed" and job.parts[2].status == "failed"


# ------------------------------------------------------------------ restore


def _seed_job(tmp_state, tmp_path, status, parts_spec):
    """Persist a job dict in tmp_state; create the files marked existing.

    parts_spec: list of (no, status, file_exists, attempts, slot_offset_h).
    Returns the job dict.
    """
    src = tmp_path / "video.mp4"
    src.write_bytes(b"fake-source")
    now = datetime.now()
    parts = []
    for no, st, exists, attempts, off_h in parts_spec:
        f = tmp_path / "parts" / f"seed_part{no:02d}.mp4"
        if exists:
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(b"fake-media")
        slot = now + timedelta(hours=off_h)
        parts.append(
            {
                "no": no,
                "start_s": (no - 1) * 600.0,
                "end_s": no * 600.0,
                "file": str(f) if exists else str(f),
                "status": st,
                "scheduled_at": slot.isoformat(timespec="seconds"),
                "attempts": attempts,
            }
        )
    job = {
        "id": "seedjob1",
        "url": "https://www.youtube.com/watch?v=abc123",
        "title": "Hindi Drama Episode",
        "duration_s": 1500.0,
        "part_len_s": 600,
        "status": status,
        "parts": parts,
        "source_file": str(src),
        "created_at": now.isoformat(timespec="seconds"),
    }
    tmp_state.upsert_job(job)
    return job


def _engine_for_restore(qapp, tmp_state, tmp_path, monkeypatch):
    monkeypatch.setattr(worker_mod, "DOWNLOADS_DIR", tmp_path)
    monkeypatch.setattr(worker_mod, "PARTS_DIR", tmp_path / "parts")
    monkeypatch.setattr(JobEngine, "_wait_until_slot", lambda self, part: None)
    return JobEngine(
        tmp_state,
        downloader=fake_downloader_factory(tmp_path, []),
        metadata_fn=fake_metadata,
        runner=FakeRunner(),
    )


def test_restore_requeues_only_failed_parts_with_files(
    qapp, tmp_state, tmp_path, monkeypatch
):
    tmp_state.select_page("p1", "Test Page", "https://www.facebook.com/p1/")
    _seed_job(
        tmp_state,
        tmp_path,
        "done_with_errors",
        [
            # (no, status, file_exists, attempts, slot_offset_h)
            (1, "scheduled", False, 1, -3),  # published — never touched
            (2, "failed", True, 1, -2),  # retryable
            (3, "failed", False, 1, -1),  # file gone — cannot retry
            (4, "failed", True, 2, -1),  # attempts exhausted — no retry
            (5, "cut", True, 0, 2),  # pending — resumes at original slot
        ],
    )
    eng = _engine_for_restore(qapp, tmp_state, tmp_path, monkeypatch)
    # restore_failed_jobs() starts the engine thread — patch that out
    # here so the re-queued job sits still while we inspect it.
    monkeypatch.setattr(JobEngine, "_ensure_running", lambda self: None)
    before = datetime.now()
    restored = eng.restore_failed_jobs()
    assert restored == ["seedjob1"]
    job = eng.jobs[0]
    assert job.status == "queued"
    by_no = {p.no: p for p in job.parts}
    # Part 1: scheduled, untouched.
    assert by_no[1].status == "scheduled"
    # Part 2: re-queued at the next whole hour, 1h-apart slot.
    assert by_no[2].status == "cut"
    slot2 = datetime.fromisoformat(by_no[2].scheduled_at)
    assert slot2.minute == 0 and slot2.second == 0
    assert 0 <= (slot2 - before).total_seconds() <= 3600
    # Parts 3 and 4: still failed, untouched.
    assert by_no[3].status == "failed" and by_no[4].status == "failed"
    # Part 5: still cut, original slot untouched.
    assert by_no[5].status == "cut"
    assert datetime.fromisoformat(by_no[5].scheduled_at) > datetime.now()


def test_restore_skipped_without_page(qapp, tmp_state, tmp_path, monkeypatch):
    # No Page selected: restoring would just fail the job again.
    _seed_job(
        tmp_state, tmp_path, "done_with_errors",
        [(1, "failed", True, 1, -2)],
    )
    eng = _engine_for_restore(qapp, tmp_state, tmp_path, monkeypatch)
    assert eng.restore_failed_jobs() == []
    assert eng.jobs == []


def test_restore_ignores_done_jobs(qapp, tmp_state, tmp_path, monkeypatch):
    tmp_state.select_page("p1", "Test Page", "https://www.facebook.com/p1/")
    _seed_job(
        tmp_state, tmp_path, "done",
        [(1, "scheduled", False, 1, -3)],
    )
    eng = _engine_for_restore(qapp, tmp_state, tmp_path, monkeypatch)
    assert eng.restore_failed_jobs() == []


def test_resume_after_restart_skips_download_and_cut(
    qapp, tmp_state, tmp_path, monkeypatch
):
    """The owner's v1.4.2 situation, replayed: the app closed mid-job
    (status "uploading"), Parts 1-2 failed, Part 3 cut and waiting.
    On restart with v1.4.3 the job resumes WITHOUT re-downloading the
    video or re-cutting any part — and all parts upload."""
    tmp_state.select_page("p1", "Test Page", "https://www.facebook.com/p1/")
    calls: list[str] = []
    job_dict = _seed_job(
        tmp_state,
        tmp_path,
        "uploading",
        [
            (1, "failed", True, 0, -2),  # v1.4.2 had no attempts field...
            (2, "failed", True, 0, -1),
            (3, "cut", True, 0, 1),
        ],
    )
    # ...so drop it, proving the from_dict default (0) carries the retry.
    for p in job_dict["parts"]:
        p.pop("attempts", None)
    tmp_state.upsert_job(job_dict)
    monkeypatch.setattr(worker_mod, "DOWNLOADS_DIR", tmp_path)
    monkeypatch.setattr(worker_mod, "PARTS_DIR", tmp_path / "parts")
    monkeypatch.setattr(JobEngine, "_wait_until_slot", lambda self, part: None)
    runner = FakeRunner()
    eng = JobEngine(
        tmp_state,
        downloader=fake_downloader_factory(tmp_path, calls),
        metadata_fn=fake_metadata,
        runner=runner,
    )
    eng.request_upload.connect(
        lambda page, part: eng.deliver_upload_result(True, "https://fb/post/1")
    )
    assert eng.restore_failed_jobs() == ["seedjob1"]
    job = eng.jobs[0]
    assert wait_until(lambda: job.status in ("done", "done_with_errors", "failed"))
    assert job.status == "done"
    assert all(p.status == "scheduled" for p in job.parts)
    assert calls == []  # video was NOT re-downloaded
    assert runner.cut_calls == 0  # nothing was re-cut
    assert not (tmp_path / "video.mp4").exists()  # source cleaned up
