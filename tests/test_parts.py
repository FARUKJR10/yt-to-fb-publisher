"""Part-count math + scheduling — the rule that must never break:
the LAST short part is NEVER dropped."""

from datetime import datetime, timedelta

import pytest

from parts import (
    format_duration,
    next_whole_hour,
    part_count,
    part_windows,
    schedule_times,
)


def test_three_hours_at_ten_minutes_is_18_parts():
    assert part_count(180 * 60, 10 * 60) == 18


def test_one_hour_twelve_at_ten_minutes_is_8_parts():
    # 72 min = 7 x 10 min + 1 x 2 min — the 2-min part must exist.
    # (72 / 10 = 7.2, ceil = 8. The old "7 parts" claim was wrong math:
    # 7 parts of 10 min only cover 70 min, not 72.)
    assert part_count(72 * 60, 10 * 60) == 8


def test_last_short_part_is_never_dropped():
    windows = part_windows(72 * 60, 10 * 60)
    assert len(windows) == 8
    assert windows[-1] == (7 * 600, 72 * 60)  # 4200..4320, 2 minutes
    assert windows[-1][1] - windows[-1][0] == 120


def test_windows_tile_without_gaps_or_overlap():
    windows = part_windows(1000, 300)
    assert windows[0][0] == 0
    assert windows[-1][1] == 1000
    for a, b in zip(windows, windows[1:]):
        assert a[1] == b[0]


def test_exact_multiple_has_no_extra_part():
    assert part_count(600, 600) == 1
    assert part_windows(600, 600) == [(0, 600)]


def test_one_second_over_creates_a_part():
    assert part_count(601, 600) == 2
    assert part_windows(601, 600)[-1] == (600, 601)


@pytest.mark.parametrize(
    "duration,part_len,expected",
    [
        (60, 600, 1),        # shorter than one part -> still 1 part
        (3600, 5 * 60, 12),  # 1h at 5 min
        (3600, 30 * 60, 2),  # 1h at 30 min
        (5400, 15 * 60, 6),  # 1h30 at 15 min
        (179, 60, 3),        # odd length, 179s at 60s
    ],
)
def test_various_lengths(duration, part_len, expected):
    assert part_count(duration, part_len) == expected


def test_zero_duration_is_zero_parts():
    assert part_count(0, 600) == 0
    assert part_windows(0, 600) == []


def test_bad_part_length_raises():
    with pytest.raises(ValueError):
        part_count(600, 0)
    with pytest.raises(ValueError):
        part_windows(600, -5)


def test_format_duration():
    assert format_duration(10800) == "3:00:00"
    assert format_duration(4320) == "1:12:00"
    assert format_duration(90) == "0:01:30"


def test_schedule_times_are_one_hour_apart():
    start = datetime(2026, 11, 29, 9, 0)
    slots = schedule_times(start, 18, 1.0)
    assert len(slots) == 18
    assert slots[0] == start
    assert slots[1] == start + timedelta(hours=1)
    assert slots[-1] == start + timedelta(hours=17)
    for a, b in zip(slots, slots[1:]):
        assert b - a == timedelta(hours=1)


def test_next_whole_hour():
    assert next_whole_hour(datetime(2026, 11, 29, 9, 0)) == datetime(2026, 11, 29, 10, 0)
    assert next_whole_hour(datetime(2026, 11, 29, 9, 37)) == datetime(2026, 11, 29, 10, 0)
    assert next_whole_hour(datetime(2026, 11, 29, 23, 59)) == datetime(2026, 11, 30, 0, 0)
