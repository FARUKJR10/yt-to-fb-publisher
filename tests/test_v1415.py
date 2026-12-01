"""v1.4.15 — one playlist per video: all parts of one video go into
ONE Facebook Page playlist, created in Meta Business Suite after the
first part publishes, with every later part added to it.

The playlist work is browser-driven (Business Suite, no Graph API)
and FAIL-SOFT throughout: a failed creation never fails the part or
the job (it retries on the next publish), a failed add never fails
the part or the job, and a job with no playlist still completes
normally. The playlist id is stored in the job state so a restart
resumes it instead of creating a duplicate.
"""

import time
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication

import config
import ui as ui_mod
import worker as worker_mod
from playlist import extract_playlist_id, playlist_title_for_job
from state import StateStore
from ui import MainWindow
from worker import Job, JobEngine, Part


def test_version_is_1_4_15():
    assert config.VERSION == "1.4.15"


def test_playlist_title_for_job():
    assert playlist_title_for_job("Mega Drama Episode") == "Mega Drama Episode"
    assert playlist_title_for_job("  spaced   title  ") == "spaced title"
    assert playlist_title_for_job("") == "Video Parts"
    assert playlist_title_for_job("   ") == "Video Parts"
    assert len(playlist_title_for_job("x" * 500)) == 200


def test_extract_playlist_id():
    assert extract_playlist_id(
        "https://business.facebook.com/latest/content/playlists/123456789"
    ) == "123456789"
    assert extract_playlist_id(
        "https://business.facebook.com/content?playlist_id=98765"
    ) == "98765"
    assert extract_playlist_id("https://business.facebook.com/latest/content") is None
    assert extract_playlist_id("") is None
    assert extract_playlist_id("not a url") is None


# ------------------------------------------------------------------ engine fakes
# Same pattern as tests/test_worker.py: fake download/cut, no slot waits.

class FakeRunner:
    """Pretends ffmpeg succeeded and creates the output file."""

    def __call__(self, cmd):
        out = cmd[-1]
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
    # Skip the real wait until each 1h-apart slot.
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


def wire_uploads_ok(engine):
    """Every upload succeeds at once, with a per-part post URL."""
    engine.request_upload.connect(
        lambda page, part: engine.deliver_upload_result(
            True, f"https://fb/post/{part['no']}"
        )
    )


def wire_playlist(engine, create_result=("pl-1", "https://business.facebook.com/playlists/pl-1"), add_ok=True):
    """Fake the browser side of playlists; record every request.

    ``create_result`` None simulates a failed creation; ``add_ok``
    False simulates a failed add. Returns the recorders.
    """
    rec = {"creates": [], "adds": []}

    def on_create(page, payload):
        rec["creates"].append(payload)
        if create_result is None:
            engine.deliver_playlist_create(payload["job_id"], None, None)
        else:
            engine.deliver_playlist_create(
                payload["job_id"], create_result[0], create_result[1]
            )

    def on_add(page, payload):
        rec["adds"].append(payload["part_no"])
        engine.deliver_playlist_add(payload["job_id"], payload["part_no"], add_ok)

    engine.request_playlist_create.connect(on_create)
    engine.request_playlist_add.connect(on_add)
    return rec


def test_playlist_created_once_and_parts_added_in_order(qapp, engine, tmp_state):
    """(b+e) The first publish creates ONE playlist (title = video
    title); every part is added to it, in part order; the id is
    stored in the job state."""
    wire_uploads_ok(engine)
    rec = wire_playlist(engine)
    job = engine.add_job("https://www.youtube.com/watch?v=abc123", part_len_s=600, crop="center")
    assert wait_until(lambda: job.status in ("done", "done_with_errors", "failed"), timeout=30)
    assert job.status == "done"
    assert len(job.parts) == 8
    assert all(p.status == "scheduled" for p in job.parts)
    # (b) Exactly one creation, with the video title.
    assert len(rec["creates"]) == 1
    assert rec["creates"][0]["title"] == "Mega Drama Episode"
    assert job.playlist_id == "pl-1"
    assert job.playlist_url == "https://business.facebook.com/playlists/pl-1"
    # (e) Every part added, in order.
    assert rec["adds"] == [1, 2, 3, 4, 5, 6, 7, 8]
    assert all(p.playlist_added for p in job.parts)
    # Persisted: a restart reads the playlist id from state.json.
    stored = tmp_state.data["jobs"][0]
    assert stored["playlist_id"] == "pl-1"
    assert stored["playlist_url"] == "https://business.facebook.com/playlists/pl-1"


