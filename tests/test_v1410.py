"""v1.4.10 — "title with hastag".

The owner saw the queue titles with no hashtags ("... — Part 1")
and asked for the title WITH the hashtags. The hashtags used to be
appended only when filling the composer, so the title he saw —
in the queue list — never had them. Now the hashtags ride in the
stored part title itself, and the composer fill is idempotent:
old parts (already in state.json, e.g. his 13-part drama) get the
hashtags appended once, never twice.
"""

import inspect

import pytest

import config
from config import VERSION
from titles import build_part_title
from uploader import FacebookBrowser, composer_title
from worker import Job, build_parts_for_job


# ------------------------------------------------------------------ version


def test_version_is_1_4_12():
    assert VERSION == "1.4.15"


# ------------------------------------------------------------------ build_part_title


def test_title_carries_hashtags():
    title = build_part_title("My Drama", 1, "#drama #hindi #viral")
    assert title == "My Drama — Part 1 #drama #hindi #viral"


def test_title_without_hashtags_unchanged():
    assert build_part_title("My Drama", 2) == "My Drama — Part 2"
    assert build_part_title("My Drama", 2, "") == "My Drama — Part 2"
    assert build_part_title("My Drama", 2, "   ") == "My Drama — Part 2"


def test_title_normalises_hashtag_spacing():
    title = build_part_title("My Drama", 1, "  #drama   #hindi  ")
    assert title == "My Drama — Part 1 #drama #hindi"


def test_title_still_rejects_bad_part_no():
    with pytest.raises(ValueError):
        build_part_title("My Drama", 0, "#drama")


# ------------------------------------------------------------------ build_parts_for_job


def test_parts_carry_hashtags_in_title():
    job = Job(id="j1", url="https://youtube.com/watch?v=x", duration_s=1300, part_len_s=600)
    parts = build_parts_for_job(job, "My Drama", "desc", "#drama #hindi")
    assert len(parts) == 3
    for i, part in enumerate(parts, start=1):
        assert part.title == f"My Drama — Part {i} #drama #hindi"
        assert part.hashtags == "#drama #hindi"
        assert "#drama #hindi" in part.description


# ------------------------------------------------------------------ composer_title (idempotent fill)


def test_composer_title_new_part_unchanged():
    # v1.4.10 part: hashtags already in the title — never doubled.
    part = {"title": "My Drama — Part 1 #drama #hindi", "hashtags": "#drama #hindi"}
    assert composer_title(part) == "My Drama — Part 1 #drama #hindi"


def test_composer_title_old_part_gets_hashtags_once():
    # Pre-v1.4.10 part (already in state.json): title has no hashtags.
    part = {"title": "My Drama — Part 1", "hashtags": "#drama #hindi"}
    assert composer_title(part) == "My Drama — Part 1 #drama #hindi"


def test_composer_title_no_hashtags():
    assert composer_title({"title": "My Drama — Part 1", "hashtags": ""}) == (
        "My Drama — Part 1"
    )
    assert composer_title({"title": "My Drama — Part 1"}) == "My Drama — Part 1"


def test_fill_details_uses_composer_title():
    src = inspect.getsource(FacebookBrowser._fill_details)
    assert "composer_title(part)" in src
    assert "part['hashtags']" not in src
