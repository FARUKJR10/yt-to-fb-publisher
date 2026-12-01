"""v1.4.16 — Windows attach failure: the loopback fetch could never
work, and the chooser rounds burned ~2 min per part for nothing.

Root cause (proven on this VM, real Qt WebEngine, 2026-12-01):
Facebook's Content-Security-Policy connect-src whitelists exactly
one loopback origin, http://localhost:3103 — http://127.0.0.1:*
is NOT allowed. The v1.4.11 server bound an EPHEMERAL port and the
page fetched http://127.0.0.1:<port>/... — the browser blocked the
fetch before a single packet was sent ("Failed to fetch" in ~1 s,
zero requests reached the server). The server was up and working
the whole time; the URL was the problem.

Fix:
1. The server binds the FIXED port 3103 and the URL is
   http://localhost:3103 — the origin the CSP names — with
   Access-Control-Allow-Private-Network on preflights.
2. The server start is logged (port, or the exact bind error) and
   the app version is logged at startup, so the next log is
   diagnosable.
3. The chooser rounds are gone: a failed attach fails FAST — one
   server restart + one fetch retry when the server was down,
   otherwise at once, with the fetch error named.
"""

import json
import time
import urllib.error
import urllib.request
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QUrl
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QApplication

import config
import crashlog
import uploader
from config import VERSION
from loopback_server import LOOPBACK_HOST, LOOPBACK_PORT, LoopbackFileServer
from uploader import (
    _SET_FILE_VIA_FETCH_JS,
    FacebookBrowser,
)


# ------------------------------------------------------------------ version


def test_version_is_1_4_16():
    assert VERSION == "1.4.16"
    assert config.VERSION == "1.4.16"
    assert LOOPBACK_PORT == 3103
    assert LOOPBACK_HOST == "localhost"


def test_startup_logs_the_version(tmp_path):
    # v1.4.16 — the first line of every log names the build, so the
    # next failure is diagnosable without guessing the version.
    path = crashlog.init_crash_logging(log_dir=tmp_path)
    text = path.read_text(encoding="utf-8")
    assert "YT to FB Publisher-Faruk v1.4.16 starting" in text


# ------------------------------------------------------------------ loopback server (fixed port)


def _make_part_file(tmp_path, *parts):
    target = tmp_path.joinpath(*parts)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 4096)
    return target


def test_server_binds_fixed_port_3103_and_serves_file(tmp_path):
    root = tmp_path / "cache"
    # Windows-style path: a user dir with spaces, like
    # C:\Users\Md Faruk Ahmed\AppData\Local\yt-to-fb-publisher\...
    part = _make_part_file(root, "Md Faruk Ahmed", "parts", "part 01.mp4")
    server = LoopbackFileServer(root)
    try:
        server.start()
        assert server.port == 3103
        assert server.base_url == "http://localhost:3103"
        url = server.url_for(part)
        assert url == "http://localhost:3103/Md%20Faruk%20Ahmed/parts/part%2001.mp4"
        with urllib.request.urlopen(url, timeout=10) as resp:
            assert resp.status == 200
            assert resp.headers.get("Access-Control-Allow-Origin") == "*"
            assert resp.headers.get("Access-Control-Allow-Private-Network") == "true"
            assert resp.read() == part.read_bytes()
    finally:
        server.stop()


def test_server_url_quotes_backslash_in_name(tmp_path):
    # A backslash inside a file name is quoted (%5C) and the file
    # still serves — the Windows separator never breaks the URL.
    root = tmp_path / "cache"
    part = _make_part_file(root, "parts", "part\\01.mp4")
    server = LoopbackFileServer(root)
    try:
        server.start()
        url = server.url_for(part)
        assert "%5C" in url
        with urllib.request.urlopen(url, timeout=10) as resp:
            assert resp.read() == part.read_bytes()
    finally:
        server.stop()


def test_server_url_for_rejects_outside_root(tmp_path):
    root = tmp_path / "cache"
    root.mkdir(parents=True)
    server = LoopbackFileServer(root)
    try:
        server.start()
        assert server.url_for("/etc/passwd") is None
        assert server.url_for(tmp_path / "outside.mp4") is None
    finally:
        server.stop()


