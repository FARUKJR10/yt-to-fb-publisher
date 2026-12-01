"""9:16 ffmpeg command construction."""

from ffmpeg_cmd import (
    build_cut_command,
    build_frame_command,
    build_thumbnail_command,
    crop_filter,
    extract_frame,
    thumbnail_filter,
    vertical_filter,
)


def test_crop_filter_center():
    assert crop_filter("center") == "crop=ih*9/16:ih:(iw-ow)/2:0"


def test_crop_filter_left_right():
    assert crop_filter("left") == "crop=ih*9/16:ih:0:0"
    assert crop_filter("right") == "crop=ih*9/16:ih:iw-ow:0"


def test_crop_filter_rejects_unknown():
    import pytest

    with pytest.raises(ValueError):
        crop_filter("diagonal")


def test_vertical_filter_scales_to_1080x1920():
    assert vertical_filter("center") == "crop=ih*9/16:ih:(iw-ow)/2:0,scale=1080:1920"


def test_cut_command_shape():
    cmd = build_cut_command("in.mp4", 600, 600, "center", "out.mp4")
    assert cmd[0] == "ffmpeg"
    assert "-ss" in cmd and "600.000" in cmd
    assert "-t" in cmd and "600.000" in cmd
    assert "-i" in cmd and "in.mp4" in cmd
    assert cmd[-1] == "out.mp4"
    vf = cmd[cmd.index("-vf") + 1]
    assert "crop=ih*9/16:ih:(iw-ow)/2:0" in vf
    assert "scale=1080:1920" in vf
    assert "libx264" in cmd
    # Lightweight: capped threads, fast preset
    assert cmd[cmd.index("-threads") + 1] == "2"
    assert "veryfast" in cmd


def test_cut_command_uses_crop_position():
    cmd = build_cut_command("in.mp4", 0, 120, "left", "out.mp4")
    vf = cmd[cmd.index("-vf") + 1]
    assert "crop=ih*9/16:ih:0:0" in vf
    cmd = build_cut_command("in.mp4", 0, 120, "right", "out.mp4")
    vf = cmd[cmd.index("-vf") + 1]
    assert "crop=ih*9/16:ih:iw-ow:0" in vf


def test_cut_command_rejects_zero_duration():
    import pytest

    with pytest.raises(ValueError):
        build_cut_command("in.mp4", 0, 0, "center", "out.mp4")


def test_thumbnail_command_overlays_part_n():
    cmd = build_thumbnail_command("thumb.jpg", 7, "thumb7.jpg")
    assert cmd[0] == "ffmpeg"
    vf = cmd[cmd.index("-vf") + 1]
    assert "Part 7" in vf
    assert "scale=1080:1920" in vf
    assert cmd[-1] == "thumb7.jpg"


def test_thumbnail_filter_has_drawtext():
    assert "drawtext" in thumbnail_filter(3)
    assert "Part 3" in thumbnail_filter(3)


# ------------------------------------------------------------------ v1.4.12 frame extraction


def test_frame_command_shape():
    cmd = build_frame_command("in.mp4", 10, "frame.png")
    assert cmd[0] == "ffmpeg"
    assert cmd[cmd.index("-ss") + 1] == "10.000"
    assert "-i" in cmd and cmd[cmd.index("-i") + 1] == "in.mp4"
    assert "-frames:v" in cmd and cmd[cmd.index("-frames:v") + 1] == "1"
    assert cmd[-1] == "frame.png"


def test_extract_frame_uses_runner(tmp_path):
    from types import SimpleNamespace

    src = tmp_path / "in.mp4"
    src.write_bytes(b"fake")
    out = tmp_path / "frame.png"

    def fake_ok(cmd):
        out.write_bytes(b"png")
        return SimpleNamespace(returncode=0)

    assert extract_frame(src, 10.0, out, runner=fake_ok) is True
    assert out.is_file()

    def fake_fail(cmd):
        return SimpleNamespace(returncode=1)

    assert extract_frame(src, 10.0, tmp_path / "f2.png", runner=fake_fail) is False
