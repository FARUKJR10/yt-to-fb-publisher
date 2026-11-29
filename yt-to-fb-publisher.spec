# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec - YT to FB Publisher-Faruk, Windows EXE (one-folder).

One-folder (not one-file): Qt WebEngine + QtMultimedia are far more
reliable as a folder of files than packed into a single EXE (no
extract-on-start, no temp-dir WebEngine profile problems). The CI
workflow zips the dist folder; the owner unzips it on Windows 10 and
double-clicks the EXE inside - ffmpeg.exe + ffprobe.exe sit inside
the bundle's _internal folder and the app finds them automatically
(see config.ffmpeg_exe).

Build (CI only - PyInstaller cannot cross-compile from Linux):
    pyinstaller --clean --noconfirm yt-to-fb-publisher.spec

ffmpeg.exe + ffprobe.exe must be in ./ffmpeg/ before building (the CI
workflow downloads the gyan.dev release-essentials zip for that).
"""

from pathlib import Path

from PyInstaller.utils.hooks import collect_all

SPEC_DIR = Path(SPECPATH)  # noqa: F821 - provided by PyInstaller

# Fail loudly without ffmpeg: an EXE that cannot cut parts is worse
# than a failed build.
FFMPEG_DIR = SPEC_DIR / "ffmpeg"
for _name in ("ffmpeg.exe", "ffprobe.exe"):
    if not (FFMPEG_DIR / _name).is_file():
        raise SystemExit(
            "Missing %s - download the gyan.dev ffmpeg "
            "release-essentials zip and copy ffmpeg.exe + ffprobe.exe "
            "into ./ffmpeg/ first (see .github/workflows/build-windows-exe.yml)."
            % (FFMPEG_DIR / _name)
        )

# Fail loudly without the LUTs too: an EXE missing them would silently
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
    binaries=[
        (str(FFMPEG_DIR / "ffmpeg.exe"), "."),
        (str(FFMPEG_DIR / "ffprobe.exe"), "."),
    ]
    + yt_dlp_binaries,
    datas=yt_dlp_datas
    + [
        # v1.4 colour-grading presets — config.luts_dir() finds them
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
    # Windowed app: no black console window behind the UI.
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
