"""v1.4.7 — stall-based upload wait, _poll_js watchdog, language-
independent encode-ready check.

The owner's 2026-11-30 run (Hindi drama 2:15:23, 13 parts, Page
"Drama Vox"): Parts 3 and 4 both failed with "upload timed out".
Root cause, read from the code: the worker waited a FIXED 15 minutes
for the browser to finish a part, but an 11-minute 1080p part is
several hundred MB and on a slow connection Facebook needs longer
than 15 minutes to accept + process it — so the worker killed two
uploads that were still going. Three fixes:

1. Worker wait is stall-based: up to UPLOAD_MAX_WAIT_S (2 h) as long
   as the browser keeps reporting steps (the encode heartbeat reports
   every 60 s), and it fails only when nothing has been heard for
   UPLOAD_STALL_S (20 min) or the absolute cap is hit.
2. _poll_js gets a watchdog: a lost JS callback (page reload,
   renderer stall while a big file uploads) used to stop the tick
   chain silently so neither on_ok nor on_fail ever ran. The watchdog
   guarantees on_fail at the deadline.
3. The encode-ready check no longer depends on English text alone
   ("video is ready" never matches a Bengali/Hindi UI): a video
   preview with no upload progress visible also counts as ready.
"""

import threading
import time
from datetime import datetime

import pytest
from PySide6.QtWidgets import QApplication

import worker as worker_mod
from uploader import _ENCODE_READY_JS, FacebookBrowser
from worker import Job, JobEngine, Part

# ------------------------------------------------------------------ helpers


def _make_engine(tmp_state):
    """Minimal engine: no downloader/metadata/runner work is needed."""
    return JobEngine(
        tmp_state,
        downloader=lambda *a, **k: None,
        metadata_fn=lambda *a, **k: {},
        runner=lambda *a, **k: None,
    )


def _make_job_with_cut_part():
    part = Part(
        no=1,
        start_s=0,
        end_s=660,
        file="",
        thumb="",
        title="Test Part 1",
        status="cut",
        scheduled_at=datetime.now().isoformat(timespec="seconds"),
    )
    job = Job(id="testjob1", url="https://www.youtube.com/watch?v=test123")
    job.parts = [part]
    return job, part