def test_failed_playlist_creation_does_not_fail_job(qapp, engine, tmp_state):
    """(c) Creation fails: the parts stay published, the job
    completes, and creation is retried on the next publish."""
    wire_uploads_ok(engine)
    rec = wire_playlist(engine, create_result=None)
    job = engine.add_job("https://www.youtube.com/watch?v=abc123", part_len_s=2160, crop="center")
    assert wait_until(lambda: job.status in ("done", "done_with_errors", "failed"), timeout=30)
    assert job.status == "done"
    assert len(job.parts) == 2
    assert all(p.status == "scheduled" for p in job.parts)
    assert job.playlist_id is None
    # Retried once per published part (after Part 1, then Part 2).
    assert len(rec["creates"]) == 2
    assert rec["adds"] == []
    details = [r["detail"] for r in tmp_state.data["report"] if r["status"] == "playlist"]
    assert any("could not be created" in d.lower() for d in details)


def test_failed_add_does_not_fail_job(qapp, engine, tmp_state):
    """(d) The playlist exists but adding fails: the parts stay
    published, the job completes, the failure is only logged."""
    wire_uploads_ok(engine)
    rec = wire_playlist(engine, add_ok=False)
    job = engine.add_job("https://www.youtube.com/watch?v=abc123", part_len_s=600, crop="center")
    assert wait_until(lambda: job.status in ("done", "done_with_errors", "failed"), timeout=30)
    assert job.status == "done"
    assert all(p.status == "scheduled" for p in job.parts)
    assert job.playlist_id == "pl-1"
    assert rec["adds"] == [1, 2, 3, 4, 5, 6, 7, 8]
    assert not any(p.playlist_added for p in job.parts)
    details = [r["detail"] for r in tmp_state.data["report"] if r["status"] == "playlist"]
    assert sum("could not add part" in d.lower() for d in details) == 8


def test_resume_reuses_playlist_no_second_create(qapp, engine, tmp_state, tmp_path, monkeypatch):
    """(b, resume) A restarted job with a stored playlist id never
    creates a second one — and already-published parts that were
    never added get added now, before the re-uploaded parts."""
    parts_dir = tmp_path / "parts"
    parts_dir.mkdir(parents=True, exist_ok=True)
    src = tmp_path / "video.mp4"
    src.write_bytes(b"fake-source")

    def _part(no, start, end, status, published_url=None, playlist_added=False, with_file=True):
        p = Part(
            no=no, start_s=start, end_s=end,
            title=f"Mega Drama Episode — Part {no} #drama #episode",
            status=status, published_url=published_url,
            playlist_added=playlist_added,
            scheduled_at="2026-12-01T10:00:00",
        )
        if with_file:
            f = parts_dir / f"job9_part{no:02d}.mp4"
            f.write_bytes(b"fake-media")
            p.file = str(f)
        return p

    job = Job(
        id="job9", url="https://www.youtube.com/watch?v=abc123",
        title="Mega Drama Episode", duration_s=1800, part_len_s=600,
        status="done_with_errors", source_file=str(src),
        playlist_id="pl-1",
        playlist_url="https://business.facebook.com/playlists/pl-1",
        parts=[
            _part(1, 0, 600, "scheduled", published_url="https://fb/post/1",
                  playlist_added=False, with_file=False),
            _part(2, 600, 1200, "failed", with_file=True),
            _part(3, 1200, 1800, "cut", with_file=True),
        ],
    )
    tmp_state.upsert_job(job.to_dict())

    wire_uploads_ok(engine)
    rec = wire_playlist(engine)
    restored = engine.restore_failed_jobs()
    assert restored == ["job9"]
    restored_job = next(j for j in engine.jobs if j.id == "job9")
    assert wait_until(lambda: restored_job.status in ("done", "done_with_errors", "failed"), timeout=30)
    assert restored_job.status == "done"
    # No second playlist was created.
    assert rec["creates"] == []
    assert restored_job.playlist_id == "pl-1"
    # Part 1 (resume flush) first, then 2 and 3 in publish order.
    assert rec["adds"] == [1, 2, 3]
    assert all(p.playlist_added for p in restored_job.parts)


