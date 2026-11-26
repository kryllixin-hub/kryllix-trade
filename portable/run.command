#!/usr/bin/env bash
# Double-click launcher for macOS Finder. Opens in Terminal and starts Kryllix Trade.
cd "$(dirname "$0")" || exit 1
if ! bash ./run.sh; then
  echo
  read -r -p "Press Enter to close this window..." _
fi
