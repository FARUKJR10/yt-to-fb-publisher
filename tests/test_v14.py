"""v1.4 — video speed (1x-5x) + LUT colour grading with live preview."""

import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

import config
import ui as ui_mod
from ffmpeg_cmd import (
    build_cut_command,
    build_lut_preview_command,
    build_thumbnail_command,
    grade_thumbnail,
    lut_filter,
    thumbnail_filter,
)
from lut import (
    CUSTOM_LUT,
    atempo_chain,
    list_lut_presets,
    parse_cube,
    resolve_lut,
    speed_label,
    speed_video_filter,
    validate_cube_file,
    validate_speed,
)
from state import StateStore
from ui import MainWindow

ROOT = Path(__file__).resolve().parent.parent
LUTS_DIR = ROOT / "luts"


# ------------------------------------------------------------------ speed


@pytest.mark.parametrize(
    "speed,expected",
    [
        (1.0, ""),
        (1.5, "atempo=1.5"),
        (2.0, "atempo=2"),
        (2.5, "atempo=2,atempo=1.25"),
        (3.0, "atempo=2,atempo=1.5"),
        (4.0, "atempo=2,atempo=2"),
        (5.0, "atempo=2,atempo=2,atempo=1.25"),
    ],
)
def test_atempo_chain_every_step(speed, expected):
    assert atempo_chain(speed) == expected


def test_atempo_chain_factors_multiply_back_to_speed():
    for speed in (1.5, 2.0, 2.5, 3.0, 4.0, 5.0):
        product = 1.0
        for part in atempo_chain(speed).split(","):
            product *= float(part.split("=", 1)[1])
        assert product == pytest.approx(speed)


@pytest.mark.parametrize("bad", [0.5, 0.75, 6.0, 1.25, 2.2])
def test_atempo_chain_rejects_non_steps(bad):
    with pytest.raises(ValueError):
        atempo_chain(bad)


def test_speed_video_filter_and_label():
    assert speed_video_filter(1.0) == ""
    assert speed_video_filter(2.0) == "setpts=PTS/2"
    assert speed_video_filter(2.5) == "setpts=PTS/2.5"
    assert speed_label(1.0) == "1x — normal speed"
    assert speed_label(2.5) == "2.5x faster"
    assert speed_label(5.0) == "5x faster"
    with pytest.raises(ValueError):
        validate_speed(6.0)


# ------------------------------------------------------------------ cut command


def _vf(cmd):
    return cmd[cmd.index("-vf") + 1]


def test_cut_command_default_unchanged():
    cmd = build_cut_command("in.mp4", 600, 600, "center", "out.mp4")
    vf = _vf(cmd)
    assert "setpts" not in vf
    assert "lut3d" not in vf
    assert "-af" not in cmd


def test_cut_command_speed():
    cmd = build_cut_command("in.mp4", 0, 600, "center", "out.mp4", speed=2.5)
    vf = _vf(cmd)
    assert "setpts=PTS/2.5" in vf
    assert "-af" in cmd
    assert cmd[cmd.index("-af") + 1] == "atempo=2,atempo=1.25"
    # The input-side -t caps the source window (without it, at 2.5x
    # ffmpeg would read past the part into the next part's content).
    assert cmd.count("-t") == 2


def test_cut_command_lut():
    cmd = build_cut_command(
        "in.mp4", 0, 600, "center", "out.mp4",
        lut_path="/somewhere/vivid.cube",
    )
    assert "lut3d=file='/somewhere/vivid.cube'" in _vf(cmd)
    assert "-af" not in cmd  # speed still 1x


def test_cut_command_speed_and_lut_combined():
    cmd = build_cut_command(
        "in.mp4", 0, 600, "left", "out.mp4",
        speed=4.0, lut_path="/somewhere/cinematic.cube",
    )
    vf = _vf(cmd)
    assert "setpts=PTS/4" in vf
    assert "lut3d=file='/somewhere/cinematic.cube'" in vf
    assert cmd[cmd.index("-af") + 1] == "atempo=2,atempo=2"


def test_lut_filter_escapes_windows_path():
    # A bare C: inside a filter value breaks ffmpeg's filter parser.
    assert lut_filter(r"C:\Users\Faruk\luts\vivid.cube") == (
        "lut3d=file='C\\:/Users/Faruk/luts/vivid.cube'"
    )
    assert lut_filter("/home/faruk/luts/vivid.cube") == (
        "lut3d=file='/home/faruk/luts/vivid.cube'"
    )


