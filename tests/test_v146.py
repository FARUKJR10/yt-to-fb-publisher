"""v1.4.6 — download-hang fix + Refresh reboot + clean crash report.

PART A — the download hang (owner, 2026-11-30 ~02:48 Kali + ~03:25
Windows v1.4.5, same 1:50:03 Hindi drama): a pasted link sat at
"downloading..." FOREVER on both machines, no parts ever created, no
error anywhere. Root cause, verified against the installed yt-dlp
2026.11.23 source: the app never set ``socket_timeout`` and yt-dlp's
default is None — NO timeout at all — so a stalled connection blocks
forever inside urllib with no progress and no exception (retries only
trigger on a raised error, which never comes). The v1.4.2-style
stderr-pipe deadlock does NOT apply here: the downloader uses the
Python API (no subprocess) and yt-dlp's own ffmpeg postprocessor uses
``subprocess.run``/``communicate()``, which drains both pipes.

The fix: socket_timeout=30 + retries=10 in the yt-dlp options, a
no-progress watchdog (10 min -> DownloadTimeoutError, partial file
kept), throttled progress logging + the exact yt-dlp options in
app.log, and a duplicate-link guard (one job per URL).

PART B — Refresh = full app reboot (owner, 2026-11-30 ~03:27/03:28):
a "↻ REFRESH" button that stops all work, persists state, rotates
the crash log, spawns a detached new instance (which waits for the
old process to exit — no two live instances), and quits. The
Facebook login is NEVER touched: the WebEngine profile folder is
not deleted/cleared/re-created anywhere in the refresh path.
Scheduled parts survive the reboot via the persisted state.

PART C — "crash report sob clear hobe" (owner, 2026-11-30 ~03:29):
after a Refresh reboot the crash report is ALL CLEAR — the old
app.log is archived, the in-app Report view says "All clear — no
crashes" when there are no crash entries, and the deliberate
shutdown is never logged as a crash.
"""

import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication, QPushButton

import app_restart as restart_mod
import crashlog as crashlog_mod
import ui as ui_mod
import worker as worker_mod
from config import (
    DOWNLOAD_NO_PROGRESS_TIMEOUT_S,
    DOWNLOAD_PROGRESS_LOG_EVERY_PCT,
    DOWNLOAD_RETRIES,
    DOWNLOAD_SOCKET_TIMEOUT_S,
    VERSION,
)
from downloader import (
    DownloadTimeoutError,
    build_ydl_opts,
    download_video,
    normalize_video_url,
    video_id_from_url,
)
from state import CRASH_STATUSES, StateStore
from ui import MainWindow, ReportDialog
from worker import Job, JobEngine, Part

URL = "https://www.youtube.com/watch?v=CPX7tUiuedM&t"
URL_SAME_VIDEO = "https://www.youtube.com/watch?v=CPX7tUiuedM&t=600s"
URL_SHORT = "https://youtu.be/CPX7tUiuedM"
URL_OTHER = "https://www.youtube.com/watch?v=AAAAAAAAAAAAAAAAAAA"


# ------------------------------------------------------------------ fakes


class FakeYDL:
    """Stand-in for yt_dlp.YoutubeDL; records options, returns canned info.

    ``behavior`` controls what extract_info does: "ok" returns at
    once, "hang" blocks forever (never returns, never calls the
    progress hook — the owner's stuck download), "flood" fires the
    progress hook 100k times (a progress flood), "fail" raises.
    """

    last_opts = None
    behavior = "ok"
    hooks_seen = 0

    def __init__(self, opts):
        FakeYDL.last_opts = opts

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def extract_info(self, url, download=True):
        if FakeYDL.behavior == "hang":
            time.sleep(3600)  # never returns, never progresses
        if FakeYDL.behavior == "fail":
            raise RuntimeError("yt-dlp boom: ERROR: Video unavailable")
        if FakeYDL.behavior == "flood":
            hook = (self._opts_hooks() or [None])[0]
            for pct in range(100_001):
                if hook is not None:
                    FakeYDL.hooks_seen += 1
                    hook(
                        {
                            "status": "downloading",
                            "downloaded_bytes": pct * 1000,
                            "total_bytes": 100_000 * 1000,
                            "speed": 1024 * 1024,
                        }
                    )
            if hook is not None:
                hook({"status": "finished", "filename": "/tmp/dl/x.mp4"})
        return {
            "id": "CPX7tUiuedM",
            "title": "Hindi Drama Episode",
            "duration": 6603,
            "webpage_url": url,
            "thumbnail": "https://i.ytimg.com/vi/CPX7tUiuedM/hqdefault.jpg",
            "ext": "mp4",
        }

    def _opts_hooks(self):
        return (FakeYDL.last_opts or {}).get("progress_hooks") or []

    def prepare_filename(self, info):
        return "/tmp/dl/CPX7tUiuedM.mp4"


