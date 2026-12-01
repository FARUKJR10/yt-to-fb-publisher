"""v1.4.11 — direct file attach (no file dialog).

Root cause (proven on this VM, Qt WebEngine): Chromium refuses the
file chooser from programmatic JS clicks — "File chooser dialog can
only be shown with a user activation". Every JS-click variant scored
0 chooseFiles calls, QTest synthetic mouse clicks scored 0 too, so
the whole v1.4.4-v1.4.10 attach path (media-button click + label /
input clicks) could NEVER open the chooser — and the owner's Parts
1-13 all failed with "file chooser never opened", chooser_calls == 0
every time.

Fix: the app serves the part file over a loopback HTTP server and
the page fetches it and assigns it to the file input with a
DataTransfer — proven against a real https page (input held files=1,
no dialog, no user activation). Parts that burned both attempts on
the old bug get those attempts forgiven so Upload Now / Schedule All
retries them.

v1.4.16 — the chooser fallback is GONE (it could never open a
chooser, and its 3 rounds x ~25 s burned ~2 min per part). A
failed attach fails fast: one server restart + one fetch retry
when the server was down, otherwise at once, with the fetch
error named. The fetch URL is now fixed at
http://localhost:3103 — the one loopback origin Facebook's CSP
allows (http://127.0.0.1:* is blocked before any packet is sent).
"""

import json
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QUrl
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QApplication

import config
import worker as worker_mod
from config import VERSION
from loopback_server import LoopbackFileServer
from uploader import (
    _FETCH_ATTACH_DIAG_JS,
    _SET_FILE_VIA_FETCH_JS,
    FacebookBrowser,
    attach_diag_from_js,
    fetch_attach_result_from_js,
)
from worker import (
    ATTACH_FAILURE_MARKER,
    MAX_UPLOAD_ATTEMPTS,
    Job,
    JobEngine,
    Part,
    reset_attach_failed_attempts,
)

NOW = datetime(2026, 12, 1, 15, 0)  # fixed "now" for slot math
FUTURE = datetime(2026, 12, 1, 19, 0)


# ------------------------------------------------------------------ version


def test_version_is_1_4_12():
    assert VERSION == "1.4.16"
    assert FacebookBrowser.attach_fetch_wait_s == 120


# ------------------------------------------------------------------ loopback server


def _get(url):
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=10) as resp:
        return resp.status, dict(resp.headers), resp.read()


def test_loopback_serves_file_with_cors(tmp_path):
    root = tmp_path / "cache"
    (root / "parts").mkdir(parents=True)
    data = b"\x00\x00\x00\x18ftypmp42" + b"video-bytes" * 100
    (root / "parts" / "part01.mp4").write_bytes(data)
    server = LoopbackFileServer(root)
    server.start()
    try:
        assert server.base_url is not None
        status, headers, body = _get(server.url_for(root / "parts" / "part01.mp4"))
        assert status == 200
        assert body == data
        assert headers.get("Access-Control-Allow-Origin") == "*"
        assert headers.get("Content-Length") == str(len(data))
    finally:
        server.stop()


def test_loopback_refuses_paths_outside_root(tmp_path):
    root = tmp_path / "cache"
    root.mkdir()
    (root / "part01.mp4").write_bytes(b"ok")
    outside = tmp_path / "secret.mp4"
    outside.write_bytes(b"secret")
    server = LoopbackFileServer(root)
    server.start()
    try:
        # url_for: no URL exists for a file outside the root.
        assert server.url_for(outside) is None
        assert server.url_for(tmp_path / "nope.mp4") is None
        # Direct request: ../ escape and absolute outside paths 404.
        for bad in ("/..%2Fsecret.mp4", "/../secret.mp4", "/%2e%2e/secret.mp4"):
            with pytest.raises(urllib.error.HTTPError) as exc:
                _get(server.base_url + bad)
            assert exc.value.code == 404
        # A missing file inside the root 404s too.
        with pytest.raises(urllib.error.HTTPError) as exc:
            _get(server.base_url + "/missing.mp4")
        assert exc.value.code == 404
    finally:
        server.stop()


