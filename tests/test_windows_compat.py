"""Windows-compat paths, ffmpeg discovery, and filter escaping.

Runs on Linux (the CI Windows runner is the only place the real
Windows branches execute). Windows-only logic is tested by
monkeypatching config.IS_WINDOWS / SystemRoot / app_base_dir so the
same code paths run here.
"""

import os
import sys
from pathlib import Path

import config
import ffmpeg_cmd
from ffmpeg_cmd import (
    build_cut_command,
    build_thumbnail_command,
    escape_filter_path,
    find_font,
    run_quiet,
    thumbnail_filter,
)


def test_app_base_dir_is_project_root_when_not_frozen():
    assert config.app_base_dir() == Path(config.__file__).resolve().parent


def test_ffmpeg_exe_is_plain_name_on_linux_dev():
    # Unfrozen, no bundled binary next to the source: PATH lookup.
    assert config.ffmpeg_exe() == "ffmpeg"
    assert config.ffprobe_exe() == "ffprobe"


def test_ffmpeg_exe_uses_bundled_binary_when_no_system_ffmpeg(monkeypatch, tmp_path):
    # Linux branch (v1.4.5): the bundled binary is the FALLBACK — it
    # is used only when no system ffmpeg is on PATH. Simulate that
    # with shutil.which returning None.
    fake = tmp_path / "ffmpeg"
    fake.write_bytes(b"fake")
    monkeypatch.setattr(config, "app_base_dir", lambda: tmp_path)
    monkeypatch.setattr(config.shutil, "which", lambda name: None)
    assert config.ffmpeg_exe() == str(fake)
    fake2 = tmp_path / "ffprobe"
    fake2.write_bytes(b"fake")
    assert config.ffprobe_exe() == str(fake2)


def test_ffmpeg_exe_system_ffmpeg_wins_over_bundled(monkeypatch, tmp_path):
    # Linux branch (v1.4.5): when a system ffmpeg is on PATH (the
    # maintained apt build on Kali), it wins over a bundled binary.
    fake = tmp_path / "ffmpeg"
    fake.write_bytes(b"fake")
    monkeypatch.setattr(config, "app_base_dir", lambda: tmp_path)
    monkeypatch.setattr(config.shutil, "which", lambda name: "/usr/bin/" + name)
    assert config.ffmpeg_exe() == "ffmpeg"
    assert config.ffprobe_exe() == "ffprobe"


def test_ffmpeg_exe_windows_branch_prefers_bundled_exe(monkeypatch, tmp_path):
    # Windows branch: the bundled binaries are ffmpeg.exe / ffprobe.exe.
    monkeypatch.setattr(config, "IS_WINDOWS", True)
    fake = tmp_path / "ffmpeg.exe"
    fake.write_bytes(b"fake")
    fake2 = tmp_path / "ffprobe.exe"
    fake2.write_bytes(b"fake")
    monkeypatch.setattr(config, "app_base_dir", lambda: tmp_path)
    assert config.ffmpeg_exe() == str(fake)
    assert config.ffprobe_exe() == str(fake2)


def test_ffmpeg_exe_found_in_internal_folder(monkeypatch, tmp_path):
    # PyInstaller 6 one-folder layout: extra binaries live in the
    # bundle's _internal subfolder, not next to the EXE.
    monkeypatch.setattr(config, "IS_WINDOWS", True)
    internal = tmp_path / "_internal"
    internal.mkdir()
    fake = internal / "ffmpeg.exe"
    fake.write_bytes(b"fake")
    monkeypatch.setattr(config, "app_base_dir", lambda: tmp_path)
    assert config.ffmpeg_exe() == str(fake)


def test_ffmpeg_exe_found_via_meipass(monkeypatch, tmp_path):
    # One-file layout: sys._MEIPASS is the extraction dir.
    monkeypatch.setattr(config, "IS_WINDOWS", True)
    fake = tmp_path / "ffmpeg.exe"
    fake.write_bytes(b"fake")
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    monkeypatch.setattr(config, "app_base_dir", lambda: tmp_path / "elsewhere")
    assert config.ffmpeg_exe() == str(fake)


