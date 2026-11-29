# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec - YT to FB Publisher-Faruk, Linux build (one-folder).

Same one-folder layout as the Windows build (yt-to-fb-publisher.spec):
Qt WebEngine + QtMultimedia are far more reliable as a folder of files
than packed into a single binary. The CI workflow zips the dist
folder; the owner unzips it on Kali and runs the binary inside.

Linux differences from the Windows spec:
* No ffmpeg is bundled. config.ffmpeg_exe() prefers the SYSTEM
  ffmpeg on Linux (v1.4.5) - on Kali it is the maintained apt build,
  and install.sh installs it. A bundled ffmpeg in the app folder is
  only the fallback, so the spec does not require ./ffmpeg/ to exist.
* Built on ubuntu-22.04 in CI (see build-linux.yml), NOT
  ubuntu-latest: its older glibc (2.35) lets the binary start on
  Kali/Debian bookworm and newer; a 24.04 build (glibc 2.39) can
  refuse to start on older Debian-based systems.

Build (CI only - PyInstaller cannot cross-compile):
    pyinstaller --clean --noconfirm yt-to-fb-publisher-linux.spec
"""

from pathlib import Path

from PyInstaller.utils.hooks import collect_all

SPEC_DIR = Path(SPECPATH)  # noqa: F821 - provided by PyInstaller

# Fail loudly without the LUTs: a build missing them would silently
# lose the Vivid/Cinematic grading presets (v1.4).
LUTS_DIR = SPEC_DIR / "luts"
for _lut in ("vivid.cube", "cinematic.cube", "warm.cube", "cool.cube"):
    if not (LUTS_DIR / _lut).is_file():
        raise SystemExit("Missing LUT %s - run luts/generate_luts.py first." % (LUTS_DIR / _lut))

# yt-dlp loads its extractors dynamically - collect the whole package
# (submodules + data) so no extractor is missing at runtime.
yt_dlp_datas, yt_dlp_binaries, yt_dlp_hiddenimports = collect_all("yt_dlp")

block_cipher = None

a = Analysis(
    [str(SPEC_DIR / "main.py")],
    pathex=[str(SPEC_DIR)],
    binaries=[] + yt_dlp_binaries,
    datas=yt_dlp_datas
    + [
        # v1.4 colour-grading presets - config.luts_dir() finds them
        # in _internal/luts in the one-folder bundle.
        (str(LUTS_DIR), "luts"),
    ],
    hiddenimports=[
        # WebEngine (Facebook browser + preview player) and
        # QtMultimedia (per-part clip player) are imported lazily in
        # try/except blocks - list them explicitly so PyInstaller
        # cannot miss them.
        "PySide6.QtWebEngineCore",
        "PySide6.QtWebEngineWidgets",
        "PySide6.QtMultimedia",
        "PySide6.QtMultimediaWidgets",
        "yt_dlp",
        "requests",
    ]
    + yt_dlp_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="YT to FB Publisher-Faruk",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    # UPX breaks Qt WebEngine - never enable it for this app.
    upx=False,
    # No console window: the app is a GUI (same as the Windows build).
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="YT to FB Publisher-Faruk",
)