def _pump(app, seconds):
    """Process Qt events for ``seconds`` (lets QTimer fire)."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()


# ------------------------------------------------------------------ worker wait


def test_wait_returns_result_when_browser_finishes(
    qapp, tmp_state, monkeypatch
):
    eng = _make_engine(tmp_state)
    monkeypatch.setattr(worker_mod, "UPLOAD_STALL_S", 60)
    monkeypatch.setattr(worker_mod, "UPLOAD_MAX_WAIT_S", 60)
    monkeypatch.setattr(worker_mod, "UPLOAD_WAIT_POLL_S", 0.02)

    def deliver_later():
        time.sleep(0.15)
        eng.deliver_upload_result(True, "https://fb/post/9")

    t = threading.Thread(target=deliver_later, daemon=True)
    t.start()
    ok, result = eng._wait_for_upload_result()
    t.join(timeout=5)
    assert ok is True
    assert result == "https://fb/post/9"


def test_wait_fails_stalled_when_browser_goes_silent(
    qapp, tmp_state, monkeypatch
):
    eng = _make_engine(tmp_state)
    monkeypatch.setattr(worker_mod, "UPLOAD_STALL_S", 0.3)
    monkeypatch.setattr(worker_mod, "UPLOAD_MAX_WAIT_S", 60)
    monkeypatch.setattr(worker_mod, "UPLOAD_WAIT_POLL_S", 0.02)
    started = time.monotonic()
    ok, result = eng._wait_for_upload_result()
    elapsed = time.monotonic() - started
    assert ok is False
    assert "stalled" in result
    # Fast: the stall, not the old fixed 15-minute wall, ends the wait.
    assert elapsed < 5


def test_wait_survives_heartbeats_until_absolute_cap(
    qapp, tmp_state, monkeypatch
):
    eng = _make_engine(tmp_state)
    monkeypatch.setattr(worker_mod, "UPLOAD_STALL_S", 0.3)
    monkeypatch.setattr(worker_mod, "UPLOAD_MAX_WAIT_S", 1.0)
    monkeypatch.setattr(worker_mod, "UPLOAD_WAIT_POLL_S", 0.02)
    stop = threading.Event()

    def heartbeat():
        while not stop.is_set():
            eng.note_upload_step("wait_encode", "still uploading…")
            time.sleep(0.1)

    t = threading.Thread(target=heartbeat, daemon=True)
    t.start()
    started = time.monotonic()
    ok, result = eng._wait_for_upload_result()
    elapsed = time.monotonic() - started
    stop.set()
    t.join(timeout=5)
    assert ok is False
    # Heartbeats kept it alive past the 0.3 s stall window — only the
    # absolute cap ended it.
    assert "timed out" in result
    assert elapsed >= 1.0


def test_note_upload_step_refreshes_stall_timer(qapp, tmp_state):
    eng = _make_engine(tmp_state)
    assert eng._last_upload_step_at is None
    before = time.monotonic()
    eng.note_upload_step("wait_encode", "still uploading…")
    assert eng._last_upload_step_at is not None
    assert eng._last_upload_step_at >= before
    # A step with no % mapping still counts as proof of life.
    eng._last_upload_step_at = None
    eng.note_upload_step("unknown_step_xyz", "heartbeat")
    assert eng._last_upload_step_at is not None


def test_attempt_upload_fails_fast_on_silent_browser(
    qapp, tmp_state, monkeypatch
):
    eng = _make_engine(tmp_state)
    monkeypatch.setattr(JobEngine, "_wait_until_slot", lambda self, part: None)
    monkeypatch.setattr(worker_mod, "UPLOAD_STALL_S", 0.3)
    monkeypatch.setattr(worker_mod, "UPLOAD_MAX_WAIT_S", 60)
    monkeypatch.setattr(worker_mod, "UPLOAD_WAIT_POLL_S", 0.02)
    # The browser never answers: no result is ever delivered.
    eng.request_upload.connect(lambda page, part: None)
    job, part = _make_job_with_cut_part()
    started = time.monotonic()
    ok = eng._attempt_upload(job, part)
    elapsed = time.monotonic() - started
    assert ok is False
    assert part.status == "failed"
    assert part.error is not None and "stalled" in part.error
    assert part.attempts == 1
    assert elapsed < 5  # the old code would have waited 15 minutes here


def test_attempt_upload_still_succeeds_when_browser_finishes(
    qapp, tmp_state, monkeypatch
):
    eng = _make_engine(tmp_state)
    monkeypatch.setattr(JobEngine, "_wait_until_slot", lambda self, part: None)
    monkeypatch.setattr(worker_mod, "UPLOAD_STALL_S", 60)
    monkeypatch.setattr(worker_mod, "UPLOAD_MAX_WAIT_S", 60)
    monkeypatch.setattr(worker_mod, "UPLOAD_WAIT_POLL_S", 0.02)

    def on_upload(page, part):
        eng.deliver_upload_result(True, "https://fb/post/7")

    eng.request_upload.connect(on_upload)
    job, part = _make_job_with_cut_part()
    ok = eng._attempt_upload(job, part)
    assert ok is True
    assert part.status == "scheduled"
    assert part.progress == 100


# ------------------------------------------------------------------ _poll_js watchdog


def test_poll_js_watchdog_fires_when_callback_is_lost(qapp):
    """A _run_js that never calls back must still end in on_fail."""
    browser = FacebookBrowser.__new__(FacebookBrowser)
    browser._shutdown = False
    browser._run_js = lambda code, cb: None  # callback lost: never fires
    calls: dict[str, int] = {"ok": 0, "fail": 0}
    browser._poll_js(
        "1",
        lambda r: bool(r),
        lambda r: calls.__setitem__("ok", calls["ok"] + 1),
        lambda: calls.__setitem__("fail", calls["fail"] + 1),
        timeout_s=0.2,
    )
    _pump(qapp, 2.5)
    assert calls == {"ok": 0, "fail": 1}


def test_poll_js_watchdog_does_not_double_fire(qapp):
    """When the normal path calls on_fail at the deadline, the watchdog
    must not call it a second time."""
    browser = FacebookBrowser.__new__(FacebookBrowser)
    browser._shutdown = False
    # Callback always arrives, but never satisfies expect().
    browser._run_js = lambda code, cb: cb(False)
    calls: dict[str, int] = {"ok": 0, "fail": 0}
    browser._poll_js(
        "1",
        lambda r: bool(r),
        lambda r: calls.__setitem__("ok", calls["ok"] + 1),
        lambda: calls.__setitem__("fail", calls["fail"] + 1),
        timeout_s=0.2,
    )
    _pump(qapp, 2.5)
    assert calls == {"ok": 0, "fail": 1}


def test_poll_js_ok_still_wins(qapp):
    browser = FacebookBrowser.__new__(FacebookBrowser)
    browser._shutdown = False
    browser._run_js = lambda code, cb: cb(True)
    calls: dict[str, int] = {"ok": 0, "fail": 0}
    browser._poll_js(
        "1",
        lambda r: bool(r),
        lambda r: calls.__setitem__("ok", calls["ok"] + 1),
        lambda: calls.__setitem__("fail", calls["fail"] + 1),
        timeout_s=5,
        interval_ms=50,
    )
    _pump(qapp, 0.5)
    assert calls == {"ok": 1, "fail": 0}


# ------------------------------------------------------------------ encode-ready JS


def test_encode_ready_js_has_language_independent_path():
    # English text alone never matches a Bengali/Hindi UI.
    assert "video is ready" in _ENCODE_READY_JS
    # Video preview present + no % progress + no progress bar.
    assert "querySelector('video')" in _ENCODE_READY_JS
    assert "progressbar" in _ENCODE_READY_JS
    assert "%" in _ENCODE_READY_JS
    assert "role=\"dialog\"" in _ENCODE_READY_JS


def test_upload_wait_constants_sane():
    import config

    assert config.UPLOAD_MAX_WAIT_S == 2 * 60 * 60
    assert config.UPLOAD_STALL_S == 20 * 60
    assert config.UPLOAD_ENCODE_WAIT_S == 900
    assert config.UPLOAD_STALL_S < config.UPLOAD_MAX_WAIT_S
    assert config.VERSION == "1.4.11"