def test_loopback_options_preflight(tmp_path):
    root = tmp_path / "cache"
    root.mkdir()
    server = LoopbackFileServer(root)
    server.start()
    try:
        req = urllib.request.Request(server.base_url + "/x.mp4", method="OPTIONS")
        with urllib.request.urlopen(req, timeout=10) as resp:
            assert resp.status == 204
            assert resp.headers.get("Access-Control-Allow-Origin") == "*"
    finally:
        server.stop()


def test_loopback_url_for_needs_started_server(tmp_path):
    server = LoopbackFileServer(tmp_path)
    assert server.base_url is None
    assert server.url_for(tmp_path / "part01.mp4") is None
    server.stop()  # never started — must not raise


# ------------------------------------------------------------------ fetch JS


def test_fetch_js_targets_dialog_input_first():
    js = _SET_FILE_VIA_FETCH_JS
    assert js.index('[role="dialog"]') < js.index("document.querySelectorAll('input[type=file]')")
    assert "querySelector('input[type=file]:not([disabled])')" in js


def test_fetch_js_uses_fetch_datatransfer_and_change():
    js = _SET_FILE_VIA_FETCH_JS
    assert "fetch(url)" in js
    assert "new File([blob], filename, {type: 'video/mp4'})" in js
    assert "new DataTransfer()" in js
    assert "inp.files = dt.files" in js
    assert "dispatchEvent(new Event('change', {bubbles: true}))" in js
    assert "dispatchEvent(new Event('input', {bubbles: true}))" in js
    # The result goes to window.__attach_result — runJavaScript does
    # NOT await promises, so a returned promise would come back ''.
    assert "window.__attach_result = JSON.stringify(obj)" in js
    assert "done({ok: false, error: 'no-file-input'})" in js
    assert "done({ok: false, error: 'fetch-' + resp.status})" in js


def test_fetch_diag_js_reports_fetch_result():
    assert "fetch_result" in _FETCH_ATTACH_DIAG_JS
    assert "window.__attach_result" in _FETCH_ATTACH_DIAG_JS
    # Same attach facts as the plain diagnostic.
    assert "inputs_with_files" in _FETCH_ATTACH_DIAG_JS


# ------------------------------------------------------------------ fetch-result parsing


def test_fetch_result_parses():
    raw = json.dumps({"inputs": 2, "inputs_with_files": False, "fetch_result": {"ok": False, "error": "fetch-404"}})
    assert fetch_attach_result_from_js(raw) == {"ok": False, "error": "fetch-404"}
    raw_ok = json.dumps({"inputs": 1, "inputs_with_files": True, "fetch_result": {"ok": True, "files": 1}})
    assert fetch_attach_result_from_js(raw_ok) == {"ok": True, "files": 1}


def test_fetch_result_none_when_undecided():
    assert fetch_attach_result_from_js(None) is None
    assert fetch_attach_result_from_js("") is None
    assert fetch_attach_result_from_js("not json") is None
    # No fetch_result key yet — the fetch is still in flight.
    assert fetch_attach_result_from_js(json.dumps({"inputs": 1})) is None
    # A non-dict fetch_result is not a result.
    assert fetch_attach_result_from_js(json.dumps({"fetch_result": "x"})) is None


# ------------------------------------------------------------------ flow: fetch first, fail fast


def _stub_browser():
    """FacebookBrowser without Qt: stub the page, signals, JS and poll."""
    browser = FacebookBrowser.__new__(FacebookBrowser)
    browser.page = SimpleNamespace(chooser_calls=0)
    browser.upload_step = SimpleNamespace(emit=lambda *a: None)
    browser._fetch_tried = False
    browser._fetch_retried = False
    browser._upload = {"part": {"no": 1, "file": "/cache/parts/part01.mp4"}}
    browser._file_server = SimpleNamespace(
        url_for=lambda p: "http://localhost:3103/parts/part01.mp4"
    )
    browser._run_js_calls = []
    browser._poll_attach_calls = []
    browser._fail_attach_calls = []
    browser._on_file_attached_calls = []

    def run_js(code, cb):
        browser._run_js_calls.append(code)
        cb("")

    browser._run_js = run_js
    browser._poll_attach = lambda timeout_s, fetch_mode=False: (
        browser._poll_attach_calls.append((timeout_s, fetch_mode))
    )
    browser._fail_attach = lambda fetch_error=None: browser._fail_attach_calls.append(fetch_error)
    browser._on_file_attached = lambda: browser._on_file_attached_calls.append(True)
    return browser


