"""Page picker — v1.3 selection fix + manual fallback + poll scrape.

v1.2 bug (the owner's report): the Page LIST appeared, but selecting
did nothing. Root cause: PagePickerDialog._accept() returned silently
when no row was selected, and no row is selected by default — so
clicking "Select this Page" without first clicking a row left the
dialog open with no feedback. Regression tests below cover exactly
that path, plus the manual paste-link fallback and the ~10 s poll.
"""

import json
import time
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QDialog

import ui as ui_mod
from state import StateStore
from ui import MainWindow, PagePickerDialog

PAGES = [
    {"id": "farukdreamshot", "name": "Faruk Dreamshot",
     "url": "https://www.facebook.com/farukdreamshot/"},
    {"id": "100044123456789", "name": "Dream Page Two",
     "url": "https://www.facebook.com/profile.php?id=100044123456789/"},
]


def pump(seconds=1.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.02)
    QApplication.processEvents()


def make_dialog(pages, parent=None):
    dlg = PagePickerDialog(pages, parent)
    dlg.show()
    QApplication.processEvents()
    return dlg


# ------------------------------------------------------------------ selection


def test_first_row_auto_selected_on_open(qapp):
    dlg = make_dialog(PAGES)
    try:
        assert dlg.list.currentRow() == 0
        assert "Faruk Dreamshot" in dlg.status_label.text()
    finally:
        dlg.close()
        dlg.deleteLater()
        QApplication.processEvents()


def test_single_page_list_auto_selects(qapp):
    dlg = make_dialog(PAGES[:1])
    try:
        assert dlg.list.currentRow() == 0
        dlg.select_btn.click()
        QApplication.processEvents()
        assert dlg.result() == QDialog.DialogCode.Accepted
        assert dlg.selected == PAGES[0]
    finally:
        dlg.close()
        dlg.deleteLater()
        QApplication.processEvents()


def test_select_button_with_no_row_clicked_selects_first_page(qapp):
    """The v1.2 bug: button click with no prior row click did nothing."""
    dlg = make_dialog(PAGES)
    try:
        # Simulate the v1.2 state: nothing selected at all.
        dlg.list.setCurrentRow(-1)
        QApplication.processEvents()
        assert dlg.list.currentRow() == -1
        dlg.select_btn.click()
        QApplication.processEvents()
        assert dlg.result() == QDialog.DialogCode.Accepted
        assert dlg.selected == PAGES[0]
    finally:
        dlg.close()
        dlg.deleteLater()
        QApplication.processEvents()


def test_double_click_selects_that_row(qapp):
    dlg = make_dialog(PAGES)
    try:
        dlg.list.itemDoubleClicked.emit(dlg.list.item(1))
        QApplication.processEvents()
        assert dlg.result() == QDialog.DialogCode.Accepted
        assert dlg.selected == PAGES[1]
    finally:
        dlg.close()
        dlg.deleteLater()
        QApplication.processEvents()


def test_single_click_marks_row_selected(qapp):
    dlg = make_dialog(PAGES)
    try:
        dlg.list.setCurrentRow(1)
        QApplication.processEvents()
        assert dlg.list.currentRow() == 1
        assert "Dream Page Two" in dlg.status_label.text()
        dlg.select_btn.click()
        QApplication.processEvents()
        assert dlg.selected == PAGES[1]
    finally:
        dlg.close()
        dlg.deleteLater()
        QApplication.processEvents()


# ------------------------------------------------------------------ manual fallback


def test_manual_link_valid_slug(qapp):
    dlg = make_dialog(PAGES)
    try:
        dlg.manual_edit.setText("https://www.facebook.com/FarukDreamShot")
        dlg.manual_btn.click()
        QApplication.processEvents()
        assert dlg.result() == QDialog.DialogCode.Accepted
        assert dlg.selected["id"] == "FarukDreamShot"
        assert dlg.selected["name"] == "FarukDreamShot"
    finally:
        dlg.close()
        dlg.deleteLater()
        QApplication.processEvents()


def test_manual_link_profile_php(qapp):
    dlg = make_dialog([])
    try:
        dlg.manual_edit.setText(
            "https://www.facebook.com/profile.php?id=100044123456789"
        )
        dlg.manual_btn.click()
        QApplication.processEvents()
        assert dlg.result() == QDialog.DialogCode.Accepted
        assert dlg.selected["id"] == "100044123456789"
    finally:
        dlg.close()
        dlg.deleteLater()
        QApplication.processEvents()


def test_manual_link_invalid_shows_error_and_stays_open(qapp):
    dlg = make_dialog(PAGES)
    try:
        dlg.manual_edit.setText("https://www.google.com/not-a-page")
        dlg.manual_btn.click()
        QApplication.processEvents()
        assert dlg.result() == QDialog.DialogCode.Rejected
        assert dlg.selected is None
        assert "does not look like" in dlg.manual_error.text()
    finally:
        dlg.close()
        dlg.deleteLater()
        QApplication.processEvents()


