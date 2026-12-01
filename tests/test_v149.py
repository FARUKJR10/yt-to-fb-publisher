"""v1.4.9 — attach failures: "Video file was not attached — file
chooser never opened".

The owner's screenshot (2026-12-01 ~00:29, v1.4.8, Upload Now
pressed): Parts 1 & 2 both FAILED with "Video file was not
attached — file chooser never opened" while the composer dialog sat
open with 4 file inputs and no video preview — and then Part 3
attached fine and started uploading. Same code, same session:
the media-button click is flaky, and one unlucky click used to
burn the part's whole upload attempt. Three fixes:

1. _FIND_MEDIA_BUTTON_JS tries the media-specific selectors FIRST
   and the generic `[data-testid*="composer"]` match LAST — and only
   a button-like element counts for it. The generic testid used to
   match a container div: the click "succeeded" (a strategy name
   came back) without opening any file chooser.
2. The attach failure now retries the file trigger up to
   attach_max_rounds (3) times inside the same attempt instead of
   once — same ~90 s worst case (15 + 3x25) as the old 15 + 75.
3. The second trigger clicks the <label> for a hidden file input
   before the input itself: a label click opens the chooser even
   when the input is hidden, while a programmatic click on a
   display:none input is a no-op.
"""

from types import SimpleNamespace

import config
from config import VERSION
from uploader import (
    _FIND_MEDIA_BUTTON_JS,
    _TRIGGER_FILE_INPUT_JS,
    FILE_TRIGGER_STRATEGIES,
    FacebookBrowser,
)


# ------------------------------------------------------------------ version


def test_version_is_1_4_12():
    assert VERSION == "1.4.12"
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


# ------------------------------------------------------------------ trigger JS


def test_trigger_js_clicks_label_before_input():
    js = _TRIGGER_FILE_INPUT_JS
    assert "label-click" in js
    assert "input-click" in js
    # The label path comes first — a hidden input click is a no-op.
    assert js.index("label-click") < js.index("input-click")
    assert "closest('label')" in js
    assert "label[for=" in js


def test_trigger_strategies_include_label_click():
    assert FILE_TRIGGER_STRATEGIES == (
        "text-add-video",
        "label-click",
        "input-click",
    )


# ------------------------------------------------------------------ retry rounds


def _stub_browser():
    """FacebookBrowser without Qt: stub the page, signals and JS runner."""
    browser = FacebookBrowser.__new__(FacebookBrowser)
    browser.page = SimpleNamespace(chooser_calls=0)
    browser.upload_step = SimpleNamespace(emit=lambda *a: None)
    browser._attach_rounds = 0
    browser._run_js_calls = []
    browser._poll_attach_calls = []
    browser._fail_attach_calls = []

    def run_js(code, cb):
        browser._run_js_calls.append(code)
        cb("")  # no strategy matched — trigger found nothing

    browser._run_js = run_js
    browser._poll_attach = lambda timeout_s: browser._poll_attach_calls.append(timeout_s)
    browser._fail_attach = lambda: browser._fail_attach_calls.append(True)
    return browser


def test_attach_retries_trigger_three_rounds_then_fails():
    browser = _stub_browser()
    # Round 1: trigger runs, then a 25 s round wait.
    browser._attach_not_verified()
    assert browser._attach_rounds == 1
    assert len(browser._run_js_calls) == 1
    assert browser._poll_attach_calls == [25]
    assert browser._fail_attach_calls == []
    # Round 2 and 3: same again.
    browser._attach_not_verified()
    browser._attach_not_verified()
    assert browser._attach_rounds == 3
    assert len(browser._run_js_calls) == 3
    assert browser._poll_attach_calls == [25, 25, 25]
    assert browser._fail_attach_calls == []
    # Round 4: no rounds left — fail for real.
    browser._attach_not_verified()
    assert browser._fail_attach_calls == [True]
    assert len(browser._run_js_calls) == 3


def test_attach_fails_fast_when_chooser_answered_but_no_preview():
    # The retry is only for "chooser never opened". If Chromium did
    # answer the chooser but no preview appeared, retrying the
    # trigger cannot help — fail at once.
    browser = _stub_browser()
    browser.page.chooser_calls = 1
    browser._attach_not_verified()
    assert browser._attach_rounds == 0
    assert browser._run_js_calls == []
    assert browser._fail_attach_calls == [True]


def test_attach_round_constants():
    assert FacebookBrowser.attach_first_wait_s == 15
    assert FacebookBrowser.attach_round_wait_s == 25
    assert FacebookBrowser.attach_max_rounds == 3
    # Same ~90 s worst case as before (15 + 3x25).
    assert (
        FacebookBrowser.attach_first_wait_s
        + FacebookBrowser.attach_max_rounds * FacebookBrowser.attach_round_wait_s
        == 90
    )
