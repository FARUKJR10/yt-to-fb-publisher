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
cat > "$HOME/.local/bin/yt-to-fb-publisher" <<EOF
#!/usr/bin/env bash
# Launcher for YT to FB Publisher-Faruk
exec "$(pwd)/.venv/bin/python" "$(pwd)/main.py" "\$@"
EOF
chmod +x "$HOME/.local/bin/yt-to-fb-publisher"

cat > "$HOME/.local/share/applications/yt-to-fb-publisher.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=YT to FB Publisher-Faruk
Comment=YouTube to Facebook auto parts publisher
Exec=$HOME/.local/bin/yt-to-fb-publisher
Icon=video
Terminal=false
Categories=AudioVideo;Video;
EOF

echo ""
echo "Done. Run it with:  yt-to-fb-publisher"
echo "  (or: ./run.sh, or from the applications menu)"
echo "First run: click 'Facebook Login', log in once, 'List my Pages',"
echo "pick your Page — then paste a YouTube link and press START AUTO UPLOAD."
