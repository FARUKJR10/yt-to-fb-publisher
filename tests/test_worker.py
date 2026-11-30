"""Job engine — full pipeline with fakes (download / ffmpeg / browser).

Scheduling waits are disabled here (slots are still built 1h apart and
asserted); the 1-hour spacing itself is covered in test_parts.
"""

import time
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication

import worker as worker_mod
from worker import JobEngine


class FakeRunner:
    """Pretends ffmpeg succeeded and creates the output file."""

    def __call__(self, cmd):
        out = cmd[-1]
        # Only "create" real media outputs, not the thumbnail probe.
        if out.endswith((".mp4", ".jpg")):
            with open(out, "wb") as fh:
                fh.write(b"fake-media")
        return SimpleNamespace(returncode=0, stderr="")


def fake_downloader_factory(tmp_path):
    def fake(url, out_dir, progress_cb=None):
        if progress_cb is not None:
            progress_cb({"status": "downloading", "downloaded_bytes": 500, "total_bytes": 1000})
            progress_cb({"status": "finished"})
        src = tmp_path / "video.mp4"
        src.write_bytes(b"fake-source")
        return {
            "video_id": "abc123",
            "title": "Mega Drama Episode",
            "duration": 4320,  # 1h12m -> 8 parts at 10 min
            "webpage_url": url,
            "filepath": str(src),
            "thumbnail": "",
        }

    return fake


def fake_metadata(title, duration_s, api_key, part_no=1, total_parts=1):
    return {
        "short_title": "Mega Drama Episode",
        "description": "Mega Drama Episode",
        "hashtags": "#drama #episode",
        "source": "fake",
    }


@pytest.fixture()
def engine(qapp, tmp_state, tmp_path, monkeypatch):
    monkeypatch.setattr(worker_mod, "DOWNLOADS_DIR", tmp_path)
    monkeypatch.setattr(worker_mod, "PARTS_DIR", tmp_path / "parts")
    # Skip the real wait until each 1h-apart slot (spacing is asserted
    # on the stored scheduled_at values instead).
    monkeypatch.setattr(JobEngine, "_wait_until_slot", lambda self, part: None)
    eng = JobEngine(
        tmp_state,
        downloader=fake_downloader_factory(tmp_path),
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


def test_full_pipeline_success(qapp, engine, tmp_path):
    engine.request_upload.connect(
        lambda page, part: engine.deliver_upload_result(True, "https://fb/post/1")
    )
    job = engine.add_job("https://www.youtube.com/watch?v=abc123", part_len_s=600, crop="center")
    assert wait_until(lambda: job.status in ("done", "done_with_errors", "failed"), timeout=30)
    assert job.status == "done"
    assert len(job.parts) == 8  # 72 min at 10 min, last part 2 min
    assert job.parts[-1].end_s - job.parts[-1].start_s == 120
    assert all(p.status == "scheduled" for p in job.parts)
    # Slots really are 1 hour apart.
    from datetime import datetime

    slots = [datetime.fromisoformat(p.scheduled_at) for p in job.parts]
    assert (slots[1] - slots[0]).total_seconds() == 3600
    # Titles carry Part N and the hashtags (v1.4.10).
    assert job.parts[0].title == "Mega Drama Episode — Part 1 #drama #episode"
    assert job.parts[7].title == "Mega Drama Episode — Part 8 #drama #episode"
    # Cleanup: part files AND the original download are gone.
    assert not (tmp_path / "video.mp4").exists()
    for p in job.parts:
        assert not p.file or not __import__("pathlib").Path(p.file).exists()


def test_failed_upload_keeps_files_for_retry(qapp, engine, tmp_path):
    engine.request_upload.connect(
        lambda page, part: engine.deliver_upload_result(False, "composer button not found")
    )
    job = engine.add_job("https://www.youtube.com/watch?v=abc123", part_len_s=600, crop="center")
    assert wait_until(lambda: job.status in ("done", "done_with_errors", "failed"), timeout=30)
    assert job.status == "done_with_errors"
    assert all(p.status == "failed" for p in job.parts)
    # Files are KEPT for retry — nothing was deleted.
    assert (tmp_path / "video.mp4").exists()
    for p in job.parts:
        assert p.file and __import__("pathlib").Path(p.file).exists()


def test_no_page_selected_fails_job_with_clear_error(qapp, tmp_state, tmp_path, monkeypatch):
    monkeypatch.setattr(worker_mod, "DOWNLOADS_DIR", tmp_path)
    monkeypatch.setattr(worker_mod, "PARTS_DIR", tmp_path / "parts")
    monkeypatch.setattr(JobEngine, "_wait_until_slot", lambda self, part: None)
    eng = JobEngine(
        tmp_state,
        downloader=fake_downloader_factory(tmp_path),
        metadata_fn=fake_metadata,
        runner=FakeRunner(),
    )
    # No page set on purpose.
    job = eng.add_job("https://www.youtube.com/watch?v=abc123", part_len_s=600, crop="center")
    assert wait_until(lambda: job.status in ("done", "done_with_errors", "failed"), timeout=30)
    assert job.status == "failed"
    assert "No Facebook Page selected" in (job.error or "")


def test_jobs_run_one_after_another(qapp, engine):
    engine.request_upload.connect(
        lambda page, part: engine.deliver_upload_result(True, "https://fb/post/1")
    )
    j1 = engine.add_job("https://www.youtube.com/watch?v=aaa", part_len_s=600, crop="center")
    j2 = engine.add_job("https://www.youtube.com/watch?v=bbb", part_len_s=600, crop="center")
    assert wait_until(
        lambda: j1.status == "done" and j2.status == "done", timeout=60
    )
