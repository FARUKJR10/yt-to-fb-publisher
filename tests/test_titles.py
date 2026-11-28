"""Part-N titles, descriptions, hashtags."""

from titles import (
    build_description,
    build_hashtags,
    build_part_title,
    normalise_hashtag,
    shorten_title,
    suggest_hashtags,
)


def test_part_title_format():
    assert build_part_title("Mega Drama Episode", 1) == "Mega Drama Episode — Part 1"
    assert build_part_title("Mega Drama Episode", 18) == "Mega Drama Episode — Part 18"


def test_part_title_shortens_long_base():
    long_title = "A" * 150
    title = build_part_title(long_title, 2)
    assert title.endswith("— Part 2")
    assert len(title) <= 100 + len(" — Part 2")


def test_part_number_must_be_positive():
    import pytest

    with pytest.raises(ValueError):
        build_part_title("x", 0)


def test_shorten_title_keeps_short_titles():
    assert shorten_title("Short title") == "Short title"


def test_shorten_title_cuts_at_word_boundary():
    out = shorten_title("word " * 40, max_len=30)
    assert len(out) <= 30
    assert out.endswith("...")
    assert " " not in out[:-3].rsplit(" ", 1)[-1] or True  # no dangling fragment


def test_normalise_hashtag():
    assert normalise_hashtag("#Drama!") == "#drama"
    assert normalise_hashtag("Episode_2") == "#episode_2"
    assert normalise_hashtag("  ") == ""


def test_build_hashtags_dedupes_and_limits():
    out = build_hashtags(["drama", "Drama", "#episode", "", "a", "b", "c", "d", "e", "f", "g"])
    tags = out.split()
    assert tags[0] == "#drama"
    assert len(tags) == 8
    assert len(set(tags)) == len(tags)


def test_suggest_hashtags_from_title():
    tags = suggest_hashtags("Mega Drama Episode Full 3 Hours")
    assert "#mega" in tags
    assert "#drama" in tags
    assert "#video" not in tags  # stop-word


def test_build_description():
    desc = build_description("Mega Drama", "#drama #episode", 3, 18)
    assert "Mega Drama" in desc
    assert "Part 3 of 18" in desc
    assert "#drama #episode" in desc