def test_composer_open_tries_fetch_first():
    browser = _stub_browser()
    browser._on_composer_open()
    assert browser._fetch_tried is True
    assert len(browser._run_js_calls) == 1
    fetch_js = browser._run_js_calls[0]
    assert "http://localhost:3103/parts/part01.mp4" in fetch_js
    assert "part01.mp4" in fetch_js
    # …then polls in fetch mode with the fetch wait, not the 15 s one.
    assert browser._poll_attach_calls == [(120, True)]


def test_composer_open_fails_fast_when_server_unavailable():
    # v1.4.16 — no server, no fetch URL: fail at once naming the
    # cause. No 15 s chooser poll, no trigger rounds — those can
    # never open a chooser.
    browser = _stub_browser()
    browser._file_server = None
    browser._on_composer_open()
    assert browser._fetch_tried is True
    assert browser._run_js_calls == []  # no fetch JS ran
    assert browser._poll_attach_calls == []  # no chooser wait either
    assert browser._fail_attach_calls == ["loopback server unavailable"]


def _stub_browser_poll():
    """Stub that captures _poll_js so expect/on_ok can be driven by hand."""
    browser = FacebookBrowser.__new__(FacebookBrowser)
    browser.page = SimpleNamespace(chooser_calls=0)
    browser.upload_step = SimpleNamespace(emit=lambda *a: None)
    browser._fetch_tried = True
    browser._fetch_retried = False
    browser._file_server = object()  # server up
    browser._poll_js_calls = []
    browser._on_file_attached_calls = []
    browser._fail_attach_calls = []
    browser._restart_calls = []
    browser._try_fetch_calls = []

    def poll_js(code, expect, on_ok, on_fail, timeout_s, interval_ms=1500):
        browser._poll_js_calls.append((code, expect, on_ok, on_fail, timeout_s))

    browser._poll_js = poll_js
    browser._on_file_attached = lambda: browser._on_file_attached_calls.append(True)
    browser._fail_attach = lambda fetch_error=None: browser._fail_attach_calls.append(fetch_error)
    browser._restart_file_server = lambda: browser._restart_calls.append(True) or True
    browser._try_fetch_attach = lambda: browser._try_fetch_calls.append(True)
    return browser


def test_poll_attach_fetch_mode_uses_fetch_diag():
    browser = _stub_browser_poll()
    browser._poll_attach(timeout_s=120, fetch_mode=True)
    assert len(browser._poll_js_calls) == 1
    code, _expect, _on_ok, _on_fail, timeout = browser._poll_js_calls[0]
    assert code is _FETCH_ATTACH_DIAG_JS
    assert timeout == 120


def test_poll_attach_fetch_mode_verified_goes_to_encode():
    browser = _stub_browser_poll()
    browser._poll_attach(timeout_s=120, fetch_mode=True)
    _code, expect, on_ok, _on_fail, _t = browser._poll_js_calls[0]
    diag = json.dumps({"inputs": 2, "inputs_with_files": True, "video_count": 0,
                       "in_dialog": True, "fetch_result": {"ok": True, "files": 1}})
    assert expect(diag) is True
    on_ok(diag)
    assert browser._on_file_attached_calls == [True]


def test_poll_attach_fetch_mode_failed_fetch_fails_fast():
    # v1.4.16 — a definitive fetch failure fails the part at once
    # with the error named (the server is up here, so no restart
    # or retry applies). No chooser fallback, no rounds.
    browser = _stub_browser_poll()
    browser._poll_attach(timeout_s=120, fetch_mode=True)
    _code, expect, on_ok, _on_fail, _t = browser._poll_js_calls[0]
    diag = json.dumps({"inputs": 2, "inputs_with_files": False, "video_count": 0,
                       "in_dialog": True,
                       "fetch_result": {"ok": False, "error": "fetch-404"}})
    # A definitive fetch failure ends the wait early.
    assert expect(diag) is True
    on_ok(diag)
    assert browser._on_file_attached_calls == []
    assert browser._fail_attach_calls == ["fetch-404"]
    assert browser._restart_calls == []
    assert browser._try_fetch_calls == []


