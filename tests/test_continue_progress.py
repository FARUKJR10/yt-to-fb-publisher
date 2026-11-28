"""Continue button + live progress bars (v1.1).

Covers: Continue disabled/enabled states, Continue loading the video
info, invalid links, real download/cut/upload progress signals, the
overall-progress math, and the UI bars updating live.
"""

import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

import downloader
import ui as ui_mod
import worker as worker_mod
from state import StateStore
from ui import MainWindow
from worker import Job, JobEngine, Part, build_parts_for_job, overall_progress


@pytest.fixture()
def window(qapp, tmp_path, monkeypatch):
    """MainWindow with state redirected to a temp dir."""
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


def pump(seconds=2.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.05)
    QApplication.processEvents()


# ---------------------------------------------------------------- Continue

def test_continue_disabled_without_link(window):
    assert window.continue_btn is not None
    assert window.continue_btn.text() == "Continue"
    assert not window.continue_btn.isEnabled()


def test_continue_enabled_once_link_typed(window):
    window.link_edit.setText("https://www.youtube.com/watch?v=abc123")
    QApplication.processEvents()
    assert window.continue_btn.isEnabled()
    window.link_edit.setText("")
    QApplication.processEvents()
    assert not window.continue_btn.isEnabled()


def test_continue_loads_video_info(window, monkeypatch):
    monkeypatch.setattr(
        downloader,
        "extract_info",
        lambda url: {
            "video_id": "x",
            "title": "Continue Drama",
            "duration": 4320,
            "webpage_url": url,
            "thumbnail": "",
        },
    )
    window.link_edit.setText("https://www.youtube.com/watch?v=abc123")
    QApplication.processEvents()
    assert window.continue_btn.isEnabled()
    window.continue_btn.click()
    pump(2.0)
    assert window.vtitle.text() == "Continue Drama"
    assert "8 parts" in window.bignum.text()  # 72 min / 10 min, last part 2 min


def test_continue_with_invalid_link_warns_and_does_not_fetch(window, monkeypatch):
    calls = []
    monkeypatch.setattr(
        QMessageBox, "warning", lambda *a, **k: calls.append(a) or QMessageBox.StandardButton.Ok
    )
    fetched = []
    monkeypatch.setattr(
        downloader, "extract_info", lambda url: fetched.append(url) or {}
    )
    window.link_edit.setText("https://not-youtube.example/watch?v=1")
    QApplication.processEvents()
    window.continue_btn.click()
    pump(0.5)
    assert calls, "expected a warning for a non-YouTube link"
    assert not fetched
    assert window.vtitle.text() == "Paste a YouTube link to begin"


# ---------------------------------------------------------------- engine progress

class FakeRunner:
    """Pretends ffmpeg succeeded and creates the output file."""

    def __call__(self, cmd):
        out = cmd[-1]
        if out.endswith((".mp4", ".jpg")):
            Path(out).parent.mkdir(parents=True, exist_ok=True)
            with open(out, "wb") as fh:
                fh.write(b"fake-media")
        return SimpleNamespace(returncode=0, stderr="")


