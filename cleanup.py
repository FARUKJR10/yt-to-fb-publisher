"""Auto-cleanup — pure functions, no Qt.

Rules (owner requirements, 2026-11-29):
* A part file is deleted ONLY after that part is confirmed uploaded AND
  scheduled on Facebook.
* The original downloaded video is deleted ONLY after ALL parts are done.
* A failed upload keeps its file for retry — nothing is deleted.
* The Facebook LOGIN SESSION (cookies / WebEngine profile) is NEVER
  deleted. Cleanup only ever touches video/temp files.

The protection is structural: ``plan_cleanup`` takes the protected
directories and refuses to return anything inside them, even if a caller
passes such a path in by mistake. There is an explicit test for this.
"""

from __future__ import annotations

from pathlib import Path

from config import CONFIG_DIR, WEBENGINE_PROFILE_DIR

# Directories cleanup must NEVER touch, whatever it is asked to delete.
PROTECTED_DIRS: tuple[Path, ...] = (
    CONFIG_DIR,
    WEBENGINE_PROFILE_DIR,
    Path.home(),
)


def is_protected(path: str | Path, protected: tuple[Path, ...] = PROTECTED_DIRS) -> bool:
    """True if ``path`` is inside (or is) any protected directory."""
    try:
        resolved = Path(path).expanduser().resolve()
    except (OSError, RuntimeError):
        return True  # unresolvable -> treat as protected, never delete
    for base in protected:
        try:
            resolved.relative_to(base.resolve())
            return True
        except (ValueError, OSError):
            continue
    return False


def plan_cleanup(
    candidates: list[str | Path],
    *,
    confirmed: bool,
    protected: tuple[Path, ...] = PROTECTED_DIRS,
) -> list[Path]:
    """Files that may be deleted right now.

    * ``confirmed=False`` (upload not yet confirmed) -> nothing, always.
    * Protected paths are dropped silently, even if explicitly listed.
    * Only existing regular files are returned.
    """
    if not confirmed:
        return []
    out: list[Path] = []
    for cand in candidates:
        p = Path(cand)
        if is_protected(p, protected):
            continue
        if p.is_file():
            out.append(p)
    return out


def delete_files(paths: list[str | Path]) -> tuple[list[Path], list[tuple[Path, str]]]:
    """Delete ``paths`` (already planned). Returns (deleted, [(path, error)])."""
    deleted: list[Path] = []
    errors: list[tuple[Path, str]] = []
    for cand in paths:
        p = Path(cand)
        try:
            p.unlink()
            deleted.append(p)
        except FileNotFoundError:
            deleted.append(p)  # already gone counts as deleted
        except OSError as exc:
            errors.append((p, str(exc)))
    return deleted, errors


def collect_job_files(work_dir: str | Path, job_id: str) -> list[Path]:
    """All video/temp files belonging to one job (download + parts + thumbs)."""
    d = Path(work_dir)
    if not d.is_dir():
        return []
    return sorted(p for p in d.glob(f"{job_id}*") if p.is_file())