def test_cut_command_uses_plain_ffmpeg_on_linux():
    assert build_cut_command("in.mp4", 0, 60, "center", "out.mp4")[0] == "ffmpeg"


def test_thumbnail_command_uses_plain_ffmpeg_on_linux():
    assert build_thumbnail_command("t.jpg", 1, "o.jpg")[0] == "ffmpeg"


def test_escape_filter_path_windows_drive():
    # Backslashes -> slashes, drive colon escaped (ffmpeg filter
    # parser treats ':' as an option separator).
    assert (
        escape_filter_path(r"C:\Windows\Fonts\arialbd.ttf")
        == "C\\:/Windows/Fonts/arialbd.ttf"
    )


def test_escape_filter_path_linux_unchanged():
    p = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    assert escape_filter_path(p) == p


def test_thumbnail_filter_escapes_windows_font_path():
    vf = thumbnail_filter(2, r"C:\Windows\Fonts\arialbd.ttf")
    assert "fontfile='C\\:/Windows/Fonts/arialbd.ttf'" in vf
    assert "Part 2" in vf


def test_thumbnail_filter_linux_font_unchanged():
    vf = thumbnail_filter(2)
    assert "fontfile='/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf'" in vf


def test_find_font_linux_returns_existing_or_none():
    # On this VM the DejaVu path may or may not exist — either way the
    # result must be an existing file or None, never a missing path.
    font = find_font()
    assert font is None or Path(font).is_file()


def test_find_font_windows_picks_arial_bold(monkeypatch, tmp_path):
    fonts = tmp_path / "Fonts"
    fonts.mkdir()
    (fonts / "arialbd.ttf").write_bytes(b"fake")
    (fonts / "arial.ttf").write_bytes(b"fake")
    monkeypatch.setattr(ffmpeg_cmd, "IS_WINDOWS", True)
    monkeypatch.setenv("SystemRoot", str(tmp_path))
    assert find_font() == str(fonts / "arialbd.ttf")


def test_find_font_windows_falls_back_to_arial(monkeypatch, tmp_path):
    fonts = tmp_path / "Fonts"
    fonts.mkdir()
    (fonts / "arial.ttf").write_bytes(b"fake")
    monkeypatch.setattr(ffmpeg_cmd, "IS_WINDOWS", True)
    monkeypatch.setenv("SystemRoot", str(tmp_path))
    assert find_font() == str(fonts / "arial.ttf")


def test_find_font_windows_none_when_no_fonts(monkeypatch, tmp_path):
    monkeypatch.setattr(ffmpeg_cmd, "IS_WINDOWS", True)
    monkeypatch.setenv("SystemRoot", str(tmp_path))
    assert find_font() is None


def test_run_quiet_runs_command():
    res = run_quiet(
        [sys.executable, "-c", "print('ok')"],
        capture_output=True, text=True, check=True,
    )
    assert res.stdout.strip() == "ok"


def test_ydl_opts_no_ffmpeg_location_on_linux_dev(monkeypatch, tmp_path):
    import downloader

    # No bundled ffmpeg next to the source on this VM.
    assert "ffmpeg_location" not in downloader.build_ydl_opts(tmp_path)


def test_ydl_opts_points_at_bundled_ffmpeg(monkeypatch, tmp_path):
    import downloader

    # Windows branch: a bundled ffmpeg.exe next to the EXE.
    monkeypatch.setattr(config, "IS_WINDOWS", True)
    (tmp_path / "ffmpeg.exe").write_bytes(b"fake")
    monkeypatch.setattr(config, "app_base_dir", lambda: tmp_path)
    opts = downloader.build_ydl_opts(tmp_path)
    assert opts["ffmpeg_location"] == str(tmp_path)


def test_linux_config_dirs_unchanged():
    # Linux behaviour is untouched: XDG paths (or ~/.config / ~/.cache).
    import os

    assert not config.IS_WINDOWS
    expected_config = Path(
        os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")
    ) / config.APP_SLUG
    expected_cache = Path(
        os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")
    ) / config.APP_SLUG
    assert config.CONFIG_DIR == expected_config
    assert config.CACHE_DIR == expected_cache
