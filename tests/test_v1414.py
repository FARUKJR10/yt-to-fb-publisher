"""v1.4.14 — Clean Storage button: free the cache on demand.

The owner watched storage sit at 8.2 GB because auto-cleanup only
deletes a part file after a confirmed upload — and nothing had
succeeded yet. The button deletes cut part .mp4 + thumb files under
PARTS_DIR, never a part that is cutting or uploading right now, never
the downloaded original, never anything outside PARTS_DIR, never the
Facebook login. Deleted parts are simply re-cut from the original
when the job resumes (the cutter skips only parts whose file is on
disk), so cleaning is safe, not destructive.
"""

import config
import ui as ui_mod
from cleanup import collect_cleanable_part_files, delete_files, format_bytes
from state import StateStore
from ui import MainWindow
from worker import Job, Part

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox


def test_version_is_1_4_14():
    assert config.VERSION == "1.4.15"


def test_format_bytes():
    assert format_bytes(0) == "0 B"
    assert format_bytes(512) == "512 B"
    assert format_bytes(3100) == "3.1 KB"
    assert format_bytes(2_500_000) == "2.5 MB"
    assert format_bytes(8_200_000_000) == "8.2 GB"


def _make_part(no, path, thumb="", status="cut"):
    return Part(
        no=no, start_s=(no - 1) * 600, end_s=no * 600,
        file=str(path), thumb=str(thumb) if thumb else "", status=status,
    )


def test_clean_deletes_parts_and_thumbs_keeps_original_and_login(tmp_path):
    """(a) Cleaning deletes part .mp4 + thumbs and frees the counted
    size; the downloaded original and the login dir are untouched."""
    parts_dir = tmp_path / "parts"
    parts_dir.mkdir()
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    login = tmp_path / "webengine"
    login.mkdir()
    p1 = parts_dir / "job1_part01.mp4"
    p1.write_bytes(b"x" * 1000)
    t1 = parts_dir / "job1_part01.jpg"
    t1.write_bytes(b"x" * 100)
    p2 = parts_dir / "job1_part02.mp4"
    p2.write_bytes(b"x" * 2000)
    original = downloads / "video.mp4"
    original.write_bytes(b"x" * 5000)
    cookie = login / "Cookies"
    cookie.write_bytes(b"x" * 300)

    parts = [
        _make_part(1, p1, t1, status="cut"),
        _make_part(2, p2, status="failed"),
    ]
    cleanable, skipped = collect_cleanable_part_files(parts, parts_dir)
    assert skipped == 0
    assert {p for p, _s in cleanable} == {p1, t1, p2}
    assert sum(s for _p, s in cleanable) == 3100

    deleted, errors = delete_files([p for p, _s in cleanable])
    assert errors == []
    assert len(deleted) == 3
    assert not p1.exists() and not t1.exists() and not p2.exists()
    # Original video and login cookies are untouched.
    assert original.exists() and original.stat().st_size == 5000
    assert cookie.exists() and cookie.stat().st_size == 300


def test_in_flight_parts_keep_files(tmp_path):
    """(b) A part currently cutting or uploading keeps its file —
    it is skipped, not deleted, even though the file is on disk."""
    parts_dir = tmp_path / "parts"
    parts_dir.mkdir()
    cutting = parts_dir / "job1_part01.mp4"
    cutting.write_bytes(b"x" * 1000)
    cutting_thumb = parts_dir / "job1_part01.jpg"
    cutting_thumb.write_bytes(b"x" * 100)
    uploading = parts_dir / "job1_part02.mp4"
    uploading.write_bytes(b"x" * 2000)
    done = parts_dir / "job1_part03.mp4"
    done.write_bytes(b"x" * 4000)

    parts = [
        _make_part(1, cutting, cutting_thumb, status="cutting"),
        _make_part(2, uploading, status="uploading"),
        _make_part(3, done, status="cut"),
    ]
    cleanable, skipped = collect_cleanable_part_files(parts, parts_dir)
    assert {p for p, _s in cleanable} == {done}
    assert skipped == 3  # cutting .mp4 + thumb, uploading .mp4

    deleted, errors = delete_files([p for p, _s in cleanable])
    assert errors == []
    assert not done.exists()
    assert cutting.exists() and cutting_thumb.exists() and uploading.exists()


