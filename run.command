#!/bin/bash
# AYT ATM — macOS launcher (double-click in Finder)
cd "$(dirname "$0")" || exit 1

PY=""
for c in python3 /Library/Frameworks/Python.framework/Versions/3.11/bin/python3 /usr/bin/python3; do
  if command -v "$c" >/dev/null 2>&1; then PY="$c"; break; fi
done
if [ -z "$PY" ]; then
  echo "Python 3 is required: https://www.python.org/downloads/"
  read -r -p "Press Enter to close…" _
  exit 1
fi

echo "Starting AYT ATM (Ctrl+C to stop)…"
exec "$PY" AYT_ATM.py "$@"