def test_thumbnail_filter_lut_grades_photo_not_text():
    f = thumbnail_filter(3, "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                         lut_path="/somewhere/vivid.cube")
    assert "lut3d=file='/somewhere/vivid.cube'" in f
    # LUT before drawtext: the photo is graded, the label stays clean.
    assert f.index("lut3d") < f.index("drawtext")
    assert "Part 3" in f
    f_plain = thumbnail_filter(3)
    assert "lut3d" not in f_plain


def test_thumbnail_command_passes_lut():
    cmd = build_thumbnail_command(
        "thumb.jpg", 2, "out.jpg",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        lut_path="/somewhere/cool.cube",
    )
    assert "lut3d=file='/somewhere/cool.cube'" in _vf(cmd)


# ------------------------------------------------------------------ .cube files


@pytest.mark.parametrize("name", ["vivid", "cinematic", "warm", "cool"])
def test_bundled_lut_parses(name):
    info = parse_cube(LUTS_DIR / f"{name}.cube")
    assert info["size"] == 32
    assert len(info["data"]) == 32 ** 3
    assert all(
        len(rgb) == 3 and all(0.0 <= v <= 1.0 for v in rgb)
        for rgb in info["data"]
    )


def test_bundled_luts_actually_change_colours():
    # Identity check: a mid grey / saturated colour must move.
    for name in ("vivid", "cinematic"):
        info = parse_cube(LUTS_DIR / f"{name}.cube")
        # Entry for input (0.5, 0.25, 0.75)-ish: index with r=16,g=8,b=24
        # (r fastest): idx = (b*32 + g)*32 + r.
        idx = (24 * 32 + 8) * 32 + 16
        out = info["data"][idx]
        assert out != (16 / 31, 8 / 31, 24 / 31), f"{name} LUT is identity"


def test_vivid_boosts_saturation_cinematic_is_teal_warm():
    vivid = parse_cube(LUTS_DIR / "vivid.cube")
    cine = parse_cube(LUTS_DIR / "cinematic.cube")
    # A saturated red (r=31,g=0,b=0) stays strong under Vivid.
    assert vivid["data"][31][0] > 0.95
    # Cinematic pushes shadows teal: pure dark blue input gains green.
    dark_blue_in = (0, 0, 4 / 31)
    idx = (4 * 32 + 0) * 32 + 0
    out = cine["data"][idx]
    assert out[1] > dark_blue_in[1]  # green lifted in the shadows


@pytest.mark.parametrize(
    "content",
    [
        "LUT_3D_SIZE 2\n0.0 0.0 0.0\n",  # too few entries
        "0.0 0.0 0.0\n0.0 0.0 0.0\n",  # no size line
        "LUT_3D_SIZE 2\n1.5 0.0 0.0\n" * 8,  # out of range
        "LUT_3D_SIZE 2\nnot numbers here\n" * 8,  # not numbers
        "LUT_3D_SIZE 2\n0.0 0.0\n" * 8,  # wrong column count
    ],
)
def test_parse_cube_rejects_bad_files(tmp_path, content):
    bad = tmp_path / "bad.cube"
    bad.write_text(content)
    with pytest.raises(ValueError):
        parse_cube(bad)
    assert not validate_cube_file(bad)


def test_parse_cube_roundtrip_generated_file(tmp_path):
    good = tmp_path / "good.cube"
    lines = ["LUT_3D_SIZE 2"]
    for _ in range(8):
        lines.append("0.5 0.5 0.5")
    good.write_text("\n".join(lines))
    info = parse_cube(good)
    assert info["size"] == 2 and len(info["data"]) == 8
    assert validate_cube_file(good)


# ------------------------------------------------------------------ presets / resolve


def test_presets_include_vivid_and_cinematic():
    presets = list_lut_presets()
    assert "Vivid" in presets and "Cinematic" in presets
    assert presets[0] == "None"


@pytest.mark.parametrize("name", ["Vivid", "Cinematic", "Warm", "Cool"])
def test_resolve_preset_returns_existing_file(name):
    p = resolve_lut(name)
    assert p is not None and p.is_file() and p.suffix == ".cube"


def test_resolve_none_custom_unknown(tmp_path):
    assert resolve_lut("None") is None
    assert resolve_lut("") is None
    assert resolve_lut("Nope") is None
    assert resolve_lut(CUSTOM_LUT, "") is None
    assert resolve_lut(CUSTOM_LUT, "/does/not/exist.cube") is None
    good = tmp_path / "mine.cube"
    good.write_text("LUT_3D_SIZE 2\n" + "0.5 0.5 0.5\n" * 8)
    assert resolve_lut(CUSTOM_LUT, str(good)) == good


# ------------------------------------------------------------------ grading (real ffmpeg)


def _make_still(tmp_path, name="still.png", colour="red"):
    out = tmp_path / name
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
         "-i", f"color=c={colour}:size=64x64:duration=0.1",
         "-frames:v", "1", str(out)],
        check=True,
    )
    return out