@pytest.fixture()
def fake_ydl(monkeypatch):
    """Install FakeYDL as yt_dlp.YoutubeDL (yt-dlp itself is not
    installed on this VM — same pattern as test_downloader.py)."""
    FakeYDL.behavior = "ok"
    FakeYDL.hooks_seen = 0
    FakeYDL.last_opts = None
    monkeypatch.setattr("yt_dlp.YoutubeDL", FakeYDL)
    return FakeYDL


def fake_metadata(title, duration_s, api_key, part_no=1, total_parts=1):
    return {
        "short_title": "Hindi Drama Episode",
        "description": "Hindi Drama Episode",
        "hashtags": "#drama",
        "source": "fake",
    }


@pytest.fixture()
def engine(qapp, tmp_state, tmp_path, monkeypatch):
    monkeypatch.setattr(worker_mod, "DOWNLOADS_DIR", tmp_path)
    monkeypatch.setattr(worker_mod, "PARTS_DIR", tmp_path / "parts")
    monkeypatch.setattr(JobEngine, "_wait_until_slot", lambda self, part: None)
    # Hold the engine thread still: these tests check job creation /
    # the duplicate guard, not the pipeline — a running thread would
    # race ahead and block 15 min waiting for an upload result.
    monkeypatch.setattr(JobEngine, "_ensure_running", lambda self: None)
    eng = JobEngine(
        tmp_state,
        downloader=lambda url, out_dir, cb=None: {
            "video_id": "CPX7tUiuedM",
            "title": "Hindi Drama Episode",
            "duration": 6603,
            "webpage_url": url,
            "filepath": str(tmp_path / "video.mp4"),
            "thumbnail": "",
        },
        metadata_fn=fake_metadata,
        runner=lambda cmd: SimpleNamespace(returncode=0, stderr=""),
    )
    eng.set_page({"id": "p1", "name": "Drama Vox", "url": "https://www.facebook.com/p1/"})
    return eng


@pytest.fixture()
def window(qapp, tmp_path, monkeypatch):
    """MainWindow with state redirected to a temp dir (test_ui_smoke pattern)."""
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


def _make_job(job_id, url=URL, status="queued", parts=None):
    return Job(
        id=job_id,
        url=url,
        title="Hindi Drama Episode",
        duration_s=6603.0,
        part_len_s=600,
        status=status,
        parts=parts or [],
        created_at=datetime.now().isoformat(timespec="seconds"),
    )


# ------------------------------------------------------------------ version


def test_version_is_1_4_12():
    assert VERSION == "1.4.12"
    assert DOWNLOAD_NO_PROGRESS_TIMEOUT_S == 600
    assert DOWNLOAD_SOCKET_TIMEOUT_S == 30
    assert DOWNLOAD_RETRIES == 10


# ------------------------------------------------------------------ PART A: timeouts


def test_download_opts_bound_the_connection(fake_ydl):
    opts = build_ydl_opts("/tmp/dl")
    assert opts["socket_timeout"] == 30
    assert opts["retries"] == 10
    assert opts["continuedl"] is True
    # Nothing else about the download changed: same 1080p format.
    assert "height<=1080" in opts["format"]
    assert opts["merge_output_format"] == "mp4"
    assert opts["noplaylist"] is True


def test_download_hang_fails_after_no_progress_timeout(fake_ydl, tmp_path):
    """The owner's exact symptom: yt-dlp blocks forever with no
    progress and no error. The watchdog must fail the job quickly
    (short timeout in the test) instead of hanging forever."""
    FakeYDL.behavior = "hang"
    logs: list[str] = []
    start = time.monotonic()
    with pytest.raises(DownloadTimeoutError, match="Download timed out"):
        download_video(
            URL, tmp_path, no_progress_timeout_s=0.6, log_fn=logs.append
        )
    elapsed = time.monotonic() - start
    # Fails at ~the timeout, not after minutes, and never hangs.
    assert elapsed < 30
    assert any("TIMEOUT" in line for line in logs)
    assert any("partial file kept" in line for line in logs)


