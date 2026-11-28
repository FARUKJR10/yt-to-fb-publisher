#!/usr/bin/env bash
# YT to FB Publisher-Faruk — installer for Debian/Kali Linux.
# Creates a venv, installs dependencies, checks ffmpeg, and installs a
# desktop launcher so the app appears in your applications menu.
# Safe to run again to repair/upgrade the install.
set -euo pipefail
cd "$(dirname "$0")"

echo "== YT to FB Publisher-Faruk — install =="

# 1. System tools -------------------------------------------------------
if ! command -v ffmpeg >/dev/null 2>&1 || ! command -v ffprobe >/dev/null 2>&1; then
    echo "ffmpeg/ffprobe not found — installing (needs sudo)..."
    sudo apt-get update -qq
    sudo apt-get install -y -qq ffmpeg
fi
if ! command -v python3 >/dev/null 2>&1; then
    echo "ERROR: python3 is required (Debian/Kali: sudo apt-get install python3 python3-venv)"
    exit 1
fi
# 1b. Qt WebEngine system libraries — the pip PySide6-WebEngine needs
# these at RUNTIME. Without them the embedded browser can crash on
# first use (e.g. when Start opens the Facebook window). Non-fatal if
# the install fails: the app still starts, but the browser may crash.
echo "Installing Qt WebEngine system libraries (needs sudo)..."
sudo apt-get install -y -qq libnss3 libnspr4 libasound2 libatk1.0-0 libatk-bridge2.0-0 libcups2 libdrm2 libxcomposite1 libxdamage1 libxrandr2 libgbm1 libpango-1.0-0 libcairo2 libxkbcommon0 libegl1 libgl1 libxcb1 2>/dev/null || echo "WARNING: some WebEngine system libraries could not be installed — the built-in browser may crash; the app log will say more."
python3 -c "import venv" 2>/dev/null || {
    echo "python3-venv missing — installing (needs sudo)..."
    sudo apt-get install -y -qq python3-venv python3-full
}

# 2. Virtual environment -----------------------------------------------
if [ ! -d ".venv" ]; then
    echo "Creating virtual environment (.venv)..."
    python3 -m venv .venv
fi
export TMPDIR="${TMPDIR:-$HOME/.tmp-pip}"
mkdir -p "$TMPDIR"

echo "Installing Python dependencies (PySide6, yt-dlp, requests)..."
.venv/bin/pip install --no-cache-dir -q --upgrade pip
.venv/bin/pip install --no-cache-dir -q -r requirements.txt

# 3. Verify --------------------------------------------------------------
.venv/bin/python -c "import PySide6, yt_dlp, requests; print('deps OK: PySide6', PySide6.__version__)"
ffmpeg -version | head -1

# 4. Launcher ------------------------------------------------------------
mkdir -p "$HOME/.local/bin" "$HOME/.local/share/applications"
# The launcher runs run.sh and, if the app exits non-zero (a crash),
# prints the log path and waits — so a crash from the applications
# menu is visible instead of vanishing silently.
cat > "$HOME/.local/bin/yt-to-fb-publisher" <<EOF
#!/usr/bin/env bash
# Launcher for YT to FB Publisher-Faruk
"$(pwd)/run.sh" "\$@"
code=\$?
if [ \$code -ne 0 ]; then
    echo ""
    echo "The app exited with code \$code (it may have crashed)."
    echo "Crash + activity log: \$HOME/.config/yt-to-fb-publisher/app.log"
    read -rp "Press Enter to close this window..."
fi
exit \$code
EOF
chmod +x "$HOME/.local/bin/yt-to-fb-publisher"

cat > "$HOME/.local/share/applications/yt-to-fb-publisher.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=YT to FB Publisher-Faruk
Comment=YouTube to Facebook auto parts publisher
Exec=$HOME/.local/bin/yt-to-fb-publisher
Icon=video
Terminal=true
Categories=AudioVideo;Video;
EOF

echo ""
echo "Done. Run it with:  yt-to-fb-publisher"
echo "  (or: ./run.sh, or from the applications menu)"
echo "First run: click 'Facebook Login', log in once, 'List my Pages',"
echo "pick your Page — then paste a YouTube link and press START AUTO UPLOAD."