class FakeCutRunner:
    """Pretends ffmpeg cut with live time-based progress callbacks."""

    def __call__(self, cmd, duration_s, progress_cb):
        for pct in (0, 50, 100):
            progress_cb(pct)
        out = cmd[-1]
        if out.endswith(".mp4"):
            Path(out).parent.mkdir(parents=True, exist_ok=True)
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
    monkeypatch.setattr(JobEngine, "_wait_until_slot", lambda self, part: None)
    eng = JobEngine(
        tmp_state,
        downloader=fake_downloader_factory(tmp_path),
        metadata_fn=fake_metadata,
        runner=FakeRunner(),
        cut_runner=FakeCutRunner(),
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


def test_progress_advances_through_download_cut_upload(qapp, engine):
    seen = []
    engine.progress_changed.connect(
        lambda job_id, part_no, stage, pct: seen.append((part_no, stage, pct))
    )
    overall = []
    engine.overall_changed.connect(
        lambda job_id, pct, label: overall.append((pct, label))
    )

    def on_upload(page, part):
        # The browser reports real composer steps; the engine maps them.
        engine.note_upload_step("open_composer")
        engine.note_upload_step("choose_file")
        engine.deliver_upload_result(True, "https://fb/post/1")

    engine.request_upload.connect(on_upload)
    job = engine.add_job("https://www.youtube.com/watch?v=abc123", part_len_s=600, crop="center")
    assert wait_until(lambda: job.status in ("done", "done_with_errors", "failed"), timeout=30)
    assert job.status == "done"

    download_pcts = [pct for (no, stage, pct) in seen if no is None and stage == "download"]
    assert 50 in download_pcts and 100 in download_pcts
    cut_pcts = sorted({pct for (no, stage, pct) in seen if stage == "cut"})
    assert cut_pcts == [0, 50, 100]
    upload_pcts = sorted({pct for (no, stage, pct) in seen if stage == "upload"})
    assert 10 in upload_pcts and 25 in upload_pcts and 100 in upload_pcts
    assert job.download_pct == 100
    assert all(p.progress == 100 and p.stage == "upload" for p in job.parts)
    assert overall and overall[-1][0] == 100
    assert "scheduled" in overall[-1][1]


def test_overall_progress_math():
    job = Job(id="j1", url="u", status="downloading", download_pct=42)
    pct, label = overall_progress(job)
    assert (pct, label) == (42, "Downloading 42%")

    parts = build_parts_for_job(
        Job(id="j2", url="u", duration_s=4320, part_len_s=600),
        "Mega Drama", "desc", "#drama",
    )
    job2 = Job(id="j2", url="u", status="cutting", parts=parts)
    job2.parts[0].status = "cut"
    job2.parts[0].progress = 100
    job2.parts[1].status = "cutting"
    job2.parts[1].progress = 50
    job2.parts[1].stage = "cut"
    pct, label = overall_progress(job2)
    assert pct == 18  # (1 + 0.5) / 8 = 18%
    assert label.startswith("Cutting Part 2 of 8")

    job3 = Job(id="j3", url="u", status="uploading", parts=parts)
    for p in job3.parts[:2]:
        p.status = "scheduled"
        p.progress = 100
    job3.parts[2].status = "uploading"
    job3.parts[2].progress = 62
    job3.parts[2].stage = "upload"
    pct, label = overall_progress(job3)
    assert pct == 32  # (2 + 0.62) / 8 = 32%
    assert label == "Part 3 of 8 uploading — 32%"


def test_note_upload_step_ignores_unknown_steps_and_no_active_part(qapp, engine):
    # No upload in flight: nothing emitted, no crash.
    engine.note_upload_step("choose_file")
    engine.note_upload_step("not_a_step")


# ---------------------------------------------------------------- UI bars

def test_part_progress_display():
    from ui import MainWindow as MW

    assert MW._part_progress_display(Part(no=1, start_s=0, end_s=600)) == (0, "Queued")
    assert MW._part_progress_display(
        Part(no=1, start_s=0, end_s=600, stage="cut", progress=62, status="cutting")
    ) == (62, "Cutting 62%")
    assert MW._part_progress_display(
        Part(no=1, start_s=0, end_s=600, stage="upload", progress=62, status="uploading")
    ) == (62, "Uploading 62%")
    assert MW._part_progress_display(
        Part(no=1, start_s=0, end_s=600, status="scheduled", progress=100)
    ) == (100, "Scheduled ✓")
    assert MW._part_progress_display(
        Part(no=1, start_s=0, end_s=600, status="cut", progress=100)
    ) == (100, "Cut ✓ — waiting for slot")


def test_queue_rows_show_bars_and_update_live(window):
    parts = build_parts_for_job(
        Job(id="j9", url="u", duration_s=4320, part_len_s=600),
        "Mega Drama", "desc", "#drama",
    )
    job = Job(id="j9", url="u", status="cutting", parts=parts)
    job.parts[0].status = "cut"
    job.parts[0].progress = 100
    job.parts[1].status = "cutting"
    job.parts[1].stage = "cut"
    job.parts[1].progress = 62
    window._current_job = job
    window._rebuild_queue()
    QApplication.processEvents()
    bar1 = window._row_bars[("j9", 1)]
    bar2 = window._row_bars[("j9", 2)]
    assert bar1.value() == 100 and bar1.format() == "Cut ✓ — waiting for slot"
    assert bar2.value() == 62 and bar2.format() == "Cutting 62%"
    # Live update without a rebuild: the bar moves in place.
    job.parts[1].progress = 87
    window._on_progress_changed("j9", 2, "cut", 87)
    QApplication.processEvents()
    assert bar2.value() == 87 and bar2.format() == "Cutting 87%"
    # Overall bar.
    window._on_overall_changed("j9", 45, "Part 3 of 18 uploading — 45%")
    assert window.overall_bar.value() == 45
    assert window.overall_bar.format() == "Part 3 of 18 uploading — 45%"


def test_screenshot_v11_for_manual_review(window, monkeypatch):
    """v1.1 screen: Continue button + per-part bars + overall bar."""
    monkeypatch.setattr(
        downloader,
        "extract_info",
        lambda url: {
            "video_id": "x",
            "title": "Mega Drama Episode",
            "duration": 4320,
            "webpage_url": url,
            "thumbnail": "",
        },
    )
    window.link_edit.setText("https://www.youtube.com/watch?v=abc123")
    QApplication.processEvents()
    window.continue_btn.click()
    pump(2.0)
    parts = build_parts_for_job(
        Job(id="j9", url="u", duration_s=4320, part_len_s=600),
        "Mega Drama", "desc", "#drama",
    )
    job = Job(id="j9", url="u", status="uploading", parts=parts)
    job.parts[0].status = "scheduled"
    job.parts[0].progress = 100
    job.parts[1].status = "scheduled"
    job.parts[1].progress = 100
    job.parts[2].status = "uploading"
    job.parts[2].stage = "upload"
    job.parts[2].progress = 62
    window._current_job = job
    window._rebuild_queue()
    window._on_overall_changed("j9", 32, "Part 3 of 8 uploading — 32%")
    QApplication.processEvents()
    shot_dir = Path(__file__).parent / "_screenshots"
    shot_dir.mkdir(exist_ok=True)
    shot = shot_dir / "v11-continue-progress.png"
    pix = window.grab()
    assert not pix.isNull()
    assert pix.save(str(shot), "PNG")
    assert shot.stat().st_size > 10_000
