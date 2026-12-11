#!/usr/bin/env sh
# Start the lightweight server on macOS / Linux. Settings come from w2s.env in the project folder.
cd "$(dirname "$0")/../.." || exit 1
if [ -f w2s.env ]; then
  set -a
  . ./w2s.env
  set +a
fi
PYTHON=python3
[ -x .venv/bin/python ] && PYTHON=.venv/bin/python
exec "$PYTHON" -m watchlist2streaming.web "$@"
