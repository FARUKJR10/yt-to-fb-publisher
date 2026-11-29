"""Persistent state — JSON file under ~/.config/yt-to-fb-publisher/.

What is remembered across restarts:
* the selected Facebook Page (picked once, always used afterwards),
* the job queue and per-part status,
* the report log (cut / uploaded / published URL / errors),
* settings: Gemini API key, part length, crop position.

Writes are atomic (temp file + rename) so a power cut cannot corrupt
the state file. The state file lives under CONFIG_DIR — the same
directory tree the WebEngine profile (login cookies) lives in — and
cleanup.py forbids deleting anything under it.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path

from config import (
    DEFAULT_CROP,
    DEFAULT_PART_LENGTH_MIN,
    DEFAULT_SPEED,
    SPEED_STEPS,
    STATE_FILE,
)


# Report entries that count as a crash/error for the Report view's
# "All clear — no crashes" line (v1.4.6): a failed part/job, or a job
# that finished with failed parts. A Refresh reboot clears exactly
# these entries so the report opens clean; everything else (queued,
# downloaded, cut, scheduled, done) is history and stays.
CRASH_STATUSES = ("failed", "done_with_errors")


def _default_state() -> dict:    return {
        "version": 1,
        "gemini_api_key": "",
        "part_length_min": DEFAULT_PART_LENGTH_MIN,
        "crop_position": DEFAULT_CROP,
        "speed": DEFAULT_SPEED,
        "lut": "None",
        "lut_custom_path": "",
        "selected_page": None,  # {"id": str, "name": str, "url": str}
        "jobs": [],  # list of job dicts (see worker.Job.to_dict)
        "report": [],  # list of {time, job_id, part_no, status, detail, url, error}
    }


class StateStore:
    """Small atomic JSON store. Safe to construct with a test path."""

    def __init__(self, path: str | Path = STATE_FILE):
        self.path = Path(path)
        self._lock = threading.Lock()
        self.data: dict = _default_state()
        self.load()

    # ------------------------------------------------------------ io
    def load(self) -> None:
        try:
            with open(self.path, encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                merged = _default_state()
                merged.update(loaded)
                self.data = merged
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            self.data = _default_state()

    def save(self) -> None:
        # Thread-safe: the engine thread saves reports while the GUI
        # thread saves settings. A lock + a unique temp name per write
        # make the atomic rename race-free.
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(
                dir=str(self.path.parent), prefix=self.path.name + ".", suffix=".tmp"
            )
            tmp = Path(tmp_name)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(self.data, fh, ensure_ascii=False, indent=2)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, self.path)
            except BaseException:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                raise

    # ------------------------------------------------------------ settings
    @property
    def gemini_api_key(self) -> str:
        return self.data.get("gemini_api_key", "")

    @gemini_api_key.setter
    def gemini_api_key(self, value: str) -> None:
        self.data["gemini_api_key"] = value.strip()
        self.save()

    @property
    def part_length_min(self) -> int:
        return int(self.data.get("part_length_min", DEFAULT_PART_LENGTH_MIN))

    @part_length_min.setter
    def part_length_min(self, value: int) -> None:
        self.data["part_length_min"] = int(value)
        self.save()

    @property
    def crop_position(self) -> str:
        return self.data.get("crop_position", DEFAULT_CROP)

    @crop_position.setter
    def crop_position(self, value: str) -> None:
        self.data["crop_position"] = value
        self.save()

    @property
    def speed(self) -> float:
        """Playback speed multiplier (v1.4), one of SPEED_STEPS."""
        try:
            v = float(self.data.get("speed", DEFAULT_SPEED))
        except (TypeError, ValueError):
            return DEFAULT_SPEED
        # Snap to the nearest valid step (guards hand-edited state files).
        return min(SPEED_STEPS, key=lambda s: abs(s - v))

    @speed.setter
    def speed(self, value: float) -> None:
        self.data["speed"] = float(value)
        self.save()

    @property
    def lut(self) -> str:
        """LUT preset name (v1.4): "None", "Vivid", "Cinematic",
        "Warm", "Cool", or "Custom" (see lut_custom_path)."""
        return self.data.get("lut", "None") or "None"

    @lut.setter
    def lut(self, value: str) -> None:
        self.data["lut"] = value
        self.save()

    @property
    def lut_custom_path(self) -> str:
        """Owner-picked .cube file when lut == "Custom" (else "")."""
        return self.data.get("lut_custom_path", "")

    @lut_custom_path.setter
    def lut_custom_path(self, value: str) -> None:
        self.data["lut_custom_path"] = value
        self.save()

    # ------------------------------------------------------------ Page selection
    @property
    def selected_page(self) -> dict | None:
        """The ONE Page uploads go to — None until the owner picks one."""
        return self.data.get("selected_page")

    def select_page(self, page_id: str, name: str, url: str) -> None:
        """Remember the owner's Page choice (persists across restarts)."""
        self.data["selected_page"] = {
            "id": page_id,
            "name": name,
            "url": url,
        }
        self.save()

    def clear_page(self) -> None:
        self.data["selected_page"] = None
        self.save()

    # ------------------------------------------------------------ jobs / report
    def upsert_job(self, job: dict) -> None:
        jobs = self.data["jobs"]
        for i, existing in enumerate(jobs):
            if existing.get("id") == job.get("id"):
                jobs[i] = job
                break
        else:
            jobs.append(job)
        self.save()

    def add_report(
        self,
        job_id: str,
        part_no: int | None,
        status: str,
        detail: str = "",
        url: str | None = None,
        error: str | None = None,
    ) -> None:
        from datetime import datetime

        self.data["report"].append(
            {
                "time": datetime.now().isoformat(timespec="seconds"),
                "job_id": job_id,
                "part_no": part_no,
                "status": status,
                "detail": detail,
                "url": url,
                "error": error,
            }
        )
        # Keep the log bounded so the file never grows without limit.
        self.data["report"] = self.data["report"][-2000:]
        self.save()

    def crash_entries(self) -> list[dict]:
        """Report entries that count as a crash/error (see CRASH_STATUSES)."""
        return [
            row for row in self.data.get("report", [])
            if row.get("status") in CRASH_STATUSES
        ]

    def clear_crash_entries(self) -> int:
        """Drop the crash/error entries from the report (v1.4.6 Refresh).

        The archived app.log keeps the full history on disk; the
        in-app report starts clean so the Report view can say
        "All clear — no crashes". Job/part state is NOT touched —
        failed parts keep their files and their retry slots.
        Returns how many entries were removed.
        """
        before = len(self.data.get("report", []))
        self.data["report"] = [
            row for row in self.data.get("report", [])
            if row.get("status") not in CRASH_STATUSES
        ]
        removed = before - len(self.data["report"])
        if removed:
            self.save()
        return removed
