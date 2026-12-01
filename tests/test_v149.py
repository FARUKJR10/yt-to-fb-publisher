"""v1.4.9 — attach failures: "Video file was not attached — file
chooser never opened".

The owner's screenshot (2026-12-01 ~00:29, v1.4.8, Upload Now
pressed): Parts 1 & 2 both FAILED with "Video file was not
attached — file chooser never opened" while the composer dialog sat
open with 4 file inputs and no video preview — and then Part 3
attached fine and started uploading. Same code, same session:
the media-button click is flaky, and one unlucky click used to
burn the part's whole upload attempt. Fixes in v1.4.9:

1. _FIND_MEDIA_BUTTON_JS tries the media-specific selectors FIRST
   and the generic `[data-testid*="composer"]` match LAST — and only
   a button-like element counts for it. The generic testid used to
   match a container div: the click "succeeded" (a strategy name
   came back) without opening any file chooser.

v1.4.16 — the other two v1.4.9 fixes are REVERTED, because the
trigger rounds they built on can never work: Chromium refuses the
file chooser from programmatic JS clicks, so 3 rounds x ~25 s of
trigger clicks burned ~2 min per part for nothing (owner's log
2026-12-01 21:41-21:45: fetch failed in 1 s, then 3 futile rounds).
A failed attach now fails FAST — one server restart + one fetch
retry when the loopback server was down, otherwise at once — with
the fetch error named in the failure detail.
"""

from types import SimpleNamespace

import config
from config import VERSION
from uploader import (
    _FIND_MEDIA_BUTTON_JS,
    FacebookBrowser,
)


# ------------------------------------------------------------------ version


def test_version_is_1_4_16():
    assert VERSION == "1.4.16"
    assert config.SLOT_WAIT_POLL_S == 30


# ------------------------------------------------------------------ media-button JS


def test_media_button_js_tries_media_selectors_first():
    # The generic composer testid must come AFTER the media-specific
    # selectors — it used to be first and matched a container div.
    js = _FIND_MEDIA_BUTTON_JS
    assert js.index("aria-label-media") < js.index("testid-composer")
    assert js.index("text-media") < js.index("testid-composer")


def test_media_button_js_never_clicks_a_plain_div():
    # The testid fallback only clicks a button-like element.
    js = _FIND_MEDIA_BUTTON_JS
    assert "isButtonLike" in js
    assert "clickFirstButtonLike('testid-composer'" in js
    assert "tag === 'BUTTON'" in js


# ------------------------------------------------------------------ fail fast (v1.4.16)


def _stub_browser():
    """FacebookBrowser without Qt: stub the page, signals and JS runner."""
    browser = FacebookBrowser.__new__(FacebookBrowser)
    browser.page = SimpleNamespace(chooser_calls=0)
    browser.upload_step = SimpleNamespace(emit=lambda *a: None)
    browser._fetch_retried = False
    browser._file_server = object()  # server up
    browser._fail_attach_calls = []
    browser._restart_calls = []
    browser._try_fetch_calls = []

    def fail_attach(fetch_error=None):
        browser._fail_attach_calls.append(fetch_error)

    browser._fail_attach = fail_attach
    browser._restart_file_server = lambda: (
        browser._restart_calls.append(True) or True
    )
    # _try_fetch_attach is deliberately NOT stubbed here: the
    # fail-fast test below drives the real method.
    return browser


def test_fetch_failed_fails_fast_when_server_is_up():
    # The server is up, so the fetch failed for another reason
    # (e.g. the page blocked it). No restart, no retry, no chooser
    # rounds — fail at once with the error named.
    browser = _stub_browser()
    browser._on_fetch_failed("Failed to fetch")
    assert browser._fail_attach_calls == ["Failed to fetch"]
    assert browser._restart_calls == []
    assert browser._try_fetch_calls == []


def test_fetch_failed_restarts_server_once_then_retries_fetch():
    # The server is down: restart it once and retry the fetch once.
    browser = _stub_browser()
    browser._file_server = None
    browser._try_fetch_attach = lambda: browser._try_fetch_calls.append(True)
    browser._on_fetch_failed("Failed to fetch")
    assert browser._restart_calls == [True]
    assert browser._try_fetch_calls == [True]
    assert browser._fail_attach_calls == []


def test_fetch_failed_fails_after_one_retry():
    # A retry already happened: a second definitive failure fails
    # at once instead of restarting the server again.
    browser = _stub_browser()
    browser._file_server = None
    browser._fetch_retried = True
    browser._on_fetch_failed("Failed to fetch")
    assert browser._restart_calls == []
    assert browser._try_fetch_calls == []
    assert browser._fail_attach_calls == ["Failed to fetch"]


def test_fetch_failed_fails_when_restart_fails():
    # Server down AND the restart itself failed: fail at once with
    # the fetch error — there is no working path left.
    browser = _stub_browser()
    browser._file_server = None
    browser._restart_file_server = lambda: (
        browser._restart_calls.append(False) or False
    )
    browser._on_fetch_failed("Failed to fetch")
    assert browser._restart_calls == [False]
    assert browser._try_fetch_calls == []
    assert browser._fail_attach_calls == ["Failed to fetch"]


def test_try_fetch_attach_fails_fast_without_server_url():
    # No loopback URL (server down, file outside the cache dir):
    # fail at once naming the cause — never wait on a chooser.
    browser = _stub_browser()
    browser._fetch_url_for = lambda path: None
    browser._upload = {"part": {"file": "/cache/parts/part01.mp4"}}
    browser._try_fetch_attach()
    assert browser._fetch_tried is True
    assert browser._fail_attach_calls == ["loopback server unavailable"]
    assert browser._try_fetch_calls == []


def test_fail_attach_names_fetch_error_in_message():
    # The real _fail_attach: the failure message keeps the
    # "Video file was not attached" marker (worker.py forgives
    # attempts on that marker) and names the fetch error.
    browser = FacebookBrowser.__new__(FacebookBrowser)
    browser.page = SimpleNamespace(chooser_calls=0)
    browser.view = SimpleNamespace(
        url=lambda: SimpleNamespace(
            toString=lambda: "https://www.facebook.com/profile.php?id=61596854948571"
        )
    )
    seen = []
    browser._fail = seen.append
    browser._run_js = lambda code, cb: cb(
        '{"inputs": 5, "inputs_with_files": false, "video_count": 0}'
    )
    browser._fail_attach(fetch_error="Failed to fetch")
    assert len(seen) == 1
    assert seen[0].startswith("Video file was not attached")
    assert "direct attach failed (Failed to fetch)" in seen[0]
    assert "file chooser never opened" in seen[0]
