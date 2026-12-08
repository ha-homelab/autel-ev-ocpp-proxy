#!/bin/sh
# Run the proxy in the foreground with a local virtual environment.
# Usage: scripts/run-foreground.sh [--port 8080] [--debug] ...
set -eu

DIR=$(cd -- "$(dirname -- "$0")/.." && pwd)
VENV=${VENV:-"$DIR/.venv"}

if [ ! -x "$VENV/bin/python" ]; then
    python3 -m venv "$VENV"
    "$VENV/bin/pip" install --quiet --upgrade pip
    "$VENV/bin/pip" install --quiet "websockets==12.0"
fi

exec "$VENV/bin/python" "$DIR/ocpp_proxy.py" "$@"
