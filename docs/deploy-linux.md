# Deploy on a plain Linux or macOS computer

No container, no orchestration: a virtual environment and the Python file.

## Foreground run (any machine, good for a first test)

```sh
git clone https://github.com/ha-homelab/autel-ev-ocpp-proxy.git
cd autel-ev-ocpp-proxy
scripts/run-foreground.sh --help
OCPP_UPSTREAM_URL=wss://csms.example.com/ocpp \
OCPP_SHADOW_URL=ws://homeassistant.local:9000 \
OCPP_SHADOW_CPID=garage_charger \
  scripts/run-foreground.sh
```

`scripts/run-foreground.sh` creates `.venv` and installs `websockets==12.0` on
first use. Equivalent manual steps:

```sh
python3 -m venv .venv
.venv/bin/pip install websockets==12.0
.venv/bin/python ocpp_proxy.py --upstream-url wss://csms.example.com/ocpp
```

On macOS the same commands work; for a permanent installation use a
LaunchAgent or run it in Docker instead of systemd.

## systemd, socket activated (Linux server)

Socket activation matters: the listening socket belongs to systemd, so a
restart does not leave a window where the port refuses connections.

```sh
git clone https://github.com/ha-homelab/autel-ev-ocpp-proxy.git
cd autel-ev-ocpp-proxy
sudo scripts/install-systemd.sh
```

The script

1. creates the system user `ocppproxy`,
2. copies the code to `/opt/ocpp-proxy` and builds `/opt/ocpp-proxy/.venv`,
3. creates `/etc/ocpp-proxy/ocpp-proxy.env` (from `.env.example`, mode 0640)
   and `/etc/ocpp-proxy/policy.json`,
4. installs `ocpp-proxy.socket` and `ocpp-proxy.service`, then enables the
   socket only — the service starts on the first connection.

Edit the settings and reload:

```sh
sudoedit /etc/ocpp-proxy/ocpp-proxy.env
sudo systemctl restart ocpp-proxy.service
systemctl status ocpp-proxy.socket ocpp-proxy.service
curl -sS http://127.0.0.1:8080/healthz
journalctl -u ocpp-proxy -f
```

### Run as root on port 80 (transparent replacement)

Keep the service running as `ocppproxy` and let systemd own the privileged
port:

1. `systemd/ocpp-proxy.socket`: `ListenStream=0.0.0.0:80`
2. `OCPP_PORT=80` in `/etc/ocpp-proxy/ocpp-proxy.env` (only used for the log
   and the health check; the fd comes from systemd)
3. `sudo systemctl daemon-reload && sudo systemctl restart ocpp-proxy.socket`

No `CAP_NET_BIND_SERVICE` is needed: systemd opens the socket.

### Without socket activation

Delete `Requires=ocpp-proxy.socket` from the unit, run `systemctl disable
ocpp-proxy.socket`, and let the process bind the port itself (`OCPP_PORT=8080`
or `80` with `AmbientCapabilities=CAP_NET_BIND_SERVICE`).

## systemd, check the clean stop

```sh
sudo systemctl stop ocpp-proxy.service
journalctl -u ocpp-proxy -n 5
sudo systemctl show -p ExecMainStatus -p Result ocpp-proxy.service
```

Expected: `stop requested; closing sessions with code 1001` and
`Result=success` within about two seconds. A `Failed with result 'timeout'`
would mean the process did not exit within `TimeoutStopSec` — that is the
symptom the bounded shutdown in this proxy exists to prevent.

## Verify the install

```sh
curl -sS http://127.0.0.1:8080/healthz               # ok
ss -ltnp | grep 8080                                  # listener present
journalctl -u ocpp-proxy | grep "upstream connected"  # after the charger connects
```
