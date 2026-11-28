"""yt-dlp wrapper — format selection and info extraction (mocked)."""

import downloader


class FakeYDL:
    """Stand-in for yt_dlp.YoutubeDL; records options, returns canned info."""

    last_opts = None

    def __init__(self, opts):
        FakeYDL.last_opts = opts

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def extract_info(self, url, download=True):
        return {
            "id": "abc123",
            "title": "Mega Drama Episode",
            "duration": 4320,
            "webpage_url": url,
            "thumbnail": "https://i.ytimg.com/vi/abc123/hqdefault.jpg",
            "ext": "mp4",
        }

    def prepare_filename(self, info):
        return "/tmp/dl/abc123.mp4"


def test_download_uses_1080p_mp4_format(monkeypatch, tmp_path):
    monkeypatch.setattr("yt_dlp.YoutubeDL", FakeYDL)
    info = downloader.download_video("https://www.youtube.com/watch?v=abc123", tmp_path)
    fmt = FakeYDL.last_opts["format"]
    assert "height<=1080" in fmt
    assert "mp4" in fmt
    assert FakeYDL.last_opts["noplaylist"] is True
    assert FakeYDL.last_opts["merge_output_format"] == "mp4"
    assert info["title"] == "Mega Drama Episode"
    assert info["duration"] == 4320
    assert info["filepath"].endswith(".mp4")


def test_extract_info_without_download(monkeypatch):
    monkeypatch.setattr("yt_dlp.YoutubeDL", FakeYDL)
    info = downloader.extract_info("https://www.youtube.com/watch?v=abc123")
    assert info["video_id"] == "abc123"
    assert info["duration"] == 4320