def test_download_timeout_message_names_10_minutes(fake_ydl, tmp_path):
    FakeYDL.behavior = "hang"
    with pytest.raises(DownloadTimeoutError) as excinfo:
        download_video(URL, tmp_path, no_progress_timeout_s=0.3, log_fn=lambda m: None)
    assert "Download timed out" in str(excinfo.value)
    # The default (600 s) timeout formats as "10 minutes" in the message.
    from downloader import _format_timeout

    assert _format_timeout(600) == "10 minutes"
    assert _format_timeout(30) == "30 seconds"
    assert _format_timeout(60) == "1 minute"


def test_progress_flood_does_not_hang_and_log_stays_throttled(
    fake_ydl, tmp_path
):
    """100k progress callbacks (a flood) must complete promptly and
    must NOT produce 100k log lines — the log is throttled to one
    line per 5%."""
    FakeYDL.behavior = "flood"
    logs: list[str] = []
    start = time.monotonic()
    info = download_video(URL, tmp_path, log_fn=logs.append)
    elapsed = time.monotonic() - start
    assert info["title"] == "Hindi Drama Episode"
    assert elapsed < 30
    assert FakeYDL.hooks_seen == 100_001
    pct_lines = [line for line in logs if line.startswith("download ") and "%" in line]
    # One line per 5% step (0..100) + start/finish/OK lines — bounded.
    assert len(pct_lines) <= 100 // DOWNLOAD_PROGRESS_LOG_EVERY_PCT + 2
    assert len(logs) < 40


def test_download_logs_command_and_failure(fake_ydl, tmp_path):
    """On failure the log carries the exact yt-dlp options (the
    diagnosable equivalent of the command) and the error itself."""
    FakeYDL.behavior = "fail"
    logs: list[str] = []
    with pytest.raises(RuntimeError, match="Video unavailable"):
        download_video(URL, tmp_path, log_fn=logs.append)
    start_lines = [line for line in logs if line.startswith("download start:")]
    assert len(start_lines) == 1
    assert "yt-dlp" in start_lines[0]
    assert "--socket-timeout 30" in start_lines[0]
    assert URL in start_lines[0]
    assert any("download FAILED" in line and "Video unavailable" in line for line in logs)


def test_download_success_logs_ok(fake_ydl, tmp_path):
    logs: list[str] = []
    info = download_video(URL, tmp_path, log_fn=logs.append)
    assert info["video_id"] == "CPX7tUiuedM"
    assert any(line.startswith("download OK:") for line in logs)


def test_extract_info_uses_socket_timeout(fake_ydl):
    from downloader import extract_info

    info = extract_info(URL)
    assert info["video_id"] == "CPX7tUiuedM"
    assert FakeYDL.last_opts["socket_timeout"] == 30
    assert FakeYDL.last_opts["retries"] == 10


def test_video_id_parsing():
    assert video_id_from_url(URL) == "CPX7tUiuedM"
    assert video_id_from_url(URL_SAME_VIDEO) == "CPX7tUiuedM"
    assert video_id_from_url(URL_SHORT) == "CPX7tUiuedM"
    assert video_id_from_url("https://www.youtube.com/shorts/CPX7tUiuedM") == "CPX7tUiuedM"
    assert video_id_from_url("https://www.youtube.com/embed/CPX7tUiuedM") == "CPX7tUiuedM"
    assert video_id_from_url("not a url") == ""
    assert normalize_video_url(URL) == normalize_video_url(URL_SAME_VIDEO)
    assert normalize_video_url(URL) == normalize_video_url(URL_SHORT)
    assert normalize_video_url(URL) != normalize_video_url(URL_OTHER)


# ------------------------------------------------------------------ PART A: duplicate guard


def test_duplicate_url_rejected(engine, tmp_state):
    job1 = engine.add_job(URL, part_len_s=600, crop="center")
    assert job1.status == "queued"
    assert len(engine.jobs) == 1
    job2 = engine.add_job(URL, part_len_s=600, crop="center")
    # Same job back — no second job, no second download.
    assert job2 is job1
    assert len(engine.jobs) == 1
    assert len(tmp_state.data["jobs"]) == 1
    assert any(
        "This link is already downloading." in row.get("detail", "")
        for row in tmp_state.data["report"]
    )


def test_duplicate_url_same_video_different_params(engine):
    job1 = engine.add_job(URL, part_len_s=600, crop="center")
    assert engine.add_job(URL_SAME_VIDEO, part_len_s=600, crop="center") is job1
    assert engine.add_job(URL_SHORT, part_len_s=600, crop="center") is job1
    assert len(engine.jobs) == 1


