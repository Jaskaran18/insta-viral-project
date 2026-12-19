#!/usr/bin/env bash
# MusicIntel setup for macOS/Linux. Run from the musicintel folder.
set -euo pipefail
python3 -m venv .venv
./.venv/bin/pip install --upgrade pip
./.venv/bin/pip install -r requirements.txt
command -v ffmpeg >/dev/null || echo "FFmpeg not found: brew install ffmpeg  |  sudo apt install ffmpeg"
[ -f .env ] || { cp .env.example .env; echo "Created .env - add your keys."; }
./.venv/bin/python main.py init-db
./.venv/bin/python -m pytest
echo "Start: ./.venv/bin/python main.py serve  ->  http://127.0.0.1:8000"
