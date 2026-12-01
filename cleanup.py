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

v1.4.14 adds ``collect_cleanable_part_files`` for the owner's
"Clean Storage" button: same rules, but user-initiated — only cut
part .mp4 + thumb files under PARTS_DIR, never a part that is
cutting or uploading right now, never the downloaded original,
never anything outside PARTS_DIR.
"""

from __future__ import annotations

from pathlib import Path

from config import CONFIG_DIR, PARTS_DIR, WEBENGINE_PROFILE_DIR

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


# Parts that are mid-flight: their files are being written (cutting)
# or read (uploading) — never delete them.
IN_FLIGHT_PART_STATUSES: frozenset[str] = frozenset({"cutting", "uploading"})


def format_bytes(n: int) -> str:
    """Human size for the UI: 8.2 GB, 340 MB, 12 KB, 512 B."""
    size = float(max(0, int(n)))
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1000 or unit == "GB":
            if unit == "B":
                return f"{int(size)} B"
            return f"{size:.1f} {unit}"
        size /= 1000
    return f"{size:.1f} TB"  # pragma: no cover - unreachable


def collect_cleanable_part_files(
    parts,
    parts_dir: str | Path = PARTS_DIR,
) -> tuple[list[tuple[Path, int]], int]:
    """Cut part files that Clean Storage may delete (v1.4.14).

    ``parts``: worker.Part objects (anything with .file/.thumb/.status
    works). Returns (cleanable, skipped): cleanable is a sorted list
    of (path, size_bytes) for part .mp4 + thumb files that exist on
    disk inside ``parts_dir``; skipped counts in-flight parts
    (status "cutting" or "uploading") whose on-disk files were left
    alone.

    Safety: only .file/.thumb of a part are ever considered, so the
    downloaded original is never a candidate; anything outside
    ``parts_dir`` is ignored, not followed (a hand-edited state file
    pointing elsewhere cannot make this delete it); only existing
    regular files are returned. Deleting a returned file is safe:
    the cutter re-cuts a part whose file is missing when the job
    resumes, and upload eligibility skips missing files until then.
    """
    try:
        resolved_base = Path(parts_dir).resolve()
    except (OSError, RuntimeError):
        return [], 0
    cleanable: dict[Path, int] = {}
    skipped = 0
    for part in parts:
        status = getattr(part, "status", "") or ""
        in_flight = status in IN_FLIGHT_PART_STATUSES
        for cand in (getattr(part, "file", "") or "", getattr(part, "thumb", "") or ""):
            if not cand:
                continue
            p = Path(cand)
            if not p.is_file():
                continue
            try:
                p.resolve().relative_to(resolved_base)
                size = p.stat().st_size
            except (ValueError, OSError):
                continue  # outside PARTS_DIR, or vanished mid-scan
            if in_flight:
                skipped += 1
                continue
            cleanable[p] = size
    return sorted(cleanable.items()), skipped
