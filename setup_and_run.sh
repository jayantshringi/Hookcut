#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"
echo "============================================"
echo "  Hookcut - One-Click Setup & Launcher"
echo "============================================"

if ! command -v ffmpeg >/dev/null 2>&1; then
  echo "ERROR: ffmpeg not found. Install it first (macOS: brew install ffmpeg | Ubuntu: sudo apt install ffmpeg)."
  exit 1
fi

if ! command -v node >/dev/null 2>&1; then
  echo "ERROR: Node.js 20+ not found. Install it from https://nodejs.org/ and re-run."
  exit 1
fi

if [ ! -x "venv/bin/python" ]; then
  echo "Creating Python virtual environment..."
  PY_BIN=""
  for cand in python3.12 python3.11 python3.10 python3; do
    if command -v "$cand" >/dev/null 2>&1; then
      PY_BIN="$cand"
      break
    fi
  done
  if [ -z "$PY_BIN" ]; then
    echo "ERROR: Python 3.10-3.12 not found."
    exit 1
  fi
  "$PY_BIN" -m venv venv
  venv/bin/python -m pip install --upgrade pip
  venv/bin/pip install -r requirements.txt
fi

if [ ! -d "node_modules" ]; then
  echo "Installing frontend packages..."
  npm install
fi

if [ ! -f ".env" ] && [ -f ".env.example" ]; then
  cp .env.example .env
fi

echo "Starting Hookcut at http://localhost:5173 ..."
(sleep 3 && (open http://localhost:5173 >/dev/null 2>&1 || xdg-open http://localhost:5173 >/dev/null 2>&1 || true)) &
npm run dev