def test_different_video_creates_new_job(engine):
    engine.add_job(URL, part_len_s=600, crop="center")
    job2 = engine.add_job(URL_OTHER, part_len_s=600, crop="center")
    assert len(engine.jobs) == 2
    assert job2.url == URL_OTHER


def test_duplicate_allowed_after_job_done_or_failed(engine):
    job = engine.add_job(URL, part_len_s=600, crop="center")
    job.status = "failed"  # a failed download may be retried
    retry = engine.add_job(URL, part_len_s=600, crop="center")
    assert retry is not job
    assert len(engine.jobs) == 2
    retry.status = "done"
    again = engine.add_job(URL, part_len_s=600, crop="center")
    assert again is not retry
    assert len(engine.jobs) == 3


def test_start_button_shows_duplicate_message(window, monkeypatch):
    """The UI pre-check: pressing START on a link that is already
    downloading says so and does NOT start a second job."""
    window.state.select_page("p1", "Drama Vox", "https://www.facebook.com/p1/")
    window.engine.set_page(window.state.selected_page)
    # Hold the engine thread still so the job stays queued.
    monkeypatch.setattr(JobEngine, "_ensure_running", lambda self: None)
    window.link_edit.setText(URL)
    first = window.engine.add_job(URL, part_len_s=600, crop="center")
    assert first.status == "queued"
    window._on_start()
    QApplication.processEvents()
    assert len(window.engine.jobs) == 1
    assert window.engine.jobs[0] is first
    assert "This link is already downloading." in window.report_box.toPlainText()


# ------------------------------------------------------------------ PART B: Refresh reboot


def test_parse_restart_pid():
    assert restart_mod.parse_restart_pid(["--restart-from-pid=1234"]) == 1234
    assert restart_mod.parse_restart_pid(["--restart-from-pid", "99"]) == 99
    assert restart_mod.parse_restart_pid([]) is None
    assert restart_mod.parse_restart_pid(["--restart-from-pid=abc"]) is None
    assert restart_mod.parse_restart_pid(["--restart-from-pid=-5"]) is None
    assert restart_mod.parse_restart_pid(["--other=1"]) is None


