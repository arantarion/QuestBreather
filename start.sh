#!/usr/bin/env bash
# Weekend Game Picker - Linux/macOS launcher. First run sets up a Python environment.
#   ./start.sh               start and open the browser
#   ./start.sh --no-browser  start without opening a browser
set -euo pipefail
cd "$(dirname "$0")"

PY="${PYTHON:-python3}"
if ! command -v "$PY" >/dev/null 2>&1; then
  echo "Python 3.10+ is required (e.g. 'sudo apt install python3 python3-venv')." >&2
  exit 1
fi

# A Windows virtualenv (.venv\Scripts) can't run here, e.g. when the folder was copied from Windows or lives on a
# shared drive: use a separate one so start.bat keeps working there.
VENV=".venv"
[ -d ".venv/Scripts" ] && VENV=".venv-posix"

if [ ! -x "$VENV/bin/python" ]; then
  echo "Setting up Python environment in $VENV ..."
  if ! "$PY" -m venv "$VENV"; then
    echo "Could not create a virtualenv. On Debian/Ubuntu: sudo apt install python3-venv" >&2
    exit 1
  fi
  "$VENV/bin/python" -m pip install --disable-pip-version-check -q -r requirements.txt
fi

exec "$VENV/bin/python" app.py "$@"