def test_poll_attach_fetch_mode_ok_without_files_keeps_waiting():
    browser = _stub_browser_poll()
    browser._poll_attach(timeout_s=120, fetch_mode=True)
    _code, expect, _on_ok, _on_fail, _t = browser._poll_js_calls[0]
    # Fetch claims ok but the input holds nothing yet — keep polling.
    diag = json.dumps({"inputs": 2, "inputs_with_files": False, "video_count": 0,
                       "in_dialog": True, "fetch_result": {"ok": True, "files": 0}})
    assert expect(diag) is False
    # Fetch still in flight (no result yet) — keep polling too.
    diag2 = json.dumps({"inputs": 2, "inputs_with_files": False, "video_count": 0,
                        "in_dialog": True, "fetch_result": None})
    assert expect(diag2) is False


def test_poll_attach_chooser_mode_ignores_fetch_result():
    browser = _stub_browser_poll()
    browser._poll_attach(timeout_s=15, fetch_mode=False)
    code, expect, _on_ok, _on_fail, _t = browser._poll_js_calls[0]
    assert "fetch_result" not in code
    # In chooser mode a fetch failure must NOT end the wait.
    diag = json.dumps({"inputs": 2, "inputs_with_files": False, "video_count": 0,
                       "in_dialog": True,
                       "fetch_result": {"ok": False, "error": "fetch-404"}})
    assert expect(diag) is False


# ------------------------------------------------------------------ attempt reset


def _part(no, status, attempts, error=None, file=""):
    return Part(no=no, start_s=0.0, end_s=600.0, file=file, status=status,
                attempts=attempts, error=error)


def test_reset_forgives_exhausted_attach_failures():
    parts = [
        _part(1, "failed", 2, "Video file was not attached — file chooser never opened; 4 file input(s)"),
        _part(2, "failed", 2, "Upload timed out"),
        _part(3, "failed", 1, "Video file was not attached — file chooser never opened"),
        _part(4, "scheduled", 2, "Video file was not attached — file chooser never opened"),
        _part(5, "failed", 2, None),
    ]
    assert reset_attach_failed_attempts(parts) == 1
    assert parts[0].attempts == 0  # exhausted + attach error -> forgiven
    assert parts[1].attempts == 2  # timeout -> never forgiven
    assert parts[2].attempts == 1  # attempts left -> no reset needed
    assert parts[3].attempts == 2  # already scheduled -> never touched
    assert parts[4].attempts == 2  # no error -> never forgiven


def test_reset_marker_matches_failure_detail():
    # The marker must match the real failure string the browser emits.
    from uploader import attach_failure_detail
    detail = attach_failure_detail(
        {"inputs": 4, "inputs_with_files": False, "video_count": 0, "in_dialog": True},
        0, "https://www.facebook.com/post/create",
    )
    assert ATTACH_FAILURE_MARKER in detail
    assert reset_attach_failed_attempts([_part(1, "failed", 2, detail)]) == 1


# ------------------------------------------------------------------ reset wired into Upload Now


def _make_job(tmp_path, job_id, specs):
    parts = []
    for no, st, has_file, attempts, slot in specs:
        f = tmp_path / f"part{no:02d}.mp4"
        if has_file:
            f.write_bytes(b"fake-part")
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
        status="done_with_errors",
        parts=parts,
        source_file=str(tmp_path / "video.mp4"),
        created_at=NOW.isoformat(timespec="seconds"),
    )


@pytest.fixture()
def engine(qapp, tmp_state, tmp_path, monkeypatch):
    monkeypatch.setattr(worker_mod, "DOWNLOADS_DIR", tmp_path)
    monkeypatch.setattr(worker_mod, "PARTS_DIR", tmp_path / "parts")
    monkeypatch.setattr(JobEngine, "_wait_until_slot", lambda self, part: None)
    eng = JobEngine(tmp_state, downloader=lambda *a, **k: {}, metadata_fn=lambda *a, **k: {},
                    runner=lambda cmd: SimpleNamespace(returncode=0, stderr=""))
    eng.set_page({"id": "p1", "name": "Test Page", "url": "https://www.facebook.com/p1/"})
    return eng