def test_build_restart_command_source(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    cmd = restart_mod.build_restart_command(1234)
    assert cmd[0] == sys.executable
    assert cmd[1].endswith("main.py")
    assert cmd[2] == "--restart-from-pid=1234"


def test_build_restart_command_frozen(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    cmd = restart_mod.build_restart_command(1234)
    # Frozen: sys.executable IS the app — relaunched bare.
    assert cmd == [sys.executable, "--restart-from-pid=1234"]


def test_pid_alive_and_wait():
    assert restart_mod.pid_alive(os.getpid()) is True
    assert restart_mod.pid_alive(999999) is False
    # A short-lived process exits inside the wait. It must NOT be a
    # child of this process: a dead child stays a zombie until
    # wait()ed, and kill(pid, 0) reports a zombie as alive. So the
    # sleeper is double-forked (bash backgrounds it and exits) and
    # init reaps it when it finishes.
    out = subprocess.run(
        ["bash", "-c", "sleep 0.3 & echo $!"],
        capture_output=True, text=True, timeout=10,
    )
    sleeper = int(out.stdout.strip())
    assert restart_mod.pid_alive(sleeper) is True
    assert restart_mod.wait_for_pid_exit(sleeper, timeout_s=5) is True
    # A live process does NOT exit inside a tiny wait.
    proc = subprocess.Popen(["sleep", "30"])
    try:
        assert restart_mod.wait_for_pid_exit(proc.pid, timeout_s=0.3) is False
    finally:
        proc.kill()
        proc.wait()


def test_spawn_restart_instance_detached(monkeypatch):
    """Spawning is detached (new session, no stdio pipes) and carries
    the restart flag — without actually launching anything."""
    calls: list[dict] = []

    class FakePopen:
        def __init__(self, cmd, **kwargs):
            calls.append({"cmd": cmd, "kwargs": kwargs})

    monkeypatch.setattr(restart_mod.subprocess, "Popen", FakePopen)
    restart_mod.spawn_restart_instance(pid=4242)
    assert len(calls) == 1
    cmd, kwargs = calls[0]["cmd"], calls[0]["kwargs"]
    assert cmd[2] == "--restart-from-pid=4242"
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["stdout"] is subprocess.DEVNULL
    assert kwargs["stderr"] is subprocess.DEVNULL
    assert kwargs.get("start_new_session") is True


def test_refresh_button_present(window):
    btn = window.findChild(QPushButton, "refresh")
    assert btn is not None
    assert btn.text() == "↻   REFRESH"


def test_refresh_reboots_keeps_login_and_scheduled_parts(
    window, tmp_path, monkeypatch
):
    """The full Refresh path, end to end (spawn + quit faked):

    * a stuck downloading job is stopped,
    * a cut part with a future slot survives (state persisted),
    * the crash log is rotated and the report is cleared,
    * the WebEngine profile folder is NOT touched (sentinel intact),
    * the new instance is spawned with this process's PID.
    """
    # Fake profile dir with a sentinel "cookie" file: Refresh must
    # never delete, clear or re-create anything in it.
    profile = tmp_path / "webengine"
    profile.mkdir()
    sentinel = profile / "Cookies"
    sentinel.write_bytes(b"fake-facebook-cookies")
    monkeypatch.setattr(ui_mod, "WEBENGINE_PROFILE_DIR", profile)

    # A stuck job + a ready part with a future slot + a failed entry.
    past = datetime.now() - timedelta(hours=2)
    future = datetime.now() + timedelta(hours=3)
    part_file = tmp_path / "parts" / "job1_part01.mp4"
    part_file.parent.mkdir(parents=True, exist_ok=True)
    part_file.write_bytes(b"fake-media")
    job = Job(
        id="job1",
        url=URL,
        title="Hindi Drama Episode",
        duration_s=6603.0,
        part_len_s=600,
        status="downloading",  # stuck, like the owner's report
        parts=[
            Part(
                no=1, start_s=0.0, end_s=600.0, file=str(part_file),
                status="cut", scheduled_at=future.isoformat(timespec="seconds"),
            )
        ],
        source_file=str(tmp_path / "video.mp4"),
        created_at=past.isoformat(timespec="seconds"),
    )
    window.engine.jobs.append(job)
    window._current_job = job
    window.state.upsert_job(job.to_dict())
    window.state.add_report("job1", 1, "failed", "Upload failed: boom", error="boom")
    window.state.add_report("job1", None, "scheduled", "Part 1 scheduled")

    # Rotate the crash log inside the tmp dir, not the real config dir.
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    app_log = log_dir / "app.log"
    app_log.write_text("2026-11-30 old crash line\n", encoding="utf-8")
    monkeypatch.setattr(crashlog_mod, "_log_path", app_log)
    monkeypatch.setattr(
        ui_mod, "rotate_crash_log", lambda: crashlog_mod.rotate_crash_log(log_dir)
    )

    spawned: list[dict] = []
    monkeypatch.setattr(
        ui_mod,
        "spawn_restart_instance",
        lambda pid=None: spawned.append({"pid": pid or os.getpid()}),
    )
    quit_called: list[bool] = []
    monkeypatch.setattr(
        ui_mod.QApplication, "quit", classmethod(lambda cls: quit_called.append(True))
    )

    btn = window.findChild(QPushButton, "refresh")
    btn.click()
    QApplication.processEvents()

    # 1. The new instance was spawned for THIS process, and we quit.
    assert len(spawned) == 1
    assert spawned[0]["pid"] == os.getpid()
    assert quit_called == [True]
    # 2. Scheduled/ready parts survive: state still has the job + part.
    saved = next(j for j in window.state.data["jobs"] if j["id"] == "job1")
    assert saved["parts"][0]["status"] == "cut"
    assert saved["parts"][0]["file"] == str(part_file)
    # 3. Crash report cleared: no failed entries left, scheduled kept.
    assert window.state.crash_entries() == []
    assert any(
        row.get("status") == "scheduled" for row in window.state.data["report"]
    )
    # 4. Crash log rotated: old lines archived, fresh log started.
    #    ("refresh clicked" was logged just before the rotation, so
    #    it is archived with the old lines — that is correct.)
    archived = (log_dir / "app.log.1").read_text(encoding="utf-8")
    assert "2026-11-30 old crash line" in archived
    assert "refresh clicked" in archived
    # 5. Facebook profile untouched: sentinel byte-identical.
    assert sentinel.read_bytes() == b"fake-facebook-cookies"
    # 6. No crash entry was recorded for the deliberate shutdown:
    #    the fresh log holds only the clean-stop lifecycle line.
    assert app_log.exists()
    fresh = app_log.read_text(encoding="utf-8")
    assert "UNCAUGHT EXCEPTION" not in fresh
    assert "refresh: state saved" in fresh


def test_refresh_spawn_failure_stays_open(window, tmp_path, monkeypatch):
    """If the relaunch itself fails, Refresh must NOT quit — the
    owner would otherwise be left with no app at all."""
    quit_called: list[bool] = []
    monkeypatch.setattr(
        ui_mod.QApplication, "quit", classmethod(lambda cls: quit_called.append(True))
    )
    warnings: list[tuple] = []
    monkeypatch.setattr(
        ui_mod.QMessageBox, "warning", lambda *a, **k: warnings.append(a)
    )
    # Keep the crash log inside the tmp dir, not the real config dir.
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    monkeypatch.setattr(crashlog_mod, "_log_path", log_dir / "app.log")
    monkeypatch.setattr(ui_mod, "rotate_crash_log", lambda: None)

    def _boom(pid=None):
        raise OSError("no such executable")

    monkeypatch.setattr(ui_mod, "spawn_restart_instance", _boom)
    window._on_refresh()
    QApplication.processEvents()
    assert quit_called == []
    assert warnings, "a warning dialog must tell the owner the restart failed"
    assert "Could not restart" in warnings[0][2]


# ------------------------------------------------------------------ PART C: clean crash report


def test_rotate_crash_log(tmp_path, monkeypatch):
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    app_log = log_dir / "app.log"
    app_log.write_text("old line 1\nold line 2\n", encoding="utf-8")
    monkeypatch.setattr(crashlog_mod, "_log_path", app_log)
    archive = crashlog_mod.rotate_crash_log(log_dir)
    assert archive == log_dir / "app.log.1"
    assert archive.read_text(encoding="utf-8") == "old line 1\nold line 2\n"
    # The next log_event recreates a FRESH app.log (old lines gone).
    assert not app_log.exists()
    crashlog_mod.log_event("fresh line after rotation")
    assert app_log.read_text(encoding="utf-8").strip().endswith("fresh line after rotation")
    assert "old line" not in app_log.read_text(encoding="utf-8")


def test_rotate_crash_log_no_file(tmp_path):
    assert crashlog_mod.rotate_crash_log(tmp_path) is None


def test_clear_crash_entries_keeps_history(tmp_state):
    tmp_state.add_report("j1", 1, "failed", "Cut failed", error="boom")
    tmp_state.add_report("j1", None, "done_with_errors", "Job finished with failed parts")
    tmp_state.add_report("j1", 2, "scheduled", "Part 2 scheduled")
    tmp_state.add_report("j1", None, "downloaded", "Downloaded: X")
    assert len(tmp_state.crash_entries()) == 2
    removed = tmp_state.clear_crash_entries()
    assert removed == 2
    assert tmp_state.crash_entries() == []
    # Non-crash history stays.
    assert [r["status"] for r in tmp_state.data["report"]] == [
        "scheduled",
        "downloaded",
    ]
    # Job/part state untouched by the clear.
    assert tmp_state.data["jobs"] == []


def test_report_dialog_all_clear_when_no_crashes(qapp):
    report = [
        {"time": "2026-11-30T03:00:00", "job_id": "job1", "part_no": 1,
         "status": "scheduled", "detail": "Part 1 scheduled", "url": "", "error": None},
        {"time": "2026-11-30T02:00:00", "job_id": "job1", "part_no": None,
         "status": "downloaded", "detail": "Downloaded: X", "url": "", "error": None},
    ]
    dlg = ReportDialog(report)
    assert dlg.status_label.text() == "All clear — no crashes ✓"
    dlg.close()


def test_report_dialog_shows_crash_count(qapp):
    report = [
        {"time": "2026-11-30T03:00:00", "job_id": "job1", "part_no": 1,
         "status": "failed", "detail": "Upload failed", "url": "", "error": "boom"},
        {"time": "2026-11-30T02:00:00", "job_id": "job1", "part_no": None,
         "status": "downloaded", "detail": "Downloaded: X", "url": "", "error": None},
    ]
    dlg = ReportDialog(report)
    assert "1 crash/error entry" in dlg.status_label.text()
    assert "All clear" not in dlg.status_label.text()
    dlg.close()


def test_report_dialog_empty_is_all_clear(qapp):
    dlg = ReportDialog([])
    assert dlg.status_label.text() == "All clear — no crashes ✓"
    dlg.close()


def test_crash_statuses_cover_failed_and_done_with_errors():
    assert "failed" in CRASH_STATUSES
    assert "done_with_errors" in CRASH_STATUSES
