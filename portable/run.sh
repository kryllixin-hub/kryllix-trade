#!/usr/bin/env bash
# Kryllix Trade - portable launcher for macOS and Linux.
cd "$(dirname "$0")" || exit 1

# Keep all data (database, settings) inside this folder so it can be moved or copied.
export KRYLLIX_DATA_DIR="${KRYLLIX_DATA_DIR:-$PWD/data}"

find_python() {
  for candidate in python3 python3.14 python3.13 python3.12 python3.11 python3.10 \
      /opt/homebrew/bin/python3 /usr/local/bin/python3 python; do
    if command -v "$candidate" >/dev/null 2>&1 &&
       "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
      command -v "$candidate"
      return 0
    fi
  done
  return 1
}

if ! PYTHON="$(find_python)"; then
  echo "Kryllix Trade needs Python 3.10 or newer, which was not found."
  echo "Install it from https://www.python.org/downloads/ or with:  brew install python"
  echo "Then run this launcher again."
  exit 1
fi

echo "Starting Kryllix Trade $(cat version.txt 2>/dev/null) with $PYTHON"
echo "Your browser opens automatically. Press Ctrl+C here (or use Stop app in the page) to quit."
exec "$PYTHON" app.py
