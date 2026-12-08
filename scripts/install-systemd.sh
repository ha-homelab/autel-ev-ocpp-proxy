#!/bin/sh
# Install the proxy as a systemd socket-activated service on a Linux host.
# Review this script first; it writes to /opt and /etc and creates a user.
#
# Usage (as root):
#   sudo scripts/install-systemd.sh
#   sudoedit /etc/ocpp-proxy/ocpp-proxy.env   # set OCPP_UPSTREAM_URL etc.
#   sudo systemctl restart ocpp-proxy.service
set -eu

DIR=$(cd -- "$(dirname -- "$0")/.." && pwd)
PREFIX=${PREFIX:-/opt/ocpp-proxy}
CONF_DIR=${CONF_DIR:-/etc/ocpp-proxy}
SERVICE_USER=${SERVICE_USER:-ocppproxy}

if [ "$(id -u)" -ne 0 ]; then
    echo "run this script as root" >&2
    exit 1
fi

if ! id "$SERVICE_USER" >/dev/null 2>&1; then
    useradd --system --home "$PREFIX" --shell /usr/sbin/nologin "$SERVICE_USER"
fi

install -d -m 0755 "$PREFIX"
install -m 0644 "$DIR/ocpp_proxy.py" "$DIR/selftest.py" "$PREFIX/"

if [ ! -x "$PREFIX/.venv/bin/python" ]; then
    python3 -m venv "$PREFIX/.venv"
    "$PREFIX/.venv/bin/pip" install --quiet --upgrade pip
    "$PREFIX/.venv/bin/pip" install --quiet "websockets==12.0"
fi

install -d -m 0750 -o root -g "$SERVICE_USER" "$CONF_DIR"
if [ ! -f "$CONF_DIR/ocpp-proxy.env" ]; then
    install -m 0640 -o root -g "$SERVICE_USER" "$DIR/.env.example" "$CONF_DIR/ocpp-proxy.env"
    echo "created $CONF_DIR/ocpp-proxy.env - edit OCPP_UPSTREAM_URL before starting"
fi
if [ ! -f "$CONF_DIR/policy.json" ]; then
    install -m 0644 "$DIR/config/policy.example.json" "$CONF_DIR/policy.json"
fi

install -m 0644 "$DIR/systemd/ocpp-proxy.socket" /etc/systemd/system/ocpp-proxy.socket
install -m 0644 "$DIR/systemd/ocpp-proxy.service" /etc/systemd/system/ocpp-proxy.service
systemctl daemon-reload
systemctl enable --now ocpp-proxy.socket

echo
echo "socket enabled. Check:"
echo "  systemctl status ocpp-proxy.socket"
echo "  curl -sS http://127.0.0.1:8080/healthz"
echo "  journalctl -u ocpp-proxy -f"
