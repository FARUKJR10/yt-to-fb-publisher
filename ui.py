"""Main window — follows Design 6 (Dark Glassmorphism Teal, ui-06).

Layout mirrors the approved mockup: header with logo + Page pill,
left card (link, 9:16 preview frame selection, part-length slider with
live part count, hashtags), right card (upload queue with per-clip Play
buttons, START AUTO UPLOAD, report), status bar.

The Facebook browser lives in its own window (Facebook Login button)
but is created lazily and hidden so uploads can run without it open.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QTimer, Signal, Slot
from PySide6.QtGui import QImage
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSlider,
    QSpinBox,
    QStatusBar,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app_restart import spawn_restart_instance
from cleanup import collect_cleanable_part_files, delete_files, format_bytes
from crashlog import crash_log_path, log_event, rotate_crash_log
from ffmpeg_cmd import extract_frame, grade_thumbnail, run_ffmpeg_with_progress
from config import (
    APP_NAME,
    CACHE_DIR,
    CROP_POSITIONS,
    DEFAULT_CROP,
    DEFAULT_SPEED,
    MAX_PART_LENGTH_MIN,
    MIN_PART_LENGTH_MIN,
    PART_LENGTH_STEP_MIN,
    PARTS_DIR,
    SPEED_STEPS,
    WEBENGINE_PROFILE_DIR,
)
from lut import (
    CUSTOM_LUT,
    LUT_PRESETS,
    list_lut_presets,
    resolve_lut,
    speed_label,
    validate_cube_file,
)
from parts import format_duration, part_count
from player import ClipPlayerDialog
from preview_player import PreviewPane, extract_video_id, format_time
from state import CRASH_STATUSES, StateStore
from uploader import QT_AVAILABLE as BROWSER_OK
from uploader import FacebookBrowser, page_from_url
from worker import Job, JobEngine

# ------------------------------------------------------------------ styling
TEAL = "#2DD4BF"
TEAL_DARK = "#0E7490"
MUTED = "#7FB5AC"
TEXT = "#E6FFFA"
TEXT_DIM = "#A7D8CF"

QSS = """
QMainWindow, QDialog { background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
  stop:0 #03161B, stop:0.55 #062A31, stop:1 #04222B); }
QWidget { color: #E6FFFA; font-family: 'Segoe UI', Arial, sans-serif; }
QLabel#lbl { font-size: 11px; letter-spacing: 2px; color: #7FB5AC; }
QLabel#title { font-size: 23px; font-weight: 700; }
QLabel#sub { color: #7FB5AC; font-size: 13px; }
QLabel#vtitle { font-size: 16px; font-weight: 600; }
QLabel#vmeta { color: #7FB5AC; font-size: 13px; }
QLabel#bignum { font-size: 34px; font-weight: 800; color: #2DD4BF; }
QLabel#chip { background: rgba(45,212,191,0.10); border: 1px solid rgba(45,212,191,0.30);
  color: #5EEAD4; border-radius: 12px; padding: 4px 10px; font-size: 12px; }
QFrame#card { background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.12);
  border-radius: 18px; }
QLineEdit { background: rgba(3,22,27,0.7); border: 1px solid rgba(45,212,191,0.45);
  border-radius: 10px; color: #E6FFFA; padding: 12px 14px; font-size: 14px; }
QPushButton#primary { background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
  stop:0 #2DD4BF, stop:1 #14B8A6); color: #03211D; border: none; border-radius: 10px;
  padding: 12px 22px; font-weight: 700; font-size: 14px; }
QPushButton#primary:hover { background: #2DD4BF; }
QPushButton#bigstart { background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
  stop:0 #2DD4BF, stop:1 #0D9488); color: #03211D; border: none; border-radius: 12px;
  padding: 15px; font-size: 16px; font-weight: 800; }
QPushButton#schedall { background: rgba(45,212,191,0.12); border: 1px solid rgba(45,212,191,0.55);
  color: #5EEAD4; border-radius: 12px; padding: 12px; font-size: 14px; font-weight: 700; }
QPushButton#schedall:hover { background: rgba(45,212,191,0.22); }
QPushButton#refresh { background: rgba(45,212,191,0.12); border: 1px solid rgba(45,212,191,0.55);
  color: #5EEAD4; border-radius: 12px; padding: 12px; font-size: 14px; font-weight: 700; }
QPushButton#refresh:hover { background: rgba(45,212,191,0.22); }
QPushButton#ghost { background: rgba(45,212,191,0.10); border: 1px solid rgba(45,212,191,0.45);
  color: #5EEAD4; border-radius: 18px; padding: 7px 16px; font-size: 13px; font-weight: 600; }
QPushButton#framebtn { background: rgba(255,255,255,0.06); border: 2px solid rgba(255,255,255,0.15);
  color: #BFEDE4; border-radius: 8px; padding: 8px 4px; font-size: 11px; }
QPushButton#framebtn:checked { border-color: #2DD4BF; background: rgba(45,212,191,0.18); }
QPushButton#playbtn { background: rgba(45,212,191,0.15); border: 1px solid rgba(45,212,191,0.5);
  color: #5EEAD4; border-radius: 16px; font-size: 12px; }
QListWidget { background: transparent; border: none; outline: none; }
QListWidget::item { border-bottom: 1px solid rgba(255,255,255,0.07); }
QTextEdit#report { background: rgba(3,22,27,0.6); border: 1px solid rgba(45,212,191,0.25);
  border-radius: 12px; padding: 10px 14px; font-size: 13px; color: #A7D8CF; }
