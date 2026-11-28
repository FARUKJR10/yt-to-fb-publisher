"""Gemini metadata — title / description / hashtags for each video.

Uses the owner's own Gemini API key (BYOK, pasted in Settings).
Fully automatic: the generated metadata is used as-is, no edit/approval
step (owner decision). Any failure — no key, network error, bad reply —
falls back to the YouTube title + title-derived hashtags, so a job never
stalls waiting on Gemini.
"""

from __future__ import annotations

import json

from config import GEMINI_API_URL, GEMINI_MODEL, GEMINI_MODEL_FALLBACK, GEMINI_TIMEOUT_S
from titles import build_hashtags, shorten_title, suggest_hashtags

_PROMPT = (
    "You are writing Facebook post metadata for one part of a long video. "
    "Video title: {title}\n"
    "Video length: {duration_min:.0f} minutes. Part {part_no} of {total_parts}.\n"
    "Reply with ONLY a JSON object (no markdown, no extra text) with keys:\n"
    "short_title (short, catchy Facebook title, max 90 chars, in the same "
    "language as the video title), description (1-2 sentences), "
    "hashtags (array of up to 8 short hashtag strings WITHOUT the # sign)."
)


def fallback_metadata(title: str, part_no: int = 1, total_parts: int = 1) -> dict:
    """Metadata without Gemini: YouTube title + derived hashtags."""
    return {
        "short_title": shorten_title(title),
        "description": f"{shorten_title(title)} — Part {part_no} of {total_parts}",
        "hashtags": suggest_hashtags(title, extra=("video", "part1")),
        "source": "fallback",
    }


def _parse_gemini_reply(text: str) -> dict | None:
    """Parse the model's JSON reply; None if it is not usable."""
    try:
        data = json.loads(text.strip().strip("`"))
    except (json.JSONDecodeError, AttributeError):
        return None
    if not isinstance(data, dict):
        return None
    short_title = str(data.get("short_title") or "").strip()
    if not short_title:
        return None
    tags = data.get("hashtags") or []
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.replace(",", " ").split()]
    return {
        "short_title": shorten_title(short_title),
        "description": str(data.get("description") or short_title).strip(),
        "hashtags": build_hashtags([str(t) for t in tags]),
        "source": "gemini",
    }


def generate_metadata(
    title: str,
    duration_s: float,
    api_key: str,
    part_no: int = 1,
    total_parts: int = 1,
    model: str = GEMINI_MODEL,
) -> dict:
    """Generate metadata for one part. Never raises — falls back."""
    if not api_key:
        return fallback_metadata(title, part_no, total_parts)
    try:
        import requests

        body = {
            "contents": [
                {
                    "parts": [
                        {
                            "text": _PROMPT.format(
                                title=title,
                                duration_min=duration_s / 60.0,
                                part_no=part_no,
                                total_parts=total_parts,
                            )
                        }
                    ]
                }
            ],
            "generationConfig": {"responseMimeType": "application/json"},
        }
        url = GEMINI_API_URL.format(model=model)
        resp = requests.post(
            url, params={"key": api_key}, json=body, timeout=GEMINI_TIMEOUT_S
        )
        resp.raise_for_status()
        data = resp.json()
        text = (
            data["candidates"][0]["content"]["parts"][0]["text"]
        )
        parsed = _parse_gemini_reply(text)
        if parsed:
            return parsed
        # One retry with the fallback model if the primary model 404s.
        if resp.status_code == 404:
            return generate_metadata(
                title, duration_s, api_key, part_no, total_parts,
                model=GEMINI_MODEL_FALLBACK,
            )
    except Exception:
        pass
    return fallback_metadata(title, part_no, total_parts)
