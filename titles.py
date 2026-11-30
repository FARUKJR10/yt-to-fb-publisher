"""Title / description / hashtag generation — pure functions, no Qt.

Per-part title = YouTube title (+ Gemini short version) + "Part N".
Gemini output is a draft that is used as-is (owner decision: fully
automatic, no edit/approval step); when there is no API key or Gemini
fails, the fallback below is used instead.
"""

from __future__ import annotations

import re

MAX_TITLE_LEN = 100
MAX_HASHTAGS = 8

_STOP_WORDS = {
    "the", "and", "for", "with", "this", "that", "from", "full",
    "video", "episode", "official", "watch", "part",
}


def shorten_title(title: str, max_len: int = MAX_TITLE_LEN) -> str:
    """Shorten a title at a word boundary; append '...' only if cut."""
    title = " ".join(title.split())
    if len(title) <= max_len:
        return title
    cut = title[: max_len - 3].rsplit(" ", 1)[0]
    return cut + "..."


def build_part_title(base_title: str, part_no: int, hashtags: str = "") -> str:
    """``"<base> — Part N #tag1 #tag2"`` — the per-part title for every part.

    v1.4.10: the hashtags ride in the title itself (owner: "title
    with hastag"), so the queue list and the posted video title both
    show them — they used to be appended only when filling the
    composer, so the title the owner saw had none.
    """
    if part_no < 1:
        raise ValueError("part_no must be >= 1")
    title = f"{shorten_title(base_title)} — Part {part_no}"
    tags = " ".join(hashtags.split())
    return f"{title} {tags}" if tags else title


def normalise_hashtag(tag: str) -> str:
    """``#Drama!`` -> ``#drama``; drops characters Facebook dislikes."""
    tag = tag.strip().lstrip("#")
    tag = re.sub(r"[^0-9A-Za-z_]", "", tag)
    return f"#{tag.lower()}" if tag else ""


def build_hashtags(tags: list[str], limit: int = MAX_HASHTAGS) -> str:
    """Join clean hashtags with spaces, de-duplicated, order kept."""
    seen: set[str] = set()
    out: list[str] = []
    for tag in tags:
        clean = normalise_hashtag(tag)
        if clean and clean not in seen:
            seen.add(clean)
            out.append(clean)
        if len(out) >= limit:
            break
    return " ".join(out)


def suggest_hashtags(title: str, extra: tuple[str, ...] = ()) -> str:
    """Fallback hashtags from the title's own words (+ extras).

    Used when Gemini is unavailable: takes distinctive words from the
    title, skips stop-words, and always adds a part tag.
    """
    words = re.findall(r"[A-Za-z0-9]{4,}", title)
    tags = [w for w in words if w.lower() not in _STOP_WORDS]
    tags = list(dict.fromkeys(tags))  # de-duplicate, keep order
    tags.extend(extra)
    return build_hashtags(tags)


def build_description(
    short_title: str, hashtags: str, part_no: int, total_parts: int
) -> str:
    """Facebook post description for one part."""
    lines = [
        short_title,
        f"Part {part_no} of {total_parts}",
        "",
        hashtags,
    ]
    return "\n".join(lines).strip()
