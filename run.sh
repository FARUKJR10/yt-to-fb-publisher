#!/usr/bin/env bash
# YT to FB Publisher-Faruk — run the app (uses the project venv).
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -d ".venv" ]; then
    echo "No .venv found — run ./install.sh first."
    exit 1
fi
exec .venv/bin/python main.py "$@"