# ------------------------------------------------------------------ UI wiring

@pytest.fixture()
def window(qapp, tmp_path, monkeypatch):
    """MainWindow with state + WebEngine profile redirected to a temp dir."""
    monkeypatch.setattr(
        ui_mod, "StateStore", lambda *a, **k: StateStore(tmp_path / "state.json")
    )
    # Never touch the real ~/.config profile (Facebook login cookies)
    # from a test — the browser profile lives under this dir.
    monkeypatch.setattr(ui_mod, "WEBENGINE_PROFILE_DIR", tmp_path / "webengine")
    win = MainWindow()
    win.show()
    QApplication.processEvents()
    yield win
    win.close()
    win.deleteLater()
    QApplication.processEvents()


def test_on_request_playlist_create_routes_to_browser(window, monkeypatch):
    """The engine's create request reaches the browser's create_playlist."""
    bw = window._ensure_browser()
    calls = []
    monkeypatch.setattr(
        bw.browser, "create_playlist",
        lambda page, job_id, title: calls.append((page, job_id, title)),
    )
    page = {"id": "p1", "name": "Test Page"}
    window._on_request_playlist_create(page, {"job_id": "j1", "title": "Mega Drama"})
    assert calls == [(page, "j1", "Mega Drama")]


def test_on_request_playlist_add_routes_to_browser(window, monkeypatch):
    """The engine's add request reaches the browser's add_video_to_playlist."""
    bw = window._ensure_browser()
    calls = []
    monkeypatch.setattr(
        bw.browser, "add_video_to_playlist",
        lambda *a, **k: calls.append((a, k)),
    )
    page = {"id": "p1", "name": "Test Page"}
    window._on_request_playlist_add(page, {
        "job_id": "j1", "part_no": 2, "title": "Mega Drama — Part 2",
        "url": "https://fb/post/2", "playlist_id": "pl-1",
        "playlist_url": "https://business.facebook.com/playlists/pl-1",
        "playlist_title": "Mega Drama",
    })
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert args[0] is page
    assert args[1:5] == ("j1", "pl-1", 2, "Mega Drama — Part 2")
    assert kwargs["video_url"] == "https://fb/post/2"
    assert kwargs["playlist_url"] == "https://business.facebook.com/playlists/pl-1"


def test_on_request_playlist_create_failure_delivered_not_raised(window, monkeypatch):
    """If the browser call raises, the failure is delivered to the
    engine (playlist stays uncreated, nothing raises out of the slot)."""
    bw = window._ensure_browser()

    def boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(bw.browser, "create_playlist", boom)
    window.engine.jobs.append(Job(id="j1", url="https://www.youtube.com/watch?v=x"))
    window._on_request_playlist_create(
        {"id": "p1"}, {"job_id": "j1", "title": "Mega Drama"}
    )
    job = next(j for j in window.engine.jobs if j.id == "j1")
    assert job.playlist_id is None
    details = [r["detail"] for r in window.state.data["report"] if r["status"] == "playlist"]
    assert any("could not be created" in d.lower() for d in details)
