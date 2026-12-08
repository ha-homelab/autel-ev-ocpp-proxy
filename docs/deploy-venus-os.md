# Victron Venus OS (Cerbo GX, Pi running Venus OS)

Venus OS is a read-only firmware with a runit service manager and a persistent
`/data` partition. The proxy is a small Python service and fits comfortably on
a Cerbo GX next to the rest of the Victron stack (VRM, dbus services, Node-RED
on larger devices).

## What you get

- `com.victronenergy.*` services (vehicle, charger) keep running untouched.
- The OCPP traffic of the charge point is mirrored to Home Assistant while the
  vendor CSMS keeps owning the session.
- The OCPP endpoint is a single setting you can keep next to the rest of the
  Victron configuration, which is also what the `dbus-ev` bridge exposes
  (see [INTEGRATION-dbus-ev.md](INTEGRATION-dbus-ev.md)).

## Requirements

- Venus OS v3.30 or newer with Python 3 (`python3 --version` on the device).
- The device must reach the CSMS over HTTPS/WSS and Home Assistant over the
  LAN.
- `websockets==12.0`. If `python3 -m venv` is unavailable on your build, the
  install script falls back to `pip --target /data/ocpp-proxy/python`.
  Offline devices: copy a `websockets` wheel to the device and install from it.

## Install

```sh
# from your workstation
scp -r autel-ev-ocpp-proxy root@cerbo:/data/
ssh root@cerbo
cd /data/autel-ev-ocpp-proxy
sh scripts/venus-os-install.sh
vi /data/ocpp-proxy/env          # OCPP_UPSTREAM_URL, OCPP_SHADOW_URL, OCPP_SHADOW_CPID
```

The script installs to `/data/ocpp-proxy`, creates a runit service at
`/data/ocpp-proxy/service`, links it to `/service/ocpp-proxy` and adds the link
to `/data/rc.local` so it comes back after a reboot.

Start and inspect:

```sh
svc -u /service/ocpp-proxy
svstat /service/ocpp-proxy
tail -f /var/log/ocpp-proxy/current
```

Health check:

```sh
curl -sS http://127.0.0.1:8080/healthz
```

## Service management

Venus OS uses runit, not systemd:

```sh
svc -d /service/ocpp-proxy    # stop
svc -u /service/ocpp-proxy    # start
svc -t /service/ocpp-proxy    # restart
svstat /service/ocpp-proxy    # status and uptime
```

If the service dies, runit restarts it immediately; the charge point's
reconnect timer is the only remaining delay.

## Updating and firmware upgrades

```sh
cd /data/autel-ev-ocpp-proxy && git pull
sh scripts/venus-os-install.sh   # copies the new ocpp_proxy.py, keeps /data/ocpp-proxy/env
svc -t /service/ocpp-proxy
```

A Venus OS firmware update can replace the system Python and its packages.
After every update run:

```sh
python3 --version
/data/ocpp-proxy/venv/bin/python -c "import websockets; print(websockets.__version__)"
curl -sS http://127.0.0.1:8080/healthz
```

If the dependency is gone, re-run the install script; it rebuilds the
environment without touching your `env` file.

## Resource use

- RAM: about 25-35 MB (mostly Python itself).
- CPU: negligible; traffic is a few frames per 30 seconds plus heartbeats.
- Flash writes: none. Logs are in `/var/log` (a tmpfs on many builds) and the
  proxy keeps no state on disk.

## Inline gateway on a Venus device

A Cerbo has two Ethernet ports (or one plus Wi-Fi). Using it as the router
between a charger and the internet is possible, but Venus OS is not a general
purpose router: use the Pi guide's nftables rules only if you already manage
firewall rules on that device, and remember that a Venus OS update may replace
the firewall configuration. A dedicated Raspberry Pi gateway
([deploy-raspberry-pi.md](deploy-raspberry-pi.md)) is the safer choice; keep
the Venus device as the place where the Victron services and the OCPP endpoint
setting live.