def test_empty_list_manual_link_still_works(qapp):
    """No auto-list at all — the picker must still let him in."""
    dlg = make_dialog([])
    try:
        assert dlg.list.count() == 0
        labels = [
            dlg.layout().itemAt(i).widget().text()
            for i in range(dlg.layout().count())
            if dlg.layout().itemAt(i).widget() is not None
            and hasattr(dlg.layout().itemAt(i).widget(), "text")
        ]
        assert any("paste your Page link" in t for t in labels)
        dlg.manual_edit.setText("https://www.facebook.com/farukdreamshot/")
        dlg.manual_btn.click()
        QApplication.processEvents()
        assert dlg.result() == QDialog.DialogCode.Accepted
        assert dlg.selected["id"] == "farukdreamshot"
    finally:
        dlg.close()
        dlg.deleteLater()
        QApplication.processEvents()


def test_accept_with_empty_list_and_no_link_shows_message(qapp):
    dlg = make_dialog([])
    try:
        dlg.select_btn.click()
        QApplication.processEvents()
        assert dlg.result() == QDialog.DialogCode.Rejected
        assert "paste its link" in dlg.manual_error.text()
    finally:
        dlg.close()
        dlg.deleteLater()
        QApplication.processEvents()


# ------------------------------------------------------------------ wiring: selection persists


@pytest.fixture()
def window(qapp, tmp_path, monkeypatch):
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


class _FakePicker:
    """Stand-in for PagePickerDialog: immediately "accepts" a page."""

    def __init__(self, selected):
        self.selected = selected

    def exec(self):
        return QDialog.DialogCode.Accepted


def test_pages_found_selection_persists(window, monkeypatch):
    monkeypatch.setattr(
        ui_mod, "PagePickerDialog", lambda pages, parent=None: _FakePicker(PAGES[1])
    )
    window._on_pages_found(PAGES)
    QApplication.processEvents()
    assert window.state.selected_page["id"] == "100044123456789"
    assert window.state.selected_page["name"] == "Dream Page Two"
    assert "Dream Page Two connected" in window.page_pill.text()
    assert "Page selected: Dream Page Two" in window.report_box.toPlainText()


def test_pages_found_empty_list_still_opens_picker(window, monkeypatch):
    """v1.3: an empty list no longer blocks the picker (manual fallback)."""
    opened = {}

    def fake_picker(pages, parent=None):
        opened["pages"] = pages
        return _FakePicker(
            {"id": "farukdreamshot", "name": "Faruk Dreamshot",
             "url": "https://www.facebook.com/farukdreamshot/"}
        )

    monkeypatch.setattr(ui_mod, "PagePickerDialog", fake_picker)
    window._on_pages_found([])
    QApplication.processEvents()
    assert opened["pages"] == []
    assert window.state.selected_page["id"] == "farukdreamshot"
    assert "No Pages found automatically" in window.report_box.toPlainText()


# ------------------------------------------------------------------ poll scrape


@pytest.fixture()
def browser(qapp, tmp_path):
    """A real FacebookBrowser (offscreen) with a stubbed JS runner.

    NOTE: creating a real WebEngine profile prints one benign Qt
    warning at process exit ("Release of profile requested but
    WebEnginePage still not deleted") — it fires during interpreter
    shutdown, after all tests pass, and is a known PySide6/WebEngine
    exit quirk on this VM, not a failure of the code under test.
    """
    from uploader import FacebookBrowser

    b = FacebookBrowser(tmp_path / "webengine", None)
    # Fast polling for tests (real app: 1500 ms x 7 = ~10 s).
    b.scrape_interval_ms = 30
    b.scrape_max_attempts = 5
    yield b
    b.shutdown()
    b.deleteLater()
    QApplication.processEvents()


def test_poll_emits_when_pages_appear_late(browser):
    found = []
    steps = []
    browser.pages_found.connect(found.append)
    browser.upload_step.connect(lambda step, detail: steps.append((step, detail)))
    calls = {"n": 0}

    def fake_run_js(code, cb):
        calls["n"] += 1
        if calls["n"] < 3:
            cb("[]")  # React has not rendered the list yet
        else:
            cb(json.dumps([
                {"href": "https://www.facebook.com/farukdreamshot/",
                 "text": "Faruk Dreamshot"},
                {"href": "/profile.php?id=4242", "text": "Dream Page"},
            ]))

    browser._run_js = fake_run_js
    browser.list_pages()
    browser.view.loadFinished.emit(True)  # skip the real network load
    pump(1.5)
    assert len(found) == 1
    assert [p["id"] for p in found[0]] == ["4242", "farukdreamshot"]
    assert ("list_pages", "Found 2 Page(s)") in steps


def test_poll_gives_up_and_emits_empty(browser):
    found = []
    steps = []
    browser.pages_found.connect(found.append)
    browser.upload_step.connect(lambda step, detail: steps.append((step, detail)))
    browser._run_js = lambda code, cb: cb("[]")
    browser.list_pages()
    browser.view.loadFinished.emit(True)
    pump(1.5)
    assert found == [[]]
    assert any("No Pages found" in d for _s, d in steps)


def test_screenshot_v13_for_manual_review(window):
    """v1.3 screen: picker with auto-selected row + manual link field."""
    dlg = PagePickerDialog(PAGES, window)
    dlg.show()
    QApplication.processEvents()
    try:
        shot_dir = Path(__file__).parent / "_screenshots"
        shot_dir.mkdir(exist_ok=True)
        shot = shot_dir / "v13-page-picker.png"
        pix = dlg.grab()
        assert not pix.isNull()
        assert pix.save(str(shot), "PNG")
        assert shot.stat().st_size > 10_000
    finally:
        dlg.close()
        dlg.deleteLater()
        QApplication.processEvents()