def test_grade_thumbnail_pixels_change_with_real_ffmpeg(tmp_path):
    # Compare raw pixels via ffprobe-free decoding: ffmpeg -> rawvideo.
    src = _make_still(tmp_path, colour="0x804020")
    out = tmp_path / "graded.png"
    assert grade_thumbnail(src, str(LUTS_DIR / "cinematic.cube"), out)

    def _raw(path):
        r = subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(path),
             "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
            capture_output=True, check=True,
        )
        return r.stdout

    assert _raw(src) != _raw(out)


def test_grade_thumbnail_failing_runner_returns_false(tmp_path):
    src = _make_still(tmp_path)

    def bad_runner(cmd):
        return SimpleNamespace(returncode=1, stderr="boom")

    assert grade_thumbnail(src, "x.cube", tmp_path / "out.png", runner=bad_runner) is False


def test_build_lut_preview_command_shape():
    cmd = build_lut_preview_command("in.png", "/l/vivid.cube", "out.png")
    assert cmd[0] == "ffmpeg"
    assert "lut3d=file='/l/vivid.cube'" in cmd[cmd.index("-vf") + 1]
    assert cmd[-1] == "out.png"


# ------------------------------------------------------------------ state


def test_state_speed_and_lut_roundtrip(tmp_state):
    assert tmp_state.speed == 1.0
    assert tmp_state.lut == "None"
    tmp_state.speed = 2.5
    tmp_state.lut = "Cinematic"
    tmp_state.lut_custom_path = "/tmp/mine.cube"
    assert tmp_state.speed == 2.5
    assert tmp_state.lut == "Cinematic"
    # Reload from disk: values persist.
    again = StateStore(tmp_state.path)
    assert again.speed == 2.5
    assert again.lut == "Cinematic"
    assert again.lut_custom_path == "/tmp/mine.cube"


def test_state_speed_snaps_to_nearest_step(tmp_state):
    tmp_state.speed = 2.2  # hand-edited value -> nearest step 2.0
    assert tmp_state.speed == 2.0


# ------------------------------------------------------------------ engine


class _FakeRunner:
    """Pretends ffmpeg succeeded and creates the output file."""

    def __call__(self, cmd):
        out = cmd[-1]
        if out.endswith((".mp4", ".jpg")):
            with open(out, "wb") as fh:
                fh.write(b"fake-media")
        return SimpleNamespace(returncode=0, stderr="")


def _fake_downloader(tmp_path):
    def fake(url, out_dir, progress_cb=None):
        src = tmp_path / "video.mp4"
        src.write_bytes(b"fake-source")
        return {
            "video_id": "abc123",
            "title": "Mega Drama Episode",
            "duration": 4320,
            "webpage_url": url,
            "filepath": str(src),
            "thumbnail": "",
        }

    return fake


def _fake_metadata(title, duration_s, api_key, part_no=1, total_parts=1):
    return {
        "short_title": "Mega Drama Episode",
        "description": "Mega Drama Episode",
        "hashtags": "#drama #episode",
        "source": "fake",
    }


