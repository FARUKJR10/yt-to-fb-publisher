"""v1.4.4 — robust file attach after the composer opens.

The owner's v1.4.3 run (2026-11-30 ~02:03, Hindi drama 1:50:03,
12 parts, Page "Drama Vox"): the composer fix WORKED — the log
proved it ("Composer media button found via aria-label-media",
"Composer open — file attached via chooser") — but the NEXT step
failed: "Video file was not attached" (Part 1, 02:00 slot). The
composer opens and the file chooser runs, but Facebook never
registers the video as attached. Three defects in the v1.4.3 code
explain it:

1. One-shot chooser answer: ``UploadPage.chooseFiles`` CONSUMED
   ``pending_file`` on the first call. Facebook's composer can
   trigger the chooser twice (picker UI, then the real input), and
   the first trigger can land on a page about to be replaced — a
   one-shot answer loses the file. Now every chooser call while an
   upload is armed returns the file, until the attach is verified.
2. The "attached" log lied: ``_on_composer_open`` emitted "file
   attached via chooser" BEFORE any verification — it only meant
   the media button was clicked. Now the log says "waiting for
   file to attach", and a separate line is emitted only when
   Chromium actually asks for the file.
3. Fragile verification: the old check trusted only
   ``input[type=file]`` still holding files — but Facebook's React
   can unmount the input after reading the file, so a successful
   pick looks like a failure. And when the media button only opens
   a picker UI (a second "Add video" click is needed), nothing
   ever clicked it — the 60 s poll just timed out with zero
   diagnostics. Now the attach is verified from a diagnostic
   (inputs / files held / video preview), and a failure names the
   chooser state, the input count, the preview state and the page URL.

   v1.4.16 — the trigger rounds are GONE: programmatic clicks can
   never open the chooser (proven 2026-12-01), so the old 3 rounds
   x ~25 s only burned ~2 min per part. A failed attach now fails
   fast — one server restart + one fetch retry when the loopback
   server was down, otherwise at once — with the fetch error named
   in the failure detail.

Pure tests for the helpers (no browser) + UploadPage chooser tests
with a real offscreen WebEngine page (no network, no dialog shown —
the base-class chooser is patched out for the fall-through case).
"""

import json

import pytest
from PySide6.QtWidgets import QApplication

from uploader import (
    FacebookBrowser,
    QWebEnginePage,
    UploadPage,
    _ATTACH_DIAG_JS,
    attach_diag_from_js,
    attach_failure_detail,
    attach_verified,
)


# ------------------------------------------------------------------ diag parsing


def test_attach_diag_parses_valid_json():
    diag = attach_diag_from_js(
        json.dumps(
            {"inputs": 2, "inputs_with_files": True, "video_count": 1, "in_dialog": True}
        )
    )
    assert diag == {
        "inputs": 2,
        "inputs_with_files": True,
        "video_count": 1,
        "in_dialog": True,
    }


def test_attach_diag_bad_input_becomes_zeros():
    for bad in (None, "", "not json", "[]", "42"):
        assert attach_diag_from_js(bad) == {
            "inputs": 0,
            "inputs_with_files": False,
            "video_count": 0,
            "in_dialog": False,
        }


def test_attach_diag_missing_keys_default():
    assert attach_diag_from_js('{"inputs": 3}') == {
        "inputs": 3,
        "inputs_with_files": False,
        "video_count": 0,
        "in_dialog": False,
    }


# ------------------------------------------------------------------ verification


def test_attach_verified_by_input_with_files():
    # A file input still holds the file — attached, even if the
    # chooser count is somehow zero (defensive).
    assert attach_verified({"inputs_with_files": True, "video_count": 0}, 0) is True


def test_attach_verified_by_preview_after_chooser():
    # The input was unmounted after the file was read, but the
    # chooser was answered and a video preview appeared — attached.
    assert attach_verified({"inputs_with_files": False, "video_count": 1}, 1) is True


def test_attach_not_verified_by_preview_alone():
    # A <video> on the Page videos tab (an old posted video) must
    # never fake a success when the chooser never opened.
    assert attach_verified({"inputs_with_files": False, "video_count": 3}, 0) is False


def test_attach_not_verified_when_nothing():
    assert attach_verified({"inputs": 2, "video_count": 0}, 0) is False
    assert attach_verified({}, 0) is False
    assert attach_verified(None, 0) is False


def test_attach_not_verified_chooser_answered_but_no_signal():
    # Chooser ran, yet no input holds a file and no preview appeared
    # — the file really did not land. Must still fail (and retry).
    assert attach_verified({"inputs": 1, "video_count": 0}, 1) is False


# ------------------------------------------------------------------ failure detail


def test_attach_failure_detail_chooser_never_opened():
    detail = attach_failure_detail(
        {"inputs": 2, "inputs_with_files": False, "video_count": 0},
        0,
        "https://www.facebook.com/drama-vox/videos/",
    )
    assert "Video file was not attached" in detail
    assert "file chooser never opened" in detail
    assert "2 file input(s)" in detail
    assert "none holds a file" in detail
    assert "0 video preview(s)" in detail
    assert "https://www.facebook.com/drama-vox/videos/" in detail


