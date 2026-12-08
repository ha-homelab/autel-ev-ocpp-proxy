#!/bin/sh
# Best-effort install on a Victron Venus OS device (Cerbo GX, Raspberry Pi
# running Venus OS). Review before running; this writes to /data and /service.
#
# Venus OS keeps / read-only, so everything lives under /data:
#   /data/ocpp-proxy/            application and virtual environment
#   /data/ocpp-proxy/env         OCPP_* settings
#   /service/ocpp-proxy          runit service (symlink into /data)
#
# After a firmware update, re-check python3 and reinstall dependencies.
set -eu

DIR=$(cd -- "$(dirname -- "$0")/.." && pwd)
TARGET=${TARGET:-/data/ocpp-proxy}

install -d -m 0755 "$TARGET"
install -m 0644 "$DIR/ocpp_proxy.py" "$DIR/selftest.py" "$TARGET/"

if [ ! -x "$TARGET/venv/bin/python" ]; then
    if python3 -m venv "$TARGET/venv" 2>/dev/null; then
        "$TARGET/venv/bin/pip" install --quiet "websockets==12.0"
    else
        # Some Venus OS builds ship python without ensurepip; install the
        # package into a private target directory instead.
        echo "venv unavailable, installing into $TARGET/python" >&2
        install -d "$TARGET/python"
        python3 -m pip install --quiet --target "$TARGET/python" "websockets==12.0" \
            || { echo "pip is unavailable; copy a websockets wheel to the device" >&2; exit 1; }
    fi
fi

if [ ! -f "$TARGET/env" ]; then
    install -m 0600 "$DIR/.env.example" "$TARGET/env"
    echo "created $TARGET/env - edit OCPP_UPSTREAM_URL before starting"
fi

RUN_DIR="$TARGET/service"
install -d -m 0755 "$RUN_DIR"
cat > "$RUN_DIR/run" <<RUN
#!/bin/sh
set -eu
. "$TARGET/env" 2>/dev/null || true
export OCPP_PORT=\${OCPP_PORT:-8080}
exec 2>&1
if [ -x "$TARGET/venv/bin/python" ]; then
    exec "$TARGET/venv/bin/python" "$TARGET/ocpp_proxy.py"
fi
exec env PYTHONPATH="$TARGET/python" python3 "$TARGET/ocpp_proxy.py"
RUN
chmod 0755 "$RUN_DIR/run"

ln -sfn "$RUN_DIR" /service/ocpp-proxy

# /data/rc.local re-creates /service links after a reboot.
RC=/data/rc.local
if [ ! -f "$RC" ]; then
    printf '#!/bin/sh\n' > "$RC"
    chmod 0755 "$RC"
fi
if ! grep -q 'ocpp-proxy' "$RC"; then
    printf 'ln -sfn %s /service/ocpp-proxy\n' "$RUN_DIR" >> "$RC"
fi

svc -u /service/ocpp-proxy 2>/dev/null || true
echo "installed; check with: svstat /service/ocpp-proxy && tail -f /var/log/ocpp-proxy/current"