def _wait_until(predicate, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


def test_engine_cuts_with_speed_and_lut(qapp, tmp_state, tmp_path, monkeypatch):
    import worker as worker_mod
    from worker import JobEngine

    monkeypatch.setattr(worker_mod, "DOWNLOADS_DIR", tmp_path)
    monkeypatch.setattr(worker_mod, "PARTS_DIR", tmp_path / "parts")
    monkeypatch.setattr(JobEngine, "_wait_until_slot", lambda self, part: None)
    seen = []

    def capturing_cut(cmd, total_s, progress_cb):
        seen.append((list(cmd), total_s))
        progress_cb(100)
        out = cmd[-1]
        with open(out, "wb") as fh:
            fh.write(b"fake-media")
        return SimpleNamespace(returncode=0, stderr="")

    eng = JobEngine(
        tmp_state,
        downloader=_fake_downloader(tmp_path),
        metadata_fn=_fake_metadata,
        runner=_FakeRunner(),
        cut_runner=capturing_cut,
    )
    eng.set_page({"id": "p1", "name": "Test Page", "url": "https://www.facebook.com/p1/"})
    eng.request_upload.connect(
        lambda page, part: eng.deliver_upload_result(True, "https://fb/post/1")
    )
    lut = str(LUTS_DIR / "cinematic.cube")
    job = eng.add_job(
        "https://www.youtube.com/watch?v=abc123",
        part_len_s=600, crop="center", speed=2.0, lut_path=lut,
    )
    assert job.speed == 2.0 and job.lut_path == lut
    assert _wait_until(lambda: job.status in ("done", "done_with_errors", "failed"), timeout=30)
    assert job.status == "done"
    assert seen, "no cut ran"
    cmd, total_s = seen[0]
    vf = cmd[cmd.index("-vf") + 1]
    assert "setpts=PTS/2" in vf
    assert f"lut3d=file='{lut}'" in vf
    assert cmd[cmd.index("-af") + 1] == "atempo=2"
    # Progress total is OUTPUT time: 600s of source at 2x -> 300s.
    assert total_s == pytest.approx(300.0)


def test_engine_default_job_is_unchanged(qapp, tmp_state, tmp_path, monkeypatch):
    import worker as worker_mod
    from worker import JobEngine

    monkeypatch.setattr(worker_mod, "DOWNLOADS_DIR", tmp_path)
    monkeypatch.setattr(worker_mod, "PARTS_DIR", tmp_path / "parts")
    monkeypatch.setattr(JobEngine, "_wait_until_slot", lambda self, part: None)
    seen = []

    def capturing_cut(cmd, total_s, progress_cb):
        seen.append((list(cmd), total_s))
        progress_cb(100)
        out = cmd[-1]
        with open(out, "wb") as fh:
            fh.write(b"fake-media")
        return SimpleNamespace(returncode=0, stderr="")

    eng = JobEngine(
        tmp_state,
        downloader=_fake_downloader(tmp_path),
        metadata_fn=_fake_metadata,
        runner=_FakeRunner(),
        cut_runner=capturing_cut,
    )
    eng.set_page({"id": "p1", "name": "Test Page", "url": "https://www.facebook.com/p1/"})
    eng.request_upload.connect(
        lambda page, part: eng.deliver_upload_result(True, "https://fb/post/1")
    )
    job = eng.add_job("https://www.youtube.com/watch?v=abc123", part_len_s=600, crop="center")
    assert job.speed == 1.0 and job.lut_path == ""
    assert _wait_until(lambda: job.status in ("done", "done_with_errors", "failed"), timeout=30)
    assert job.status == "done"
    cmd, total_s = seen[0]
    assert "setpts" not in cmd[cmd.index("-vf") + 1]
    assert "-af" not in cmd
    assert total_s == pytest.approx(600.0)


# ------------------------------------------------------------------ UI


@pytest.fixture()
def window(qapp, tmp_path, monkeypatch):
    """MainWindow with state + cache redirected to a temp dir."""
    monkeypatch.setattr(
        ui_mod, "StateStore", lambda *a, **k: StateStore(tmp_path / "state.json")
    )
    monkeypatch.setattr(ui_mod, "CACHE_DIR", tmp_path / "cache")
    win = MainWindow()
    win.show()
    QApplication.processEvents()
    yield win
    win.close()
    win.deleteLater()
    QApplication.processEvents()


def test_speed_slider_present_with_defaults(window):
    assert window.speed_slider.minimum() == 0
    assert window.speed_slider.maximum() == len(config.SPEED_STEPS) - 1
    assert window.speed_slider.value() == 0  # 1x default
    assert "1x" in window.speed_label.text()
    assert window.state.speed == 1.0


def test_speed_slider_updates_state_and_label(window):
    window.speed_slider.setValue(3)  # 2.5x
    QApplication.processEvents()
    assert window.state.speed == 2.5
    assert window.speed_label.text() == "2.5x faster"
    window.speed_slider.setValue(6)  # 5x
    QApplication.processEvents()
    assert window.state.speed == 5.0
    assert window.speed_label.text() == "5x faster"


def test_lut_combo_present_with_vivid_and_cinematic(window):
    items = [
        window.lut_combo.itemText(i) for i in range(window.lut_combo.count())
    ]
    assert "Vivid" in items and "Cinematic" in items
    assert items[0] == "None"
    assert "Choose .cube file…" in items
    assert window.lut_combo.currentText() == "None"
    assert window.state.lut == "None"


def test_lut_combo_select_updates_state_and_hint(window):
    window.lut_combo.setCurrentText("Vivid")
    QApplication.processEvents()
    assert window.state.lut == "Vivid"
    assert "Vivid" in window.lut_hint.text()
    window.lut_combo.setCurrentText("Cinematic")
    QApplication.processEvents()
    assert window.state.lut == "Cinematic"
    window.lut_combo.setCurrentText("None")
    QApplication.processEvents()
    assert window.state.lut == "None"


def test_lut_preview_grades_thumbnail_live(window):
    """Selecting Vivid grades the preview poster (real ffmpeg)."""
    img = QImage(64, 64, QImage.Format.Format_RGB32)
    img.fill(0x804020)  # a warm brown — Vivid must move it
    window._thumb_img = img
    window.lut_combo.setCurrentText("Vivid")
    QApplication.processEvents()

    def _graded_ready():
        px = window.preview.thumb_label.pixmap()
        return (
            window.preview.lut_badge.isVisible()
            and px is not None
            and not px.isNull()
        )

    assert _wait_until(_graded_ready, timeout=15)
    assert "Vivid" in window.preview.lut_badge.text()
    # The graded poster is really a different image than the original:
    # Vivid pushes (128, 64, 32) towards roughly (148, 55, 8).
    graded = window.preview.thumb_label.pixmap().toImage()
    assert not graded.isNull()
    assert graded.pixel(10, 10) != 0xFF804020


def test_lut_preview_none_restores_original(window):
    img = QImage(64, 64, QImage.Format.Format_RGB32)
    img.fill(0x804020)
    window._thumb_img = img
    window.lut_combo.setCurrentText("Vivid")
    QApplication.processEvents()
    assert _wait_until(lambda: window.preview.lut_badge.isVisible(), timeout=15)
    window.lut_combo.setCurrentText("None")
    QApplication.processEvents()
    assert not window.preview.lut_badge.isVisible()
    px = window.preview.thumb_label.pixmap()
    assert px is not None and not px.isNull()


def test_lut_preview_applies_when_thumb_arrives_late(window):
    """LUT picked BEFORE the thumbnail arrives: preview grades on arrival."""
    window.lut_combo.setCurrentText("Cinematic")
    QApplication.processEvents()
    assert window._thumb_img is None
    img = QImage(64, 64, QImage.Format.Format_RGB32)
    img.fill(0x204080)
    window._on_thumb(img, None)
    QApplication.processEvents()
    assert _wait_until(lambda: window.preview.lut_badge.isVisible(), timeout=15)
    assert "Cinematic" in window.preview.lut_badge.text()


def test_custom_lut_rejected_when_invalid(monkeypatch, window, tmp_path):
    from PySide6.QtWidgets import QMessageBox

    bad = tmp_path / "bad.cube"
    bad.write_text("not a lut\n")
    monkeypatch.setattr(
        ui_mod.QFileDialog, "getOpenFileName",
        classmethod(lambda cls, *a, **k: (str(bad), "")),
    )
    monkeypatch.setattr(
        QMessageBox, "warning",
        lambda *a, **k: QMessageBox.StandardButton.Ok,
    )
    window.lut_combo.setCurrentText("Choose .cube file…")
    QApplication.processEvents()
    # Invalid file: choice reverts to None, no custom state stored.
    assert window.state.lut == "None"
    assert window.lut_combo.currentText() == "None"


def test_custom_lut_accepted_when_valid(monkeypatch, window, tmp_path):
    good = tmp_path / "mine.cube"
    good.write_text("LUT_3D_SIZE 2\n" + "0.5 0.5 0.5\n" * 8)
    monkeypatch.setattr(
        ui_mod.QFileDialog, "getOpenFileName",
        classmethod(lambda cls, *a, **k: (str(good), "")),
    )
    window.lut_combo.setCurrentText("Choose .cube file…")
    QApplication.processEvents()
    assert window.state.lut == CUSTOM_LUT
    assert window.state.lut_custom_path == str(good)
    assert window.lut_combo.currentText().startswith("Custom: ")