def test_nothing_to_clean(tmp_path):
    """(c) Nothing to clean: no parts, missing files, or files
    outside PARTS_DIR — nothing is collected, nothing deleted."""
    parts_dir = tmp_path / "parts"
    parts_dir.mkdir()
    cleanable, skipped = collect_cleanable_part_files([], parts_dir)
    assert cleanable == [] and skipped == 0

    ghost = parts_dir / "job1_part01.mp4"  # referenced but not on disk
    cleanable, skipped = collect_cleanable_part_files(
        [_make_part(1, ghost, status="cut")], parts_dir
    )
    assert cleanable == [] and skipped == 0

    # A hand-edited state file pointing outside PARTS_DIR is ignored.
    outside = tmp_path / "elsewhere.mp4"
    outside.write_bytes(b"x" * 100)
    cleanable, skipped = collect_cleanable_part_files(
        [_make_part(1, outside, status="cut")], parts_dir
    )
    assert cleanable == [] and skipped == 0
    assert outside.exists()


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


def test_clean_button_deletes_and_reports(window, tmp_path, monkeypatch):
    """(e) The status-bar button: confirm Yes deletes the part files,
    appends the report line, and refreshes the storage label."""
    parts_dir = tmp_path / "parts"
    parts_dir.mkdir()
    p1 = parts_dir / "job1_part01.mp4"
    p1.write_bytes(b"x" * 1000)
    t1 = parts_dir / "job1_part01.jpg"
    t1.write_bytes(b"x" * 100)
    monkeypatch.setattr(ui_mod, "PARTS_DIR", parts_dir)
    monkeypatch.setattr(
        ui_mod.QMessageBox, "question",
        staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes),
    )

    assert window.clean_btn is not None
    assert "Clean Storage" in window.clean_btn.text()

    job = Job(id="job1", url="https://www.youtube.com/watch?v=x", parts=[
        _make_part(1, p1, t1, status="cut"),
    ])
    window.engine.jobs.append(job)

    window.clean_btn.click()
    QApplication.processEvents()

    assert not p1.exists() and not t1.exists()
    assert "Cleaned storage: freed 1.1 KB (2 part files)." in window.report_box.toPlainText()
    assert window.sb_storage.text().startswith("Storage:")


def test_clean_button_nothing_to_clean_no_dialog(window, tmp_path, monkeypatch):
    """(c, UI) With nothing on disk the button reports that and never
    shows the confirmation dialog."""
    monkeypatch.setattr(ui_mod, "PARTS_DIR", tmp_path / "parts")
    calls = []
    monkeypatch.setattr(
        ui_mod.QMessageBox, "question",
        staticmethod(lambda *a, **k: calls.append(True) or QMessageBox.StandardButton.Yes),
    )

    window.clean_btn.click()
    QApplication.processEvents()

    assert calls == []
    assert "nothing to clean" in window.report_box.toPlainText()


def test_clean_button_cancel_deletes_nothing(window, tmp_path, monkeypatch):
    """Cancel in the confirm dialog deletes nothing."""
    parts_dir = tmp_path / "parts"
    parts_dir.mkdir()
    p1 = parts_dir / "job1_part01.mp4"
    p1.write_bytes(b"x" * 1000)
    monkeypatch.setattr(ui_mod, "PARTS_DIR", parts_dir)
    monkeypatch.setattr(
        ui_mod.QMessageBox, "question",
        staticmethod(lambda *a, **k: QMessageBox.StandardButton.No),
    )
    window.engine.jobs.append(Job(
        id="job1", url="https://www.youtube.com/watch?v=x",
        parts=[_make_part(1, p1, status="cut")],
    ))

    window.clean_btn.click()
    QApplication.processEvents()

    assert p1.exists()
    assert "Cleaned storage" not in window.report_box.toPlainText()
