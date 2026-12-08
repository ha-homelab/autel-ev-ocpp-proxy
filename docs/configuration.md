# Configuration

All settings come from `OCPP_*` environment variables. Every variable has a
matching command line flag and the flag wins; for the boolean flags the
environment variable supplies the default, so `--allow-remote` present means
enabled.

`python3 ocpp_proxy.py --help` prints the same list.

## Settings

| Variable | Flag | Default | Meaning |
|---|---|---|---|
| `OCPP_BIND` | `--bind` | `0.0.0.0` | Address the charge point connects to. Use `127.0.0.1` behind a reverse proxy. |
| `OCPP_PORT` | `--port` | `8080` | Port to listen on. Use `80` when the proxy replaces the CSMS address the charger is configured with. |
| `OCPP_UPSTREAM_URL` | `--upstream-url` | *required* | `ws://` or `wss://` URL of the CSMS that owns charging. The charge point's own path is appended (see below). |
| `OCPP_UPSTREAM_HOSTS` | `--upstream-hosts` | empty | Optional comma separated `host[:port]` list. When set, the proxy connects to these addresses instead of resolving `OCPP_UPSTREAM_URL`'s host, while keeping the URL's host name in the request and in TLS verification. |
| `OCPP_SHADOW_URL` | `--shadow-url` | empty | `ws://` or `wss://` base URL of the observer CSMS (Home Assistant). Empty disables the mirror: the proxy becomes a plain relay. |
| `OCPP_SHADOW_CPID` | `--shadow-cpid` | sanitized charge point path | Charge point id presented to the observer. Must match `^[0-9a-z_]+$` for Home Assistant. |
| `OCPP_POLICY` | `--policy` | `idle-only` | Command arbitration: `idle-only`, `monitor`, `open`. |
| `OCPP_POLICY_FILE` | `--policy-file` | empty | Path to a JSON policy document, reloaded when its modification time changes (checked every 10 s). |
| `OCPP_ALLOW_REMOTE` | `--allow-remote` | `false` | Allow the observer to send `RemoteStartTransaction`/`RemoteStopTransaction`. |
| `OCPP_COOLDOWN` | `--cooldown` | `60` | Minimum seconds between two `Reset`, `UnlockConnector` or `UpdateFirmware` commands from the observer. |
| `OCPP_ID_PREFIX` | `--id-prefix` | `h-` | Prefix added to OCPP message ids sent to the observer, so its replies can never be confused with the charge point's. |
| `OCPP_HEALTH_PATH` | `--health-path` | `/healthz` | Path answered with `200 ok` for probes. |
| `OCPP_STATE_PATH` | `--state-path` | `/state` | Path answered with the session as JSON: `idle`, `transactionId`, `chargePoint`, `upstream`, `shadow`, `shadowDropped`, `shadowBuffered`. `image-follow` reads it to wait for the end of a transaction; the last two report observer frames lost while the queue was full and frames still waiting. |
| `OCPP_SNAPSHOT_PATH` | `--snapshot-path` | `/snapshot` | Path answered with the session state plus `status`, `statusUpdatedAt`, `meter` (last value per measurand) and `meterUpdatedAt`. A device on the same network reads it without internet or Home Assistant; `/state` is unchanged. |
| `OCPP_DEBUG` | `--debug` | `false` | `DEBUG` logging, including the `websockets` library's per-connection lines. |

## Upstream URL and path

The charge point connects to `ws://proxy:<port>/<charge-point-id>`. The proxy
connects to:

```
OCPP_UPSTREAM_URL                              charge point path
wss://csms.example.com                         /EXAMPLE-CP-1
    -> wss://csms.example.com:443/EXAMPLE-CP-1

wss://csms.example.com/ocpp                    /EXAMPLE-CP-1
    -> wss://csms.example.com:443/ocpp/EXAMPLE-CP-1
```

Port defaults to 80 for `ws://` and 443 for `wss://`. Query strings on the
configured URL are preserved.

`OCPP_UPSTREAM_HOSTS` exists for inline gateways: when DNS is unreliable or
the CSMS uses several addresses, pin the TCP targets (`10.0.0.10`,
`10.0.0.11:8443`, `[2001:db8::1]:443`). The host name from
`OCPP_UPSTREAM_URL` is still used for the `Host` header and for TLS SNI, so
certificate verification keeps working.

## Shadow URL

`OCPP_SHADOW_URL` is a base URL; the proxy appends `/<cpid>`:

```
OCPP_SHADOW_URL=ws://homeassistant.local:9000
OCPP_SHADOW_CPID=garage_charger
    -> ws://homeassistant.local:9000/garage_charger
```

Without `OCPP_SHADOW_CPID` the proxy sanitizes the charge point's own path:
`/EXAMPLE-CP-1` becomes `example_cp_1` (Home Assistant accepts only
`^[0-9a-z_]+$`).

## Policy

Modes:

| Mode | Reads | Configuration changes | Remote start/stop | Reset / Unlock / UpdateFirmware |
|---|---|---|---|---|
| `idle-only` (default) | allowed | only while no transaction runs | refused | allowed while idle, once per cooldown |
| `monitor` | allowed | refused | refused | refused |
| `open` | allowed | allowed | allowed | allowed (still logged) |

"Reads" are `GetConfiguration`, `GetDiagnostics`, `GetLocalListVersion`,
`GetCompositeSchedule`, `DataTransfer`, `TriggerMessage` and `Heartbeat`.

A transaction counts as running from `StartTransaction` (or the first
`MeterValues` that carries a transaction id) until `StopTransaction` or a
`StatusNotification` reporting `Available`. While it runs, the upstream CSMS
owns the session and configuration changes from the observer are refused with
`Rejected`.

### Policy file

```json
{
  "mode": "idle-only",
  "allow_remote": false,
  "cooldown_seconds": 60
}
```

Every key is optional. The file is re-read when its mtime changes; a syntax
error is logged and the previous policy stays in force, and reloading never
resets the tracked transaction or the cooldown clock.

```sh
# switch to monitor mode without a restart
printf '{"mode":"monitor"}' > /etc/ocpp-proxy/policy.json
```

## Examples

Plain relay, no observer:

```sh
OCPP_UPSTREAM_URL=wss://csms.example.com/ocpp .venv/bin/python ocpp_proxy.py
```

Vendor CSMS plus Home Assistant, transparent inline on port 80:

```sh
OCPP_PORT=80 \
OCPP_UPSTREAM_URL=wss://csms.example.com/ocpp \
OCPP_SHADOW_URL=ws://homeassistant.local:9000 \
OCPP_SHADOW_CPID=garage_charger \
OCPP_POLICY_FILE=/etc/ocpp-proxy/policy.json \
  .venv/bin/python ocpp_proxy.py
```
