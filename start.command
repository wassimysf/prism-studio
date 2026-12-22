#!/bin/bash
# Start PRISM Studio on this Mac or Linux computer. Double-click it, or run: ./start.command
set -euo pipefail
cd "$(dirname "$0")"

python=""
for candidate in python3.13 python3.12 python3.11 python3; do
  if command -v "$candidate" >/dev/null && "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
    python="$candidate"
    break
  fi
done
if [ -z "$python" ]; then
  echo "PRISM Studio needs Python 3.11 or newer. Install it from https://www.python.org/downloads/ and try again."
  exit 1
fi

# Install on first use and after an update.
stamp=".venv/.installed-$(cksum < requirements.lock | cut -d' ' -f1)"
if [ ! -f "$stamp" ]; then
  echo "Installing PRISM Studio (only needed once)..."
  "$python" -m venv .venv
  .venv/bin/python -m pip install --quiet --disable-pip-version-check --require-hashes --no-deps -r requirements.lock
  .venv/bin/python -m pip install --quiet --disable-pip-version-check --no-deps -e .
  touch "$stamp"
fi
exec .venv/bin/prism-studio serve --open --find-port
