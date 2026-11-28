"""Gemini metadata — API parsing + no-key fallback (never raises)."""

import json

from gemini_client import fallback_metadata, generate_metadata, _parse_gemini_reply


def test_fallback_uses_youtube_title():
    meta = fallback_metadata("Mega Drama Episode Full 3 Hours", 1, 18)
    assert meta["short_title"] == "Mega Drama Episode Full 3 Hours"
    assert "#mega" in meta["hashtags"]
    assert meta["source"] == "fallback"
    assert "Part 1 of 18" in meta["description"]


def test_no_api_key_means_fallback_without_network():
    # generate_metadata returns the fallback before any HTTP import/call
    # when there is no key, so no network is touched at all.
    meta = generate_metadata("Some Title", 3600, api_key="")
    assert meta["source"] == "fallback"
    assert meta["short_title"] == "Some Title"


def test_parse_valid_gemini_reply():
    text = json.dumps(
        {
            "short_title": "Mega Drama — Best Episode",
            "description": "Watch the full drama now.",
            "hashtags": ["drama", "episode", "viral"],
        }
    )
    parsed = _parse_gemini_reply(text)
    assert parsed["short_title"] == "Mega Drama — Best Episode"
    assert parsed["hashtags"] == "#drama #episode #viral"
    assert parsed["source"] == "gemini"


def test_parse_bad_reply_returns_none():
    assert _parse_gemini_reply("not json at all") is None
    assert _parse_gemini_reply(json.dumps({"nope": True})) is None
    assert _parse_gemini_reply("") is None


def test_api_success_uses_gemini(monkeypatch):
    payload = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {
                            "text": json.dumps(
                                {
                                    "short_title": "Short FB Title",
                                    "description": "Desc here.",
                                    "hashtags": ["drama", "fb"],
                                }
                            )
                        }
                    ]
                }
            }
        ]
    }

    class Resp:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return payload

    monkeypatch.setattr("requests.post", lambda *a, **k: Resp())
    meta = generate_metadata("Long YouTube Title Here", 3600, api_key="k", part_no=2, total_parts=18)
    assert meta["source"] == "gemini"
    assert meta["short_title"] == "Short FB Title"
    assert meta["hashtags"] == "#drama #fb"


def test_api_failure_falls_back(monkeypatch):
    def boom(*a, **k):
        raise ConnectionError("no network")

    monkeypatch.setattr("requests.post", boom)
    meta = generate_metadata("Long YouTube Title Here", 3600, api_key="k")
    assert meta["source"] == "fallback"
    assert meta["short_title"] == "Long YouTube Title Here"