def test_server_bind_conflict_raises(tmp_path):
    # Port 3103 is fixed: a second server cannot bind it, and the
    # caller must see the exact error (fail fast, no fallback port
    # would pass Facebook's CSP anyway).
    root = tmp_path / "cache"
    root.mkdir(parents=True)
    first = LoopbackFileServer(root)
    second = LoopbackFileServer(root)
    try:
        first.start()
        with pytest.raises(OSError):
            second.start()
    finally:
        first.stop()
        second.stop()


# ------------------------------------------------------------------ real-browser fetch on a CSP page


def _wait_until(predicate, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if predicate():
            return True
        time.sleep(0.05)
    QApplication.processEvents()
    return predicate()


def _run_fetch_on_page(qapp, tmp_path, csp_connect_src):
    """Serve a part file on localhost:3103, load a page carrying a
    <meta> CSP with the given connect-src, run the app's exact fetch
    JS, and return the parsed window.__attach_result (or None)."""
    root = tmp_path / "cache"
    part = _make_part_file(root, "parts", "part01.mp4")
    server = LoopbackFileServer(root)
    view = QWebEngineView()
    view.resize(800, 600)
    view.show()
    try:
        server.start()
        html = f"""
        <html><head>
        <meta http-equiv="Content-Security-Policy"
              content="connect-src {csp_connect_src}">
        </head><body>
        <div role="dialog">
          <input type="file" id="composer-input" accept="video/*">
        </div>
        </body></html>
        """
        loaded = []
        view.loadFinished.connect(lambda ok: loaded.append(ok))
        view.setHtml(html, QUrl("https://www.facebook.com/"))
        assert _wait_until(lambda: bool(loaded), timeout=20)
        assert loaded == [True]

        url = server.url_for(part)
        assert url is not None
        js = _SET_FILE_VIA_FETCH_JS % (json.dumps(url), json.dumps("part01.mp4"))
        view.page().runJavaScript(js)

        holder = {}
        got = _wait_until(
            lambda: view.page().runJavaScript(
                "window.__attach_result || ''",
                lambda r: holder.__setitem__("result", r),
            )
            is None
            and bool(holder.get("result")),
            timeout=20,
        )
        assert got, "fetch JS never wrote window.__attach_result"
        return json.loads(holder["result"])
    finally:
        server.stop()
        view.deleteLater()
        QApplication.processEvents()


def test_fetch_attach_succeeds_on_csp_page_allowing_localhost_3103(qapp, tmp_path):
    """The regression test for the root cause: a page whose CSP
    allows exactly http://localhost:3103 (what facebook.com's CSP
    names) lets the app's fetch assign the file — the old
    http://127.0.0.1:<ephemeral> URL could never pass this page."""
    result = _run_fetch_on_page(qapp, tmp_path, "http://localhost:3103")
    assert result["ok"] is True
    assert result["files"] == 1
    assert result["name"] == "part01.mp4"


def test_fetch_attach_blocked_on_csp_page_allowing_only_127_0_0_1(qapp, tmp_path):
    """Negative control: the same page, but its CSP allows only
    http://127.0.0.1:* — the fetch to localhost:3103 is blocked
    ("Failed to fetch"). This proves the CSP distinction is real
    in this Qt build, so the positive test above is meaningful."""
    result = _run_fetch_on_page(qapp, tmp_path, "http://127.0.0.1:*")
    assert result["ok"] is False
    assert result["error"] == "Failed to fetch"


# ------------------------------------------------------------------ fail fast (no chooser rounds)


def _stub_browser():
    """FacebookBrowser without Qt: stub the page, signals and JS runner."""
    browser = FacebookBrowser.__new__(FacebookBrowser)
    browser.page = SimpleNamespace(chooser_calls=0)
    browser.upload_step = SimpleNamespace(emit=lambda *a: None)
    browser._fetch_retried = False
    browser._file_server = None
    browser._fail_attach_calls = []
    browser._run_js_calls = []
    browser._poll_attach_calls = []
    browser._restart_calls = []
    browser._try_fetch_calls = []

    browser._fail_attach = lambda fetch_error=None: browser._fail_attach_calls.append(fetch_error)
    browser._run_js = lambda code, cb: browser._run_js_calls.append(code)
    browser._poll_attach = lambda timeout_s, fetch_mode=False: (
        browser._poll_attach_calls.append((timeout_s, fetch_mode))
    )
    browser._restart_file_server = lambda: browser._restart_calls.append(True) or True
    # _try_fetch_attach is deliberately NOT stubbed here: the
    # fail-fast test below drives the real method.
    return browser


def test_attach_fails_fast_when_server_down_and_already_retried():
    # Server down, one retry already spent: fail at once. No
    # chooser-round attempts (no JS runs, no polls) and the whole
    # failure costs well under a second — not ~2 min.
    browser = _stub_browser()
    browser._fetch_retried = True
    started = time.monotonic()
    browser._on_fetch_failed("Failed to fetch")
    elapsed = time.monotonic() - started
    assert browser._fail_attach_calls == ["Failed to fetch"]
    assert browser._restart_calls == []
    assert browser._try_fetch_calls == []
    assert browser._run_js_calls == []
    assert browser._poll_attach_calls == []
    assert elapsed < 2.0


def test_attach_fails_fast_when_restart_fails():
    # Server down and the restart itself fails: fail at once with
    # the fetch error — still no chooser rounds, still seconds.
    browser = _stub_browser()
    browser._restart_file_server = lambda: browser._restart_calls.append(False) or False
    started = time.monotonic()
    browser._on_fetch_failed("Failed to fetch")
    elapsed = time.monotonic() - started
    assert browser._fail_attach_calls == ["Failed to fetch"]
    assert browser._try_fetch_calls == []
    assert browser._run_js_calls == []
    assert elapsed < 2.0


def test_try_fetch_attach_fails_fast_without_server_url():
    # No loopback URL at all (server down): the attach fails at
    # once naming the cause — never a 15 s chooser poll.
    browser = _stub_browser()
    browser._fetch_url_for = lambda path: None
    browser._upload = {"part": {"file": "/cache/parts/part01.mp4"}}
    started = time.monotonic()
    browser._try_fetch_attach()
    elapsed = time.monotonic() - started
    assert browser._fetch_tried is True
    assert browser._fail_attach_calls == ["loopback server unavailable"]
    assert browser._poll_attach_calls == []
    assert elapsed < 2.0


# ------------------------------------------------------------------ restart + one retry recovers


def test_server_restart_and_one_fetch_retry_recovers():
    # The server is down and no retry has happened yet: restart it
    # once and retry the fetch once — do NOT fail the part.
    browser = _stub_browser()
    browser._try_fetch_attach = lambda: browser._try_fetch_calls.append(True)
    browser._on_fetch_failed("Failed to fetch")
    assert browser._restart_calls == [True]
    assert browser._try_fetch_calls == [True]
    assert browser._fail_attach_calls == []


def test_restart_file_server_really_restarts_and_logs(tmp_path, monkeypatch):
    # The real _restart_file_server: binds 3103, serves, and logs
    # the start line with the URL. A second call while it is up
    # restarts it (bind conflict is reported, not raised).
    root = tmp_path / "cache"
    root.mkdir(parents=True)
    logged = []
    monkeypatch.setattr(uploader, "CACHE_DIR", root)
    monkeypatch.setattr(uploader, "log_event", logged.append)
    browser = FacebookBrowser.__new__(FacebookBrowser)
    browser._file_server = None
    try:
        assert browser._restart_file_server() is True
        assert browser._file_server is not None
        assert browser._file_server.base_url == "http://localhost:3103"
        assert any(
            "loopback server started on http://localhost:3103" in line
            for line in logged
        )
        # Restart while up: stops the old server, binds again.
        assert browser._restart_file_server() is True
        assert browser._file_server.base_url == "http://localhost:3103"
    finally:
        if getattr(browser, "_file_server", None) is not None:
            browser._file_server.stop()


def test_restart_file_server_logs_bind_conflict(tmp_path, monkeypatch):
    # Port 3103 already taken: restart returns False and logs the
    # exact bind error — the attach then fails fast with the cause.
    root = tmp_path / "cache"
    root.mkdir(parents=True)
    blocker = LoopbackFileServer(root)
    logged = []
    monkeypatch.setattr(uploader, "CACHE_DIR", root)
    monkeypatch.setattr(uploader, "log_event", logged.append)
    browser = FacebookBrowser.__new__(FacebookBrowser)
    browser._file_server = None
    try:
        blocker.start()
        assert browser._restart_file_server() is False
        assert browser._file_server is None
        assert any("FAILED to start" in line for line in logged)
        assert any("3103" in line for line in logged)
    finally:
        blocker.stop()