QSlider::groove:horizontal { height: 8px; border-radius: 4px; background: rgba(255,255,255,0.12); }
QSlider::handle:horizontal { width: 20px; height: 20px; margin: -6px 0;
  border-radius: 10px; background: #2DD4BF; border: 3px solid #062A31; }
QSlider::sub-page:horizontal { background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
  stop:0 #2DD4BF, stop:1 #22D3EE); border-radius: 4px; }
QProgressBar { background: rgba(255,255,255,0.08); border: 1px solid rgba(45,212,191,0.35);
  border-radius: 6px; height: 14px; text-align: center; color: #E6FFFA; font-size: 11px; }
QProgressBar::chunk { background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
  stop:0 #2DD4BF, stop:1 #0D9488); border-radius: 6px; }
QProgressBar#overallbar { height: 18px; font-size: 12px; font-weight: 600; }
QStatusBar { color: #A7D8CF; font-size: 13px; }
QStatusBar::item { border: none; }
QTableWidget { background: rgba(3,22,27,0.6); color: #E6FFFA; gridline-color: rgba(255,255,255,0.08); }
QHeaderView::section { background: rgba(45,212,191,0.15); color: #5EEAD4; border: none; padding: 6px; }
QComboBox, QSpinBox { background: rgba(3,22,27,0.7); border: 1px solid rgba(45,212,191,0.45);
  border-radius: 8px; padding: 8px; color: #E6FFFA; }
"""

YOUTUBE_RE = re.compile(r"^(https?://)?(www\.)?(youtube\.com/watch\?|youtu\.be/)")

# ------------------------------------------------------------------ async helper


# Active _AsyncRunner threads. A QThread with no Python reference is
# garbage-collected immediately — and Qt ABORTS the process if a QThread
# is destroyed while its thread is still running ("QThread: Destroyed
# while thread '' is still running", exit 134). That is exactly what
# killed the app on Paste: run_async() returned the runner, both callers
# discarded it, CPython freed it at once. The set below holds every
# runner until its `finished` signal fires, then drops it.
_ACTIVE_RUNNERS: set["_AsyncRunner"] = set()


class _AsyncRunner(QThread):
    """Run ``fn`` in a thread, deliver the result via ``done`` (GUI thread)."""

    done = Signal(object, object)  # result, error

    def __init__(self, fn):
        super().__init__()
        self._fn = fn

    def run(self):  # noqa: N802
        try:
            self.done.emit(self._fn(), None)
        except Exception as exc:  # noqa: BLE001
            self.done.emit(None, exc)


def run_async(fn, callback):
    """Run ``fn`` off the GUI thread; call ``callback(result, error)`` on it.

    The runner stays referenced in _ACTIVE_RUNNERS until it finishes, so
    it can never be garbage-collected mid-flight.
    """
    runner = _AsyncRunner(fn)
    _ACTIVE_RUNNERS.add(runner)
    runner.done.connect(callback)
    # `finished` fires after run() returns, so deleting then is safe.
    runner.finished.connect(runner.deleteLater)
    runner.finished.connect(lambda: _ACTIVE_RUNNERS.discard(runner))
    runner.start()
    return runner


def wait_for_async_runners(timeout_s: float = 5.0) -> None:
    """Block (GUI thread) until in-flight async runners finish, or timeout.

    Call before quitting so a runner is never destroyed mid-flight at
    exit. Only waits for the THREAD to finish; queued `done` callbacks
    are delivered afterwards by the event loop as usual.
    """
    import time

    deadline = time.monotonic() + timeout_s
    for runner in list(_ACTIVE_RUNNERS):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        runner.wait(int(remaining * 1000))


# ------------------------------------------------------------------ dialogs


class PagePickerDialog(QDialog):
    """Pick the ONE Facebook Page uploads go to.

    v1.2 bug (fixed here): _accept() silently returned when no row
    was selected, and no row is selected by default — so clicking
    "Select this Page" without first clicking a row did nothing and
    the dialog just stayed open. Now the first row is auto-selected
    on open, _accept() falls back to the first row, and a single
    click on a row immediately marks it selected. A manual fallback
    lets the owner paste a Page link directly when Facebook's DOM
    blocks the automatic list.
    """

    def __init__(self, pages: list[dict], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Select Facebook Page")
        self.setMinimumSize(420, 380)
        self.pages = pages
        self.selected: dict | None = None
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Your Pages — pick ONE. The app remembers it."))
        self.list = QListWidget()
        for p in pages:
            self.list.addItem(QListWidgetItem(f"{p['name']}  ({p['id']})"))
        self.list.itemDoubleClicked.connect(self._accept_item)
        self.list.currentRowChanged.connect(self._on_row_changed)
        layout.addWidget(self.list)
        self.status_label = QLabel("")
        layout.addWidget(self.status_label)
        if pages:
            # Auto-select the first row (also covers a single-page
            # list) so "Select this Page" always has a selection.
            self.list.setCurrentRow(0)
            layout.addWidget(QLabel("Or paste a Page link directly:"))
        else:
            layout.addWidget(
                QLabel("No Pages were found automatically — paste your Page link below:")
            )
        manual_row = QHBoxLayout()
        self.manual_edit = QLineEdit()
        self.manual_edit.setPlaceholderText("https://www.facebook.com/YourPage")
        self.manual_edit.returnPressed.connect(self._use_manual_link)
        manual_row.addWidget(self.manual_edit, 1)
        self.manual_btn = QPushButton("Use this Page link")
        self.manual_btn.setObjectName("primary")
        self.manual_btn.clicked.connect(self._use_manual_link)
        manual_row.addWidget(self.manual_btn)
        layout.addLayout(manual_row)
        self.manual_error = QLabel("")
        self.manual_error.setStyleSheet("color: #F87171; font-size: 12px;")
        layout.addWidget(self.manual_error)
        self.select_btn = QPushButton("Select this Page")
        self.select_btn.setObjectName("primary")
        self.select_btn.clicked.connect(self._accept)
        layout.addWidget(self.select_btn)

    def _on_row_changed(self, row: int):
        """Single click on a row marks it selected at once."""
        if 0 <= row < len(self.pages):
            self.status_label.setText(f"Selected: {self.pages[row]['name']}")
        else:
            self.status_label.setText("")

    def _accept_item(self, item):
        """Double-click: select exactly the row that was double-clicked."""
        row = self.list.row(item)
        if 0 <= row < len(self.pages):
            self.selected = self.pages[row]
            self.accept()
            return
        self._accept()

    def _accept(self):
        row = self.list.currentRow()
        if row >= 0:
            self.selected = self.pages[row]
            self.accept()
            return
        # No row was ever clicked — fall back to the first listed
        # Page instead of silently doing nothing (the v1.2 bug).
        if self.pages:
            self.selected = self.pages[0]
            self.accept()
            return
        # No list at all: try the pasted link.
        if self._use_manual_link():
            return
        self.manual_error.setText("Pick a Page from the list or paste its link below.")

    def _use_manual_link(self) -> bool:
        """Validate the pasted Page link; on success select + accept."""
        url = self.manual_edit.text().strip()
        page = page_from_url(url) if url else None
        if page is None:
            self.manual_error.setText(
                "That does not look like a Facebook Page link — "
                "paste a facebook.com Page or profile.php?id= link."
            )
            return False
        self.selected = page
        self.accept()
        return True


class ReportDialog(QDialog):
    """Full report log: per-part status, published URLs, errors."""

    def __init__(self, report: list[dict], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Report")
        self.resize(820, 480)
        layout = QVBoxLayout(self)
        # v1.4.6: after a Refresh reboot the report opens clean — say
        # so plainly instead of leaving the owner to guess whether
        # old errors are still lurking in the list.
        crashes = [r for r in report if r.get("status") in CRASH_STATUSES]
        if crashes:
            n = len(crashes)
            status_txt = (
                f"{n} crash/error entr{'y' if n == 1 else 'ies'} — see below"
            )
        else:
            status_txt = "All clear — no crashes ✓"
        self.status_label = QLabel(status_txt)
        layout.addWidget(self.status_label)
        table = QTableWidget(len(report), 6)
        table.setHorizontalHeaderLabels(["Time", "Job", "Part", "Status", "Detail", "URL / Error"])
        for i, row in enumerate(report):
            vals = [
                row.get("time", ""),
                (row.get("job_id") or "")[:8],
                str(row.get("part_no") or ""),
                row.get("status", ""),
                row.get("detail", ""),
                row.get("url") or row.get("error") or "",
            ]
            for j, v in enumerate(vals):
                table.setItem(i, j, QTableWidgetItem(v))
        table.resizeColumnsToContents()
        layout.addWidget(table)


class SettingsDialog(QDialog):
    """Gemini API key + defaults."""

    def __init__(self, state: StateStore, parent=None):
        super().__init__(parent)
        self.state = state
        self.setWindowTitle("Settings")
        self.setMinimumSize(420, 260)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Gemini API key (BYOK — used for titles/hashtags):"))
        self.key_edit = QLineEdit(state.gemini_api_key)
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_edit.setPlaceholderText("Paste your Gemini API key (optional)")
        layout.addWidget(self.key_edit)
        layout.addWidget(QLabel("Default part length (minutes):"))
        self.len_spin = QSpinBox()
        self.len_spin.setRange(MIN_PART_LENGTH_MIN, MAX_PART_LENGTH_MIN)
        self.len_spin.setSingleStep(PART_LENGTH_STEP_MIN)
        self.len_spin.setValue(state.part_length_min)
        layout.addWidget(self.len_spin)
        layout.addWidget(QLabel("Default 9:16 crop position:"))
        self.crop_combo = QComboBox()
        self.crop_combo.addItems(list(CROP_POSITIONS))
        self.crop_combo.setCurrentText(state.crop_position)
        layout.addWidget(self.crop_combo)
        save = QPushButton("Save")
        save.setObjectName("primary")
        save.clicked.connect(self._save)
        layout.addWidget(save)

    def _save(self):
        self.state.gemini_api_key = self.key_edit.text()
        self.state.part_length_min = self.len_spin.value()
        self.state.crop_position = self.crop_combo.currentText()
        self.accept()


# ------------------------------------------------------------------ browser window


class BrowserWindow(QMainWindow):
    """The built-in Facebook browser (login + Page selection)."""

    def __init__(self, state: StateStore, on_pages, parent=None):
        super().__init__(parent)
        self.state = state
        self._on_pages = on_pages
        self.setWindowTitle(f"{APP_NAME} — Facebook")
        self.resize(1000, 700)
        self.browser = FacebookBrowser(WEBENGINE_PROFILE_DIR, self)
        self.browser.pages_found.connect(self._on_pages)
        self.browser.login_checked.connect(self._on_login_checked)
        self.setCentralWidget(self.browser)
        bar = self.addToolBar("Facebook")
        for label, fn in [
            ("◀ Back", self.browser.view.back),
            ("Forward ▶", self.browser.view.forward),
            ("⟳ Reload", self.browser.view.reload),
            ("Facebook home", self.browser.open_facebook),
            ("List my Pages", self.browser.list_pages),
        ]:
            btn = QPushButton(label)
            btn.setObjectName("ghost")
            btn.clicked.connect(fn)
            bar.addWidget(btn)
        self.statusBar().showMessage("Log into Facebook once — the session stays saved.")
        # Child timer (not a bare singleShot): if the window is closed
        # before it fires, the timer dies with it instead of calling
        # check_login() on a deleted browser.
        self._login_timer = QTimer(self)
        self._login_timer.setSingleShot(True)
        self._login_timer.timeout.connect(self.browser.check_login)

    def _on_login_checked(self, logged_in):
        if logged_in is True:
            self.statusBar().showMessage("Facebook: logged in ✓")
        elif logged_in is False:
            self.statusBar().showMessage("Facebook: not logged in — log in here.")
        else:
            self.statusBar().showMessage("Facebook: login state unknown.")

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        self._login_timer.start(1200)

    def closeEvent(self, event):  # noqa: N802
        # Destroy the WebEngine view/page BEFORE its profile (see
        # FacebookBrowser.shutdown) — otherwise the process segfaults
        # at exit.
        self.browser.shutdown()
        super().closeEvent(event)


# ------------------------------------------------------------------ main window


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(1280, 720)
        self.state = StateStore()
        # Real ffmpeg progress for cutting (time-based %); the engine
        # falls back to the plain runner when no cut_runner is given.
        self.engine = JobEngine(self.state, cut_runner=run_ffmpeg_with_progress)
        self.engine.job_changed.connect(self._on_job_changed)
        self.engine.part_changed.connect(self._on_part_changed)
        self.engine.progress_changed.connect(self._on_progress_changed)
        self.engine.overall_changed.connect(self._on_overall_changed)
        self.engine.log_entry.connect(self._on_log_entry)
        self.engine.request_upload.connect(self._on_request_upload)
        # v1.4.15 — one playlist per video (fire-and-forget; the
        # engine never waits for a playlist result).
        self.engine.request_playlist_create.connect(self._on_request_playlist_create)
        self.engine.request_playlist_add.connect(self._on_request_playlist_add)
        self._browser_window: BrowserWindow | None = None
        self._current_job: Job | None = None
        self._video_info: dict | None = None
        self._errors = 0
        self._row_bars: dict[tuple[str, int], QProgressBar] = {}
        # LUT preview grading (v1.4): the ORIGINAL thumbnail image, so
        # switching LUTs re-grades from the ungraded source; _thumb_token
        # guards against stale async grades (switch LUT twice quickly).
        self._thumb_img: QImage | None = None
        self._thumb_token = 0
        # Local preview (v1.4.12): a REAL frame extracted from the
        # downloaded video — the preferred poster source (it shows the
        # actual video, not the YouTube thumbnail). _preview_local_file
        # guards the one-time arming in _maybe_arm_local_preview.
        self._frame_img: QImage | None = None
        self._preview_local_file: str | None = None
        self._build_ui()
        self._refresh_page_pill()
        self._refresh_statusbar()
        # v1.4.3: re-queue jobs whose parts failed to upload (e.g. the
        # "Composer button not found" failures) — retries start at the
        # next whole hour, 1 hour apart; scheduled parts are never
        # re-uploaded. Runs before any new job the owner adds.
        self.engine.set_page(self.state.selected_page)
        restored = self.engine.restore_failed_jobs()
        if restored:
            self.report_box.append(
                f"Restored {len(restored)} job(s) with failed parts — "
                "retrying at the next whole hour."
            )
        log_event("main window shown")

    # ------------------------------------------------------------ UI construction
    def closeEvent(self, event):  # noqa: N802
        log_event("main window closing")
        # Stop the preview player first (hides its video widget and
        # stops playback) before the window is torn down.
        if hasattr(self, "preview"):
            self.preview.stop()
        # Let any in-flight link-info/thumbnail fetch finish first so
        # its thread is never destroyed mid-flight at exit (same abort
        # as the Paste crash — see run_async).
        wait_for_async_runners(timeout_s=5.0)
        # Tear the WebEngine browser down BEFORE the app goes away:
        # its view/page must be destroyed before its profile, or the
        # process segfaults at exit (see FacebookBrowser.shutdown).
        if self._browser_window is not None:
            bw = self._browser_window
            self._browser_window = None
            bw.close()
            bw.deleteLater()
        self.engine.stop()
        super().closeEvent(event)

    def _build_ui(self):
        self.setStyleSheet(QSS)
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(22, 16, 22, 14)
        root.setSpacing(18)

        # ---- top bar
        top = QHBoxLayout()
        logo = QLabel("▶")
        logo.setFixedSize(48, 48)
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        logo.setStyleSheet(
            "background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #2DD4BF, stop:1 #0E7490);"
            "border-radius: 14px; font-size: 22px; font-weight: 800; color: #03211D;"
        )
        top.addWidget(logo)
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        t = QLabel('YT to FB <span style="color:#2DD4BF">Publisher-Faruk</span>')
        t.setObjectName("title")
        title_box.addWidget(t)
        sub = QLabel("YouTube → Facebook • Auto Parts Publisher")
        sub.setObjectName("sub")
        title_box.addWidget(sub)
        top.addLayout(title_box)
        top.addStretch(1)
        for label, fn in [
            ("Facebook Login", self._open_browser),
            ("Report", self._open_report),
            ("Settings", self._open_settings),
        ]:
            b = QPushButton(label)
            b.setObjectName("ghost")
            b.clicked.connect(fn)
            top.addWidget(b)
        self.page_pill = QLabel("● Facebook not connected")
        self.page_pill.setObjectName("ghost")
        self.page_pill.setStyleSheet(
            "background: rgba(45,212,191,0.12); border: 1px solid rgba(45,212,191,0.5);"
            "color: #5EEAD4; border-radius: 18px; padding: 7px 16px; font-size: 13px; font-weight: 600;"
        )
        top.addWidget(self.page_pill)
        root.addLayout(top)

        # ---- two cards
        grid = QHBoxLayout()
        grid.setSpacing(22)
        left = QFrame()
        left.setObjectName("card")
        left.setMinimumWidth(560)
        self._build_left_card(left)
        grid.addWidget(left, 1)
        right = QFrame()
        right.setObjectName("card")
        self._build_right_card(right)
        grid.addWidget(right, 1)
        root.addLayout(grid, 1)

        # ---- status bar
        self.statusbar = QStatusBar()
        self.setStatusBar(self.statusbar)
        self.sb_storage = QLabel()
        self.sb_next = QLabel()
        self.sb_gemini = QLabel()
        self.sb_errors = QLabel()
        self.sb_log = QLabel("Log: app.log")
        self.sb_log.setToolTip(f"Crash + activity log: {crash_log_path()}")
        # 🧹 Clean Storage (v1.4.14): free the cache on demand — the
        # owner watched it sit at 8.2 GB because auto-cleanup only
        # deletes after a confirmed upload. Lives right next to the
        # Storage label so it is always visible.
        self.clean_btn = QPushButton("Clean Storage")
        self.clean_btn.setObjectName("ghost")
        self.clean_btn.setToolTip(
            "Delete cut part files to free space — the original video is kept, "
            "deleted parts are re-cut when the job resumes, Facebook login untouched."
        )
        self.clean_btn.clicked.connect(self._on_clean_storage)
        for w in (self.sb_storage, self.clean_btn, self.sb_next, self.sb_gemini, self.sb_errors, self.sb_log):
            self.statusbar.addPermanentWidget(w)

    def _build_left_card(self, card: QFrame):
        lay = QVBoxLayout(card)
        lay.setContentsMargins(22, 20, 22, 20)
        lay.setSpacing(12)
        lbl = QLabel("YOUTUBE VIDEO LINK")
        lbl.setObjectName("lbl")
        lay.addWidget(lbl)
        link_row = QHBoxLayout()
        self.link_edit = QLineEdit()
        self.link_edit.setPlaceholderText("https://www.youtube.com/watch?v=...")
        self.link_edit.returnPressed.connect(self._on_link_entered)
        self.link_edit.textChanged.connect(self._on_link_text_changed)
        link_row.addWidget(self.link_edit, 1)
        paste = QPushButton("Paste")
        paste.setObjectName("primary")
        paste.clicked.connect(self._on_paste)
        link_row.addWidget(paste)
        # Continue: the explicit step after pasting/typing a link. It
        # validates the link and loads the video info (title, thumbnail,
        # part count), then the rest of the flow is ready. Disabled
        # until a link is present; Paste still auto-reads as before.
        self.continue_btn = QPushButton("Continue")
        self.continue_btn.setObjectName("primary")
        self.continue_btn.setEnabled(False)
        self.continue_btn.clicked.connect(self._on_link_entered)
        link_row.addWidget(self.continue_btn)
        lay.addLayout(link_row)

        # preview row: 9:16 frame (still poster + Play overlay that
        # plays the DOWNLOADED video inside the frame, v1.4.12) +
        # frame selection
        prev = QHBoxLayout()
        prev.setSpacing(16)
        self.preview = PreviewPane(card)
        # Back-compat alias: tests and _on_thumb use window.thumb_label.
        self.thumb_label = self.preview.thumb_label
        self.preview.progress_changed.connect(self._on_preview_progress)
        self.preview.error_occurred.connect(self._on_preview_error)
        prev.addWidget(self.preview)

        frames = QVBoxLayout()
        frames.setSpacing(8)
        ft = QLabel("<b>Preview frame selection</b> — pick which part of the frame shows in 9:16 vertical.")
        ft.setWordWrap(True)
        frames.addWidget(ft)
        frow = QHBoxLayout()
        self.frame_group = QButtonGroup(self)
        self.frame_group.setExclusive(True)
        for pos in CROP_POSITIONS:
            b = QPushButton(pos.capitalize() + (" ✓" if pos == self.state.crop_position else ""))
            b.setObjectName("framebtn")
            b.setCheckable(True)
            b.setChecked(pos == self.state.crop_position)
            b.clicked.connect(lambda _c, p=pos: self._on_crop(p))
            self.frame_group.addButton(b)
            frow.addWidget(b)
        frames.addLayout(frow)
        hint = QLabel("Drag the frame left / right to adjust the crop before cutting.")
        hint.setObjectName("sub")
        frames.addWidget(hint)
        frames.addStretch(1)
        prev.addLayout(frames, 1)
        lay.addLayout(prev)

        # seek row for the preview player: real position / duration from
        # the local player; drag to jump. Disabled until a video plays.
        seek_row = QHBoxLayout()
        seek_row.setSpacing(10)
        self.preview_seek = QSlider(Qt.Orientation.Horizontal)
        self.preview_seek.setRange(0, 0)
        self.preview_seek.setEnabled(False)
        self.preview_seek.valueChanged.connect(self._on_preview_seek)
        seek_row.addWidget(self.preview_seek, 1)
        self.preview_time = QLabel("— / —")
        self.preview_time.setObjectName("sub")
        seek_row.addWidget(self.preview_time)
        lay.addLayout(seek_row)
        self.preview_hint = QLabel(
            "Preview plays after the download — press START AUTO UPLOAD."
        )
        self.preview_hint.setObjectName("sub")
        self.preview_hint.setWordWrap(True)
        lay.addWidget(self.preview_hint)

        self.vtitle = QLabel("Paste a YouTube link to begin")
        self.vtitle.setObjectName("vtitle")
        self.vtitle.setWordWrap(True)
        lay.addWidget(self.vtitle)
        self.vmeta = QLabel("Long video (1–3 hours) • 1080p • High quality")
        self.vmeta.setObjectName("vmeta")
        lay.addWidget(self.vmeta)

        # part-length slider
        sl_lbl = QLabel("PART LENGTH")
        sl_lbl.setObjectName("lbl")
        lay.addWidget(sl_lbl)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(MIN_PART_LENGTH_MIN, MAX_PART_LENGTH_MIN)
        self.slider.setSingleStep(PART_LENGTH_STEP_MIN)
        self.slider.setPageStep(PART_LENGTH_STEP_MIN)
        self.slider.setValue(self.state.part_length_min)
        self.slider.setTickPosition(QSlider.TickPosition.TicksBelow)
        self.slider.setTickInterval(PART_LENGTH_STEP_MIN)
        self.slider.valueChanged.connect(self._on_slider)
        lay.addWidget(self.slider)
        ticks = QHBoxLayout()
        for m in range(MIN_PART_LENGTH_MIN, MAX_PART_LENGTH_MIN + 1, PART_LENGTH_STEP_MIN):
            lab = QLabel(f"{m} min")
            lab.setObjectName("sub")
            ticks.addWidget(lab)
        lay.addLayout(ticks)
        self.bignum = QLabel("— parts")
        self.bignum.setObjectName("bignum")
        lay.addWidget(self.bignum)

        # video speed (v1.4): 1x–5x, steps 1, 1.5, 2, 2.5, 3, 4, 5.
        # Speed changes how fast the video plays only — part count and
        # the 1-hour-apart schedule stay the same.
        sp_lbl = QLabel("VIDEO SPEED")
        sp_lbl.setObjectName("lbl")
        lay.addWidget(sp_lbl)
        speed_row = QHBoxLayout()
        self.speed_slider = QSlider(Qt.Orientation.Horizontal)
        self.speed_slider.setRange(0, len(SPEED_STEPS) - 1)
        self.speed_slider.setSingleStep(1)
        self.speed_slider.setPageStep(1)
        self.speed_slider.setTickPosition(QSlider.TickPosition.TicksBelow)
        self.speed_slider.setTickInterval(1)
        self.speed_slider.setValue(self._speed_index(self.state.speed))
        self.speed_slider.valueChanged.connect(self._on_speed)
        speed_row.addWidget(self.speed_slider, 1)
        self.speed_label = QLabel(speed_label(self.state.speed))
        self.speed_label.setObjectName("sub")
        self.speed_label.setMinimumWidth(110)
        speed_row.addWidget(self.speed_label)
        lay.addLayout(speed_row)

        # colour grading (v1.4): LUT presets + a custom .cube file.
        # Picking a LUT grades the preview thumbnail live (see
        # _refresh_preview_thumb) so the owner sees the look before
        # cutting — nothing is cut or uploaded until START.
        lut_lbl = QLabel("COLOUR GRADING (LUT)")
        lut_lbl.setObjectName("lbl")
        lay.addWidget(lut_lbl)
        self.lut_combo = QComboBox()
        self.lut_combo.addItems(list(list_lut_presets()) + ["Choose .cube file…"])
        self.lut_hint = QLabel("No grading — video keeps its original colours.")
        self.lut_hint.setObjectName("sub")
        self.lut_hint.setWordWrap(True)
        self._sync_lut_combo()
        self.lut_combo.currentTextChanged.connect(self._on_lut_changed)
        lay.addWidget(self.lut_combo)
        lay.addWidget(self.lut_hint)

        self.tags_row = QHBoxLayout()
        lay.addLayout(self.tags_row)
        lay.addStretch(1)

    def _build_right_card(self, card: QFrame):
        lay = QVBoxLayout(card)
        lay.setContentsMargins(22, 20, 22, 20)
        lay.setSpacing(12)
        lbl = QLabel("UPLOAD QUEUE — 1 PART / HOUR")
        lbl.setObjectName("lbl")
        lay.addWidget(lbl)
        # Overall progress: which phase the job is in and how far along.
        overall_row = QHBoxLayout()
        overall_lbl = QLabel("OVERALL")
        overall_lbl.setObjectName("lbl")
        overall_row.addWidget(overall_lbl)
        self.overall_bar = QProgressBar()
        self.overall_bar.setObjectName("overallbar")
        self.overall_bar.setRange(0, 100)
        self.overall_bar.setValue(0)
        self.overall_bar.setFormat("Idle — paste a link to begin")
        overall_row.addWidget(self.overall_bar, 1)
        lay.addLayout(overall_row)
        self.queue_list = QListWidget()
        lay.addWidget(self.queue_list, 1)
        start = QPushButton("▶   START AUTO UPLOAD")
        start.setObjectName("bigstart")
        start.clicked.connect(self._on_start)
        lay.addWidget(start)
        sched_all = QPushButton("▦   SCHEDULE ALL READY PARTS")
        sched_all.setObjectName("schedall")
        sched_all.clicked.connect(self._on_schedule_all)
        lay.addWidget(sched_all)
        # ⏱ UPLOAD NOW (v1.4.8): every ready part uploads serially,
        # one after another, RIGHT NOW — no 1-hour gaps. The owner
        # asked for this after Parts 1 & 2 sat waiting for their
        # 07:00/08:00 slots.
        upload_now = QPushButton("⏱   UPLOAD NOW — ALL PARTS, ONE AFTER ANOTHER")
        upload_now.setObjectName("uploadnow")
        upload_now.clicked.connect(self._on_upload_now)
        lay.addWidget(upload_now)
        # ↻ REFRESH (v1.4.6): reboot the whole app when the work
        # process hangs — the owner presses this instead of
        # restarting by hand. Facebook stays logged in (the profile
        # is never touched) and scheduled parts survive the reboot.
        refresh = QPushButton("↻   REFRESH")
        refresh.setObjectName("refresh")
        refresh.clicked.connect(self._on_refresh)
        lay.addWidget(refresh)
        self.report_box = QTextEdit()
        self.report_box.setObjectName("report")
        self.report_box.setReadOnly(True)
        self.report_box.setMaximumHeight(110)
        self.report_box.setText(
            "REPORT: ready — paste a link to begin.\n"
            f"Log file (crashes + activity): {crash_log_path()}"
        )
        lay.addWidget(self.report_box)

    # ------------------------------------------------------------ helpers
    def _refresh_page_pill(self):
        page = self.state.selected_page
        if page:
            self.page_pill.setText(f"● {page['name']} connected")
        else:
            self.page_pill.setText("● Facebook Page not selected")

    def _refresh_statusbar(self):
        total = 0
        try:
            for p in CACHE_DIR.rglob("*"):
                if p.is_file():
                    total += p.stat().st_size
        except OSError:
            pass
        self.sb_storage.setText(f"Storage: {total / 1e9:.1f} GB • Auto-cleanup ON")
        nxt = None
        if self._current_job:
            for part in self._current_job.parts:
                if part.status in ("cut", "pending"):
                    nxt = part
                    break
        if nxt is not None:
            try:
                when = datetime.fromisoformat(nxt.scheduled_at).strftime("%H:%M")
                self.sb_next.setText(f"Next upload: Part {nxt.no} at {when}")
            except ValueError:
                self.sb_next.setText("Next upload: —")
        else:
            self.sb_next.setText("Next upload: —")
        key = "connected" if self.state.gemini_api_key else "no key — fallback titles"
        self.sb_gemini.setText(f"Gemini: {key}")
        self.sb_errors.setText(f"Errors: {self._errors}")

    def _set_tags(self, tags: list[str]):
        while self.tags_row.count():
            item = self.tags_row.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for t in tags[:6]:
            chip = QLabel(t)
            chip.setObjectName("chip")
            self.tags_row.addWidget(chip)
        self.tags_row.addStretch(1)

    # ------------------------------------------------------------ link / slider
    def _on_link_text_changed(self):
        has_link = bool(self.link_edit.text().strip())
        self.continue_btn.setEnabled(has_link)

    def _on_paste(self):
        log_event("paste clicked")
        text = QApplication.clipboard().text().strip()
        if text:
            self.link_edit.setText(text)
        self._on_link_entered()

    def _on_link_entered(self):
        url = self.link_edit.text().strip()
        if not url:
            return
        if not YOUTUBE_RE.match(url):
            QMessageBox.warning(self, APP_NAME, "That does not look like a YouTube link.")
            return
        log_event(f"continue/link entered: {url}")
        self.continue_btn.setEnabled(False)
        self.vtitle.setText("Reading video info…")
        from downloader import extract_info

        run_async(lambda: extract_info(url), self._on_link_info)

    def _on_link_info(self, info, error):
        self.continue_btn.setEnabled(bool(self.link_edit.text().strip()))
        if error or not info:
            log_event(f"link info FAILED: {error}")
            self.vtitle.setText("Could not read that link — check the URL and try again.")
            return
        log_event(
            f"link info OK: {info.get('title', '')} "
            f"({format_duration(info.get('duration', 0))})"
        )
        self._video_info = info
        self.vtitle.setText(info.get("title", ""))
        self.vmeta.setText(
            f"{format_duration(info.get('duration', 0))} • 1080p • High quality"
        )
        # Arm the preview player: the Play button plays the DOWNLOADED
        # video inside the 9:16 frame (local playback, v1.4.12 — the
        # old YouTube embed could not play H.264 at all). Play stays
        # disabled until the download lands; _maybe_arm_local_preview
        # enables it from the job_changed signal.
        vid = info.get("id") or info.get("video_id") or extract_video_id(
            info.get("webpage_url") or self.link_edit.text().strip()
        )
        self.preview.set_video(vid, info.get("duration", 0))
        self.preview_hint.setText(
            "Preview plays after the download — press START AUTO UPLOAD."
        )
        thumb = info.get("thumbnail", "")
        if thumb:
            run_async(lambda: self._fetch_thumb(thumb), self._on_thumb)
        self._on_slider()

    def _fetch_thumb(self, url: str):
        """Download the thumbnail and decode it — in a worker thread.

        Returns a QImage, NOT a QPixmap: QPixmap is GUI-thread-only and
        creating one off the GUI thread is undefined behaviour (it can
        crash). QImage is thread-safe; the GUI thread converts it.
        """
        import requests

        resp = requests.get(url, timeout=20)
        resp.raise_for_status()
        img = QImage()
        img.loadFromData(resp.content)
        return img

    def _on_thumb(self, img, error):
        if error:
            log_event(f"thumbnail fetch FAILED: {error}")
            return
        # Keep the ORIGINAL: LUT grading always re-grades from it, so
        # switching LUTs never stacks grades on grades.
        self._thumb_img = img
        self._refresh_preview_thumb()

    def _on_slider(self):
        mins = self.slider.value()
        self.state.part_length_min = mins
        if self._video_info:
            n = part_count(self._video_info.get("duration", 0), mins * 60)
            dur = format_duration(self._video_info.get("duration", 0))
            self.bignum.setText(f"{n} parts  •  {dur} ÷ {mins} min")
        else:
            self.bignum.setText(f"{mins} min / part — paste a link to count parts")

    # ------------------------------------------------------------ speed / LUT (v1.4)
    @staticmethod
    def _speed_index(speed: float) -> int:
        """Slider position (0..6) for a speed value."""
        return min(range(len(SPEED_STEPS)), key=lambda i: abs(SPEED_STEPS[i] - speed))

    def _on_speed(self):
        speed = SPEED_STEPS[self.speed_slider.value()]
        self.state.speed = speed
        self.speed_label.setText(speed_label(speed))

    def _lut_combo_text(self) -> str:
        """The combo's current text, without the 'Custom: ' prefix."""
        text = self.lut_combo.currentText()
        if text.startswith("Custom: "):
            return CUSTOM_LUT
        return text

    def _sync_lut_combo(self) -> None:
        """Select the combo entry matching the stored LUT choice.

        A stored custom .cube gets its own "Custom: <basename>" entry
        (inserted before "Choose .cube file…"); presets select by name.
        """
        self.lut_combo.blockSignals(True)
        try:
            # Drop any stale custom entry first.
            for i in range(self.lut_combo.count()):
                if self.lut_combo.itemText(i).startswith("Custom: "):
                    self.lut_combo.removeItem(i)
                    break
            if self.state.lut == CUSTOM_LUT and self.state.lut_custom_path:
                name = Path(self.state.lut_custom_path).stem or "custom"
                idx = self.lut_combo.count() - 1  # before "Choose .cube file…"
                self.lut_combo.insertItem(idx, f"Custom: {name}")
                self.lut_combo.setCurrentIndex(idx)
            elif self.state.lut in LUT_PRESETS:
                self.lut_combo.setCurrentText(self.state.lut)
            else:
                self.lut_combo.setCurrentText("None")
        finally:
            self.lut_combo.blockSignals(False)
        self._update_lut_hint()

    def _update_lut_hint(self) -> None:
        lut_path = resolve_lut(self.state.lut, self.state.lut_custom_path)
        if lut_path is None:
            self.lut_hint.setText("No grading — video keeps its original colours.")
        elif self.state.lut == CUSTOM_LUT:
            self.lut_hint.setText(f"Custom LUT: {Path(self.state.lut_custom_path).name}")
        else:
            self.lut_hint.setText(
                f"{self.state.lut} grade — preview shows the graded look."
            )

    def _on_lut_changed(self, text: str):
        if text == "Choose .cube file…":
            path, _ = QFileDialog.getOpenFileName(
                self, "Choose a .cube LUT", "", "LUT files (*.cube)"
            )
            if not path:
                # Cancelled — back to the previous choice, no change.
                self._sync_lut_combo()
                return
            if not validate_cube_file(path):
                QMessageBox.warning(
                    self, APP_NAME,
                    "That file is not a valid .cube LUT.\n"
                    "Pick a real .cube file (LUT_3D_SIZE + colour data).",
                )
                self._sync_lut_combo()
                return
            self.state.lut = CUSTOM_LUT
            self.state.lut_custom_path = path
            self._sync_lut_combo()
            log_event(f"LUT selected: custom {Path(path).name}")
        else:
            self.state.lut = self._lut_combo_text()
            if self.state.lut != CUSTOM_LUT:
                self.state.lut_custom_path = ""
            log_event(f"LUT selected: {self.state.lut}")
        self._update_lut_hint()
        self._refresh_preview_thumb()

    def _poster_img(self) -> QImage | None:
        """Current poster source: the real extracted frame first (v1.4.12),
        else the YouTube thumbnail. Both are ungraded originals, so LUT
        grading always re-grades from a clean source."""
        if self._frame_img is not None and not self._frame_img.isNull():
            return self._frame_img
        return self._thumb_img

    def _refresh_preview_thumb(self) -> None:
        """Show the (possibly LUT-graded) thumbnail in the preview pane.

        No poster yet -> nothing to do; the poster is (re)graded
        when it arrives in _on_thumb / _on_preview_frame. With no LUT
        the original is shown; with a LUT the poster is graded with
        ffmpeg (the exact same lut3d the cut uses — WYSIWYG) off the
        GUI thread.
        """
        img = self._poster_img()
        if img is None or img.isNull():
            return
        lut_path = resolve_lut(self.state.lut, self.state.lut_custom_path)
        if lut_path is None:
            self.preview.set_thumbnail(img)
            self.preview.set_lut_badge(None)
            return
        # Grade a PNG copy of the thumbnail off the GUI thread. The
        # token drops stale results (LUT switched twice quickly).
        self._thumb_token += 1
        token = self._thumb_token
        src = CACHE_DIR / "preview_thumb.png"
        graded = CACHE_DIR / "preview_thumb_graded.png"
        try:
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            img.save(str(src), "PNG")
        except Exception as exc:  # noqa: BLE001 - fall back to ungraded
            log_event(f"LUT preview save FAILED: {exc}")
            self.preview.set_thumbnail(img)
            return
        label = (
            self.state.lut
            if self.state.lut != CUSTOM_LUT
            else Path(self.state.lut_custom_path).stem
        )
        self.preview.set_lut_badge(label)
        run_async(
            lambda: self._grade_thumb_file(str(src), str(lut_path), str(graded)),
            lambda result, error: self._on_graded_thumb(result, error, token),
        )

    @staticmethod
    def _grade_thumb_file(src: str, lut_path: str, out: str):
        """Worker-thread step: grade the PNG, return it as a QImage.

        Returns None when grading fails (caller falls back to the
        original thumbnail). QImage is thread-safe; only QPixmap is
        GUI-thread-only, and that conversion happens in the callback.
        """
        if not grade_thumbnail(src, lut_path, out):
            return None
        img = QImage()
        if not img.load(out):
            return None
        return img

    def _on_graded_thumb(self, img, error, token: int):
        if token != self._thumb_token:
            return  # stale — a newer LUT was picked meanwhile
        if error or img is None or img.isNull():
            log_event(f"LUT preview grade FAILED: {error}")
            poster = self._poster_img()
            if poster is not None:
                self.preview.set_thumbnail(poster)
            self.preview_hint.setText(
                "LUT preview failed — the video will still be graded at cut time."
            )
            return
        self.preview.set_thumbnail(img)

    def _on_crop(self, pos: str):
        self.state.crop_position = pos
        for b in self.frame_group.buttons():
            b.setText(b.text().replace(" ✓", "") + (" ✓" if b.isChecked() else ""))
        # Reposition the playing preview video live (no reload).
        self.preview.set_crop(pos)

    # ------------------------------------------------------------ preview player
    def _on_preview_progress(self, current: float, duration: float):
        """Live seek position from the embedded player (real, polled)."""
        self.preview_seek.blockSignals(True)
        self.preview_seek.setRange(0, max(1, int(duration)))
        self.preview_seek.setValue(int(current))
        self.preview_seek.setEnabled(duration > 0)
        self.preview_seek.blockSignals(False)
        self.preview_time.setText(
            f"{format_time(current)} / {format_time(duration)}"
        )

    def _on_preview_error(self, message: str):
        log_event(f"preview error: {message}")
        self.preview_hint.setText(message)
        self.report_box.append(message)

    def _on_preview_seek(self, value: int):
        # Only jump when the user drags the slider — not on poll updates
        # (those are applied with signals blocked, so this never fires).
        if self.preview_seek.isSliderDown():
            self.preview.seek(float(value))

    def _maybe_arm_local_preview(self, job) -> None:
        """Arm the local preview once the video is downloaded (v1.4.12).

        Hands the downloaded file to the pane (Play can now play it
        in-pane) and extracts a real frame for the poster. Runs once
        per file — _preview_local_file guards it, so every job_changed
        tick doesn't redo the work. A restored job whose file is
        already on disk arms the same way when its job runs.
        """
        src = getattr(job, "source_file", "") or ""
        if not src or src == self._preview_local_file:
            return
        if not Path(src).is_file():
            return
        if self._current_job is None or job.id != self._current_job.id:
            return
        self._preview_local_file = src
        self.preview.set_local_file(src)
        self.preview_hint.setText("Press ▶ on the preview to watch the video in 9:16.")
        out = str(CACHE_DIR / "preview_frame.png")
        run_async(
            lambda: self._extract_preview_frame(src, out),
            lambda result, error: self._on_preview_frame(result, error),
        )

    @staticmethod
    def _extract_preview_frame(src: str, out: str):
        """Worker-thread step: extract one frame, return it as a QImage.

        Tries 10 s first (past any black intro frame); a video shorter
        than that falls back to 1 s. Returns None when ffmpeg fails
        both times — the thumbnail poster stays. QImage is
        thread-safe; only QPixmap is GUI-thread-only, and that
        conversion happens in the callback.
        """
        try:
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
        except Exception:  # noqa: BLE001 - extraction will fail below
            pass
        if extract_frame(src, 10.0, out) or extract_frame(src, 1.0, out):
            img = QImage()
            if img.load(out):
                return img
        return None

    def _on_preview_frame(self, img, error):
        if error or img is None or img.isNull():
            log_event(f"preview frame extract FAILED: {error}")
            return  # thumbnail poster stays
        self._frame_img = img
        self._refresh_preview_thumb()

    # ------------------------------------------------------------ start / engine
    def _on_start(self):
        url = self.link_edit.text().strip()
        if not url or not YOUTUBE_RE.match(url):
            QMessageBox.warning(self, APP_NAME, "Paste a YouTube link first.")
            return
        log_event(f"start clicked: {url}")
        if not self.state.selected_page:
            QMessageBox.information(
                self, APP_NAME,
                "Pick your Facebook Page first — the Facebook window will open.\n"
                "Log in once, click 'List my Pages', and select one Page.",
            )
            self._open_browser()
            return
        if not self._video_info or self._video_info.get("webpage_url", "") not in url:
            # Info not loaded yet — still start; the engine downloads anyway.
            pass
        # v1.4.6 — duplicate-link guard: this link is already being
        # worked on. Say so and show the running job instead of
        # starting a second job for the same video.
        existing = self.engine.find_active_job(url)
        if existing is not None:
            self._current_job = existing
            self._rebuild_queue()
            self.report_box.append("This link is already downloading.")
            self._maybe_arm_local_preview(existing)
            self._refresh_statusbar()
            return
        lut_path = resolve_lut(self.state.lut, self.state.lut_custom_path)
        job = self.engine.add_job(
            url,
            self.slider.value() * 60,
            self.state.crop_position,
            speed=self.state.speed,
            lut_path=str(lut_path) if lut_path else "",
        )
        self._current_job = job
        self._rebuild_queue()
        self.report_box.append(f"Job {job.id[:8]} started — downloading…")
        self._refresh_statusbar()

    def _on_schedule_all(self):
        """ONE button: schedule every ready (cut) part together, 1h apart.

        v1.4.5 — the owner asked for this after the v1.4.2/1.4.3
        failures: as many parts as are ready, schedule them ALL at
        once instead of per-part handling. Failed parts with their
        file still on disk get retry slots too (same attempt bound as
        the v1.4.3 retry). Parts that already have a future slot are
        left alone — pressing twice never moves a slot.
        """
        if not self.state.selected_page:
            QMessageBox.information(
                self, APP_NAME,
                "Pick your Facebook Page first — the Facebook window will open.\n"
                "Log in once, click 'List my Pages', and select one Page.",
            )
            self._open_browser()
            return
        log_event("schedule-all clicked")
        self.engine.set_page(self.state.selected_page)
        # A job restored earlier without a Page (restore skips those)
        # may still be sitting in state — pick it up before scheduling.
        self.engine.restore_failed_jobs()
        scheduled = self.engine.schedule_all_ready()
        if not scheduled:
            ready = any(
                p.status in ("cut", "failed")
                for job in self.engine.jobs
                for p in job.parts
            )
            if ready:
                self.report_box.append(
                    "Ready parts already have their slots — nothing to reschedule."
                )
            else:
                self.report_box.append(
                    "No ready parts to schedule — cut some parts first."
                )
            return
        self._rebuild_queue()
        self._refresh_statusbar()

    def _on_upload_now(self):
        """⏱ UPLOAD NOW (v1.4.8): every ready part uploads serially,
        one after another, RIGHT NOW — no 1-hour gaps.

        The owner asked for this after Parts 1 & 2 sat waiting for
        their 07:00/08:00 slots: pressing this moves every ready
        part's slot to now (a past slot means "upload immediately")
        and the engine — strictly sequential, one part at a time —
        uploads them in order. Parts already uploaded are never
        touched; failed parts with an attempt left retry now.
        """
        if not self.state.selected_page:
            QMessageBox.information(
                self, APP_NAME,
                "Pick your Facebook Page first — the Facebook window will open.\n"
                "Log in once, click 'List my Pages', and select one Page.",
            )
            self._open_browser()
            return
        log_event("upload-now clicked")
        self.engine.set_page(self.state.selected_page)
        # A job restored earlier without a Page (restore skips those)
        # may still be sitting in state — pick it up before uploading.
        self.engine.restore_failed_jobs()
        moved = self.engine.upload_now_ready()
        if not moved:
            ready = any(
                p.status in ("cut", "failed")
                for job in self.engine.jobs
                for p in job.parts
            )
            if ready:
                self.report_box.append(
                    "Nothing to upload now — ready parts are already uploading."
                )
            else:
                self.report_box.append(
                    "No ready parts to upload — cut some parts first."
                )
            return
        self.report_box.append(
            f"Upload Now: {len(moved)} part(s) uploading one after another, right now."
        )
        self._rebuild_queue()
        self._refresh_statusbar()

    def _on_clean_storage(self):
        """🧹 Clean Storage (v1.4.14): delete cut part files to free space.

        Auto-cleanup only deletes after a confirmed upload, so the
        cache sat at 8.2 GB with nothing succeeding yet. This deletes
        cut part .mp4 + thumb files on demand — never a part that is
        cutting or uploading right now, never the downloaded original,
        never anything outside PARTS_DIR, never the Facebook login.
        Deleted parts are simply re-cut from the original when the job
        resumes (the cutter skips only parts whose file is on disk).
        """
        parts = [p for job in getattr(self.engine, "jobs", []) for p in job.parts]
        cleanable, skipped = collect_cleanable_part_files(parts, PARTS_DIR)
        if not cleanable:
            self.report_box.append(
                "Clean Storage: nothing to clean — no cut part files on disk."
            )
            return
        total = sum(size for _p, size in cleanable)
        skipped_note = (
            f"\n\n{skipped} file(s) skipped — part(s) cutting or uploading right now."
            if skipped
            else ""
        )
        answer = QMessageBox.question(
            self,
            "Clean Storage",
            f"Delete {len(cleanable)} part file(s) ({format_bytes(total)})?"
            "\n\nThe original video is kept. Deleted parts will be re-cut "
            "when the job resumes. Your Facebook login is not touched."
            f"{skipped_note}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        sizes = dict(cleanable)
        deleted, errors = delete_files([p for p, _s in cleanable])
        freed = sum(sizes.get(p, 0) for p in deleted)
        self.report_box.append(
            f"Cleaned storage: freed {format_bytes(freed)} ({len(deleted)} part files)."
        )
        if errors:
            self.report_box.append(
                "Clean Storage: could not delete "
                + ", ".join(str(p) for p, _e in errors)
                + " — file(s) may be in use."
            )
        self._refresh_statusbar()

    def _on_refresh(self):
        """↻ REFRESH (v1.4.6): reboot the whole app, keep Facebook logged in.

        The owner presses this when the work process hangs (stuck at
        "downloading..." etc.) instead of restarting by hand. Steps:
        1. Stop ALL work (engine thread + in-flight link fetches).
        2. Tear the browser window down so the WebEngine profile lock
           is released — WITHOUT touching the profile folder itself:
           the Facebook login lives there and the relaunched app
           picks it up as-is, no re-login needed.
        3. Clear stale crash/error entries from the report and persist
           state, so scheduled and ready parts survive the reboot.
        4. Rotate the crash log (archive app.log, start fresh) so the
           Report view opens clean — "All clear — no crashes".
        5. Spawn a detached new instance (it waits for this process
           to exit, so no two instances fight over state/profile),
           then quit this one cleanly. A deliberate Refresh shutdown
           is a clean stop, never logged as a crash. If the relaunch
           itself fails, stay open and say so instead of quitting
           with no replacement running.
        """
        log_event("refresh clicked — rebooting app (clean stop, login kept)")
        self.report_box.append(
            "Refreshing — restarting the app, Facebook stays logged in…"
        )
        self.engine.stop()
        wait_for_async_runners(timeout_s=5.0)
        if hasattr(self, "preview"):
            self.preview.stop()
        if self._browser_window is not None:
            bw = self._browser_window
            self._browser_window = None
            bw.close()
            bw.deleteLater()
        self.state.clear_crash_entries()
        self.state.save()
        rotate_crash_log()
        log_event("refresh: state saved, crash report cleared — relaunching")
        try:
            spawn_restart_instance()
        except Exception as exc:  # noqa: BLE001 - must not strand the user
            log_event(f"refresh FAILED to relaunch: {exc}")
            QMessageBox.warning(
                self, APP_NAME,
                f"Could not restart the app: {exc}\n"
                "Please close and reopen it manually.",
            )
            return
        QApplication.quit()

    @staticmethod
    def _part_progress_display(part) -> tuple[int, str]:
        """(bar value 0-100, bar text) for one part's stage + progress."""
        pct = max(0, min(100, int(getattr(part, "progress", 0) or 0)))
        stage = getattr(part, "stage", "") or ""
        status = part.status
        if status == "scheduled":
            return 100, "Scheduled ✓"
        if status == "failed":
            return pct, f"Failed — {part.error or ''}"[:40] if part.error else "Failed"
        if stage == "upload":
            return pct, f"Uploading {pct}%"
        if stage == "cut":
            return pct, f"Cutting {pct}%"
        if stage == "download":
            return pct, f"Downloading {pct}%"
        if status == "cut":
            return 100, "Cut ✓ — waiting for slot"
        if status == "cutting":
            return pct, f"Cutting {pct}%"
        if status == "uploading":
            return pct, f"Uploading {pct}%"
        return 0, "Queued"

    def _rebuild_queue(self):
        self.queue_list.clear()
        self._row_bars.clear()
        job = self._current_job
        if not job:
            return
        shown = job.parts[:5]
        for part in shown:
            item = QListWidgetItem()
            row = QWidget()
            h = QHBoxLayout(row)
            h.setContentsMargins(2, 6, 2, 6)
            play = QPushButton("▶")
            play.setObjectName("playbtn")
            play.setFixedSize(32, 32)
            play.clicked.connect(lambda _c, p=part: self._play_part(p))
            h.addWidget(play)
            h.addWidget(QLabel(str(part.no)))
            mid = QVBoxLayout()
            mid.setSpacing(2)
            mid.setContentsMargins(0, 0, 0, 0)
            title = QLabel(part.title or f"Part {part.no}")
            title.setWordWrap(True)
            mid.addWidget(title)
            value, text = self._part_progress_display(part)
            bar = QProgressBar()
            bar.setRange(0, 100)
            bar.setValue(value)
            bar.setFormat(text)
            mid.addWidget(bar)
            self._row_bars[(job.id, part.no)] = bar
            h.addLayout(mid, 1)
            try:
                when = datetime.fromisoformat(part.scheduled_at).strftime("%H:%M")
            except ValueError:
                when = ""
            h.addWidget(QLabel(when))
            badge = QLabel(part.status.capitalize())
            badge.setStyleSheet(
                "background: rgba(45,212,191,0.15); color: #5EEAD4;"
                "border-radius: 12px; padding: 4px 10px; font-size: 12px;"
                if part.status in ("scheduled", "cut") else
                "background: rgba(255,255,255,0.08); color: #A7D8CF;"
                "border-radius: 12px; padding: 4px 10px; font-size: 12px;"
            )
            h.addWidget(badge)
            row.setLayout(h)
            # The row is now two lines tall (title + progress bar), so
            # the item needs an explicit size hint — otherwise the list
            # keeps the default one-line height and the bar overlaps
            # the title (the v1.1 screenshot showed exactly that).
            item.setSizeHint(row.sizeHint())
            self.queue_list.addItem(item)
            self.queue_list.setItemWidget(item, row)
        if len(job.parts) > 5:
            item = QListWidgetItem(f"{len(job.parts) - 5} more parts queued")
            self.queue_list.addItem(item)

    def _play_part(self, part):
        if part.file and Path(part.file).exists():
            dlg = ClipPlayerDialog(part.file, part.title, self)
            dlg.exec()
        else:
            QMessageBox.information(self, APP_NAME, "This part has not been cut yet.")

    # ------------------------------------------------------------ engine slots
    @Slot(object)
    def _on_job_changed(self, job):
        if self._current_job is None or job.id == self._current_job.id:
            self._current_job = job
        self._rebuild_queue()
        self._refresh_statusbar()
        self._maybe_arm_local_preview(job)

    @Slot(str, int)
    def _on_part_changed(self, job_id, part_no):
        self._rebuild_queue()

    @Slot(str, object, str, int)
    def _on_progress_changed(self, job_id, part_no, stage, pct):
        """Live per-part progress: update the row's bar in place.

        No list rebuild here — rebuilding on every progress tick would
        flicker and churn. The bar is looked up from _row_bars; if the
        part is not among the 5 shown rows, the value still lives on
        the Part and appears on the next rebuild.
        """
        job = self._current_job
        if job is None or job.id != job_id:
            return
        bar = self._row_bars.get((job_id, part_no))
        if bar is None:
            return
        part = next((p for p in job.parts if p.no == part_no), None)
        if part is None:
            return
        value, text = self._part_progress_display(part)
        bar.setValue(value)
        bar.setFormat(text)

    @Slot(str, int, str)
    def _on_overall_changed(self, job_id, pct, label):
        job = self._current_job
        if job is None or job.id != job_id:
            return
        self.overall_bar.setValue(max(0, min(100, int(pct))))
        self.overall_bar.setFormat(label)

    @Slot(str, object, str, str, object, object)
    def _on_log_entry(self, job_id, part_no, status, detail, url, error):
        if error:
            self._errors += 1
        line = f"[{status}] {detail}"
        if url:
            line += f" — {url}"
        if error:
            line += f" — ERROR: {error}"
        self.report_box.append(line)
        self._refresh_statusbar()

    def _on_upload_step(self, step, detail):
        """Browser upload step: report log + real upload progress."""
        self.report_box.append(f"[{step}] {detail}")
        log_event(f"upload step: {step} — {detail}")
        self.engine.note_upload_step(step, detail)

    @Slot(object, object)
    def _on_request_upload(self, page, part):
        try:
            browser = self._ensure_browser()
            browser.browser.upload_part(page, part)
        except Exception as exc:  # noqa: BLE001 — a crash here must not
            # silently stall the worker for 20 minutes (v1.4.12): report
            # the failure to the engine at once so the part fails fast
            # with an honest error instead.
            log_event(f"upload request failed: {exc}")
            self.engine.deliver_upload_result(False, f"upload could not start: {exc}")

    def _on_playlist_step(self, step, detail):
        """Browser playlist step: report log only (no progress mapping)."""
        self.report_box.append(f"[{step}] {detail}")
        log_event(f"playlist step: {step} — {detail}")

    @Slot(object, object)
    def _on_request_playlist_create(self, page, payload):
        # Fail-soft (v1.4.15): a playlist failure is delivered to the
        # engine as "not created" — it never raises out of this slot
        # and never touches the upload running alongside it.
        try:
            browser = self._ensure_browser()
            browser.browser.create_playlist(
                page, payload.get("job_id", ""), payload.get("title", "")
            )
        except Exception as exc:  # noqa: BLE001
            log_event(f"playlist create request failed: {exc}")
            self.engine.deliver_playlist_create(payload.get("job_id", ""), None, None)

    @Slot(object, object)
    def _on_request_playlist_add(self, page, payload):
        try:
            browser = self._ensure_browser()
            browser.browser.add_video_to_playlist(
                page,
                payload.get("job_id", ""),
                payload.get("playlist_id", ""),
                payload.get("part_no", 0),
                payload.get("title", ""),
                video_url=payload.get("url"),
                playlist_url=payload.get("playlist_url"),
                playlist_title=payload.get("playlist_title"),
            )
        except Exception as exc:  # noqa: BLE001
            log_event(f"playlist add request failed: {exc}")
            self.engine.deliver_playlist_add(
                payload.get("job_id", ""), payload.get("part_no", 0), False
            )

    # ------------------------------------------------------------ browser / dialogs
    def _ensure_browser(self):
        bw = self._browser_window
        if bw is not None:
            browser = getattr(bw, "browser", None)
            # v1.4.13: the Facebook window can be closed while uploads
            # run — its closeEvent shuts the WebEngine view/page down
            # (FacebookBrowser.shutdown sets view/page to None). The old
            # code kept the dead window, so every upload_part crashed on
            # self.page == None before emitting any step and the worker
            # reported each crash as a 20-minute "upload stalled"
            # (owner's log 2026-12-01: Parts 1, 2, 3, one crash each).
            # Recreate a fresh browser instead; the Facebook session
            # lives in the persistent profile dir, so the login survives.
            if browser is None or getattr(browser, "_shutdown", False):
                try:
                    bw.deleteLater()
                except Exception:
                    pass
                bw = None
                self._browser_window = None
                # v1.4.15: any playlist op running in the dead window
                # will never answer — clear the engine's in-flight
                # flag so the next published part retries the creation
                # instead of waiting forever.
                try:
                    self.engine.reset_playlist_state()
                except Exception:
                    pass
        if bw is None:
            self._browser_window = BrowserWindow(self.state, self._on_pages_found, self)
            self.engine.set_page(self.state.selected_page)
            self._browser_window.browser.upload_finished.connect(
                self.engine.deliver_upload_result
            )
            self._browser_window.browser.upload_step.connect(
                lambda step, detail: self._on_upload_step(step, detail)
            )
            # v1.4.15 — playlist outcomes are advisory only.
            self._browser_window.browser.playlist_create_finished.connect(
                self.engine.deliver_playlist_create
            )
            self._browser_window.browser.playlist_add_finished.connect(
                self.engine.deliver_playlist_add
            )
            self._browser_window.browser.playlist_step.connect(
                lambda step, detail: self._on_playlist_step(step, detail)
            )
        return self._browser_window

    def _open_browser(self):
        win = self._ensure_browser()
        win.show()
        win.raise_()
        win.browser.open_facebook()

    def _on_pages_found(self, pages):
        # Always open the picker — even with an empty list the owner
        # can paste the Page link manually (v1.3). The old code showed
        # a "No Pages found" box and never opened the picker at all.
        if pages:
            self.report_box.append(f"Found {len(pages)} Page(s) — pick one.")
            log_event(f"pages found: {len(pages)}")
        else:
            self.report_box.append(
                "No Pages found automatically — paste your Page link in the picker."
            )
            log_event("pages found: 0")
        dlg = PagePickerDialog(pages, self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.selected:
            p = dlg.selected
            self.state.select_page(p["id"], p["name"], p["url"])
            self.engine.set_page(self.state.selected_page)
            self._refresh_page_pill()
            self.report_box.append(f"Page selected: {p['name']} — all uploads go here.")

    def _open_report(self):
        dlg = ReportDialog(self.state.data.get("report", []), self)
        dlg.exec()

    def _open_settings(self):
        dlg = SettingsDialog(self.state, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._refresh_statusbar()
            self._on_slider()