def test_upload_now_retries_attach_exhausted_parts(engine, tmp_path, monkeypatch):
    monkeypatch.setattr(JobEngine, "_ensure_running", lambda self: None)
    job = _make_job(
        tmp_path, "job1",
        [
            (1, "failed", True, 2, FUTURE),
            (2, "failed", True, 2, FUTURE + timedelta(hours=1)),
        ],
    )
    job.parts[0].error = "Video file was not attached — file chooser never opened; 4 file input(s)"
    job.parts[1].error = "Upload timed out"
    engine.jobs.append(job)
    moved = engine.upload_now_ready(now=NOW)
    # Only the attach-failed part is forgiven and re-queued.
    assert [(j, n) for j, n, _ in moved] == [("job1", 1)]
    assert job.parts[0].status == "cut"
    assert job.parts[0].attempts == 0
    assert job.parts[0].error is None
    assert job.parts[1].status == "failed"
    assert job.parts[1].attempts == 2


def test_schedule_all_retries_attach_exhausted_parts(engine, tmp_path, monkeypatch):
    monkeypatch.setattr(JobEngine, "_ensure_running", lambda self: None)
    job = _make_job(
        tmp_path, "job1",
        [(1, "failed", True, 2, NOW - timedelta(hours=1))],
    )
    job.parts[0].error = "Video file was not attached — file chooser never opened"
    engine.jobs.append(job)
    scheduled = engine.schedule_all_ready(now=NOW)
    assert [(j, n) for j, n, _ in scheduled] == [("job1", 1)]
    assert job.parts[0].attempts == 0
    assert job.parts[0].status == "cut"


# ------------------------------------------------------------------ real WebEngine proof


def _wait_until(predicate, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if predicate():
            return True
        time.sleep(0.05)
    QApplication.processEvents()
    return predicate()


def test_fetch_attach_sets_file_in_real_browser(qapp, tmp_path):
    """End-to-end proof: the app's exact fetch JS assigns the served
    file to the composer dialog's input in a real Qt WebEngine page —
    no file dialog, no user activation."""
    root = tmp_path / "cache"
    (root / "parts").mkdir(parents=True)
    (root / "parts" / "part01.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 4096)
    server = LoopbackFileServer(root)
    server.start()
    view = QWebEngineView()
    view.resize(800, 600)
    view.show()
    try:
        html = """
        <html><body>
        <div role="dialog">
          <input type="file" id="composer-input" accept="video/*"
                 onchange="window.__changed='yes'">
        </div>
        <input type="file" id="other-input">
        </body></html>
        """
        loaded = []
        view.loadFinished.connect(lambda ok: loaded.append(ok))
        view.setHtml(html, QUrl("https://www.facebook.com/"))
        assert _wait_until(lambda: bool(loaded), timeout=20)
        assert loaded == [True]

        url = server.url_for(root / "parts" / "part01.mp4")
        assert url is not None
        js = _SET_FILE_VIA_FETCH_JS % (json.dumps(url), json.dumps("part01.mp4"))
        view.page().runJavaScript(js)

        holder = {}
        assert _wait_until(
            lambda: view.page().runJavaScript(
                "window.__attach_result || ''",
                lambda r: holder.__setitem__("result", r),
            ) is None and bool(holder.get("result")),
            timeout=20,
        )
        result = json.loads(holder["result"])
        assert result["ok"] is True
        assert result["files"] == 1
        assert result["name"] == "part01.mp4"

        # The change event fired (React-style listeners would see it).
        changed = {}
        view.page().runJavaScript(
            "window.__changed || 'no'",
            lambda r: changed.__setitem__("v", r),
        )
        assert _wait_until(lambda: changed.get("v") == "yes", timeout=10)

        # The DIALOG input holds the file — and the app's own
        # diagnostic verifies the attach.
        diag_holder = {}
        view.page().runJavaScript(
            "(() => { const inp = document.querySelector('[role=\"dialog\"] input[type=file]');"
            " return JSON.stringify({dialog_files: inp.files.length, name: inp.files[0] ? inp.files[0].name : ''}); })()",
            lambda r: diag_holder.__setitem__("v", r),
        )
        assert _wait_until(lambda: bool(diag_holder.get("v")), timeout=10)
        diag = json.loads(diag_holder["v"])
        assert diag["dialog_files"] == 1
        assert diag["name"] == "part01.mp4"
    finally:
        server.stop()
        view.deleteLater()
        QApplication.processEvents()
