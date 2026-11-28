"""Part-count math and upload scheduling — pure functions, no Qt.

The one rule that must never break: the LAST short part is NEVER dropped.
A 72-minute video at 10 min/part is 7 parts (6 x 10 min + 1 x 2 min),
never 6.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta


def part_count(duration_s: float, part_len_s: float) -> int:
    """Number of parts for a video of ``duration_s`` seconds.

    ``ceil`` is what keeps the last short part alive.
    """
    if duration_s <= 0:
        return 0
    if part_len_s <= 0:
        raise ValueError("part length must be > 0 seconds")
    return math.ceil(duration_s / part_len_s)


def part_windows(duration_s: float, part_len_s: float) -> list[tuple[float, float]]:
    """``(start_s, end_s)`` windows for every part, in order.

    Windows tile the whole video with no gaps and no overlap; the last
    window ends exactly at ``duration_s`` (it may be shorter).
    """
    if duration_s <= 0:
        return []
    if part_len_s <= 0:
        raise ValueError("part length must be > 0 seconds")
    windows: list[tuple[float, float]] = []
    start = 0.0
    while start < duration_s:
        end = min(start + part_len_s, duration_s)
        windows.append((start, end))
        start = end
    return windows


def part_duration(window: tuple[float, float]) -> float:
    """Length of one part window in seconds."""
    return window[1] - window[0]


def format_duration(total_s: float) -> str:
    """Seconds -> ``H:MM:SS`` (e.g. 10800 -> ``3:00:00``)."""
    total = int(round(total_s))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}"


def next_whole_hour(dt: datetime) -> datetime:
    """The next whole hour after ``dt`` (already on the hour -> +1h)."""
    nxt = dt.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    return nxt


def schedule_times(
    start: datetime, count: int, gap_hours: float = 1.0
) -> list[datetime]:
    """Publish times: ``count`` slots, ``gap_hours`` apart, starting at ``start``.

    Part 1 goes at ``start``, Part 2 at ``start + gap``, and so on.
    """
    if count < 0:
        raise ValueError("count must be >= 0")
    gap = timedelta(hours=gap_hours)
    return [start + i * gap for i in range(count)]