def test_attach_failure_detail_chooser_answered_but_lost():
    # The owner's exact v1.4.3 symptom, replayed as a message: the
    # chooser ran, yet nothing on the page kept the file.
    detail = attach_failure_detail(
        {"inputs": 1, "inputs_with_files": False, "video_count": 0},
        1,
        "https://www.facebook.com/drama-vox/",
    )
    assert "file chooser answered 1 time(s)" in detail
    assert "none holds a file" in detail


def test_attach_failure_detail_names_preview_and_dialog():
    detail = attach_failure_detail(
        {"inputs": 0, "inputs_with_files": False, "video_count": 1, "in_dialog": True},
        1,
        "",
    )
    assert "1 video preview(s) in the composer dialog" in detail
    assert "unknown page" in detail


def test_attach_failure_detail_names_fetch_error():
    # v1.4.16 — when the direct attach itself failed, the cause is
    # named in the detail so the log says WHY, not just THAT.
    detail = attach_failure_detail(
        {"inputs": 5, "inputs_with_files": False, "video_count": 0},
        0,
        "https://www.facebook.com/profile.php?id=61596854948571",
        fetch_error="Failed to fetch",
    )
    assert "Video file was not attached" in detail
    assert "direct attach failed (Failed to fetch)" in detail
    assert "file chooser never opened" in detail


def test_attach_failure_detail_without_fetch_error_unchanged():
    # No fetch error given — the old message shape is untouched.
    detail = attach_failure_detail(
        {"inputs": 5, "inputs_with_files": False, "video_count": 0},
        0,
        "https://www.facebook.com/profile.php?id=61596854948571",
    )
    assert "direct attach failed" not in detail


# ------------------------------------------------------------------ no chooser rounds
    for field in ("inputs", "inputs_with_files", "video_count", "in_dialog"):
        assert field in _ATTACH_DIAG_JS
    assert 'input[type=file]' in _ATTACH_DIAG_JS
    assert 'role="dialog"' in _ATTACH_DIAG_JS


def test_chooser_rounds_are_gone():
    # v1.4.16 — the futile trigger rounds are removed entirely:
    # no round constants, no trigger JS, no round counter. A
    # failed attach fails fast instead of burning ~90 s of
    # programmatic clicks that can never open the chooser.
    assert not hasattr(FacebookBrowser, "attach_first_wait_s")
    assert not hasattr(FacebookBrowser, "attach_round_wait_s")
    assert not hasattr(FacebookBrowser, "attach_max_rounds")
    import uploader

    assert not hasattr(uploader, "_TRIGGER_FILE_INPUT_JS")
    assert not hasattr(uploader, "FILE_TRIGGER_STRATEGIES")
    # The direct-attach fetch wait is the only attach wait left.
    assert FacebookBrowser.attach_fetch_wait_s == 120


# ------------------------------------------------------------------ UploadPage chooser


@pytest.fixture()
def upload_page(qapp):
    """A real offscreen UploadPage (no view, no network)."""
    from PySide6.QtWebEngineCore import QWebEngineProfile

    profile = QWebEngineProfile("v144-test")
    page = UploadPage(profile)
    yield page
    page.deleteLater()
    profile.deleteLater()
    QApplication.processEvents()


def test_choose_files_answers_every_call_until_cleared(upload_page):
    # v1.4.4: the pending file is NOT consumed on the first call —
    # Facebook may trigger the chooser twice in one upload.
    upload_page.pending_file = r"C:\Users\Md Faruk Ahmed\parts\part1.mp4"
    chosen = upload_page.chooseFiles(0, [], "")
    assert chosen == [r"C:\Users\Md Faruk Ahmed\parts\part1.mp4"]
    assert upload_page.pending_file is not None  # still armed
    chosen2 = upload_page.chooseFiles(0, [], "")
    assert chosen2 == [r"C:\Users\Md Faruk Ahmed\parts\part1.mp4"]
    assert upload_page.chooser_calls == 2
    assert upload_page.last_chosen == r"C:\Users\Md Faruk Ahmed\parts\part1.mp4"


def test_choose_files_hook_fires_on_each_call(upload_page):
    seen: list[str] = []
    upload_page.chooser_hook = seen.append
    upload_page.pending_file = "C:/parts/part2.mp4"
    upload_page.chooseFiles(0, [], "")
    upload_page.chooseFiles(0, [], "")
    assert seen == ["C:/parts/part2.mp4", "C:/parts/part2.mp4"]


def test_clear_pending_file_disarms_chooser(upload_page, monkeypatch):
    # After the attach is verified (or the attempt fails), a later
    # chooser must fall through to the normal dialog — never silently
    # receive a stale part file. The base-class chooser is patched
    # out so no real dialog can open in the test.
    sentinel = ["user-picked.mp4"]
    monkeypatch.setattr(
        QWebEnginePage, "chooseFiles", lambda self, *a: list(sentinel)
    )
    upload_page.pending_file = "C:/parts/part3.mp4"
    assert upload_page.chooseFiles(0, [], "") == ["C:/parts/part3.mp4"]
    upload_page.clear_pending_file()
    assert upload_page.pending_file is None
    assert upload_page.chooseFiles(0, [], "") == sentinel
