"""Auto-cleanup rules — including the hard rule:
the Facebook login session (cookies / WebEngine profile) is NEVER deleted."""

from pathlib import Path

from cleanup import PROTECTED_DIRS, collect_job_files, delete_files, is_protected, plan_cleanup
from config import CONFIG_DIR, WEBENGINE_PROFILE_DIR


def test_unconfirmed_upload_deletes_nothing(tmp_path):
    f = tmp_path / "part01.mp4"
    f.write_bytes(b"x")
    assert plan_cleanup([f], confirmed=False) == []


def test_confirmed_success_deletes_part_files(tmp_path):
    f = tmp_path / "part01.mp4"
    f.write_bytes(b"x")
    assert plan_cleanup([f], confirmed=True) == [f]


def test_missing_files_are_not_returned(tmp_path):
    assert plan_cleanup([tmp_path / "gone.mp4"], confirmed=True) == []


def test_protected_dirs_are_never_in_delete_list(tmp_path):
    # Even if a caller explicitly passes a protected path, it is dropped.
    evil = [
        WEBENGINE_PROFILE_DIR / "Cookies",
        WEBENGINE_PROFILE_DIR / "Local Storage" / "leveldb" / "x.log",
        CONFIG_DIR / "state.json",
        Path.home() / "something.mp4",
    ]
    assert plan_cleanup(evil, confirmed=True) == []
    for p in evil:
        assert is_protected(p)


def test_protected_dirs_include_config_and_webengine():
    assert WEBENGINE_PROFILE_DIR in PROTECTED_DIRS
    assert CONFIG_DIR in PROTECTED_DIRS


def test_non_protected_video_dir_is_deletable(tmp_path):
    f = tmp_path / "video.mp4"
    f.write_bytes(b"x")
    assert not is_protected(f)
    assert plan_cleanup([f], confirmed=True) == [f]


def test_delete_files_removes_and_reports(tmp_path):
    f = tmp_path / "a.mp4"
    f.write_bytes(b"x")
    deleted, errors = delete_files([f])
    assert deleted == [f]
    assert errors == []
    assert not f.exists()


def test_delete_files_reports_errors_for_directories(tmp_path):
    d = tmp_path / "adir"
    d.mkdir()
    deleted, errors = delete_files([d])
    assert deleted == []
    assert len(errors) == 1
    assert errors[0][0] == d


def test_collect_job_files(tmp_path):
    (tmp_path / "abc123_part01.mp4").write_bytes(b"x")
    (tmp_path / "abc123_part02.mp4").write_bytes(b"x")
    (tmp_path / "other_job.mp4").write_bytes(b"x")
    found = collect_job_files(tmp_path, "abc123")
    assert len(found) == 2
    assert all("abc123" in p.name for p in found)
