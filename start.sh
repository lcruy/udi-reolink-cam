#!/usr/bin/env bash
set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

if [ -x "./venv/bin/python3" ]; then
  exec ./venv/bin/python3 reolink_server.py
fi

exec python3 reolink_server.py
