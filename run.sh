#!/usr/bin/env bash
# YT to FB Publisher-Faruk — run the app (uses the project venv).
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -d ".venv" ]; then
    echo "No .venv found — run ./install.sh first."
    exit 1
fi
# Qt WebEngine flags: --disable-gpu avoids GPU-process crashes on old
# Intel graphics (IdeaPad 320); --no-sandbox avoids sandbox failures
# on restricted kernels. The app only ever opens facebook.com, so this
# tradeoff favours "it just runs" over the Chromium sandbox.
export QTWEBENGINE_CHROMIUM_FLAGS="${QTWEBENGINE_CHROMIUM_FLAGS:---no-sandbox --disable-gpu}"
exec .venv/bin/python main.py "$@"
