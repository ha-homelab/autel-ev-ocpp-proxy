# Operations

## Logs

The proxy logs one line per frame and per policy decision to stdout, which is
the journal under systemd and the container log under Docker.

Lines worth knowing:

| Line | Meaning |
|---|---|
| `charge point connected from ... path=/CP-1` | a charge point established the WebSocket |
| `handshake: ... authorization=present` | the charge point sent an `Authorization` header (never logged itself) |
| `upstream connected (...)` | the real CSMS accepted the session |
| `shadow connected: ...` | the observer CSMS accepted the mirror |
| `shadow greeted with replayed BootNotification` | catch-up started |
| `shadow caught up with StatusNotification:1` | a snapshot frame was replayed |
| `POLICY allow GetConfiguration: read-only` | a shadow command was forwarded |
| `POLICY reject ChangeConfiguration: transaction 4108 is owned by the upstream CSMS` | a shadow command was refused locally |
| `upstream connect failed: ...` | the charge point was closed with 1011 |
| `stop requested; closing sessions with code 1001` | clean shutdown began |

`websockets` library logs are raised to `WARNING` unless `OCPP_DEBUG=true`, so
port scans and TCP probes do not fill the log.

## Health

```sh
curl -sS http://127.0.0.1:8080/healthz     # -> ok
```

`/healthz` proves the process is listening, not that the charge point or the
CSMS is connected: the proxy is a relay and stays healthy while the charger is
unplugged from the network. Use the log lines above for session state.

## Restart and upgrade

Restarting the proxy drops the charge point's WebSocket. The charge point
reconnects on its own schedule, which some firmwares stretch to several
minutes after repeated failures; prefer restarting while no car is charging.

```sh
# systemd
sudo systemctl restart ocpp-proxy.service
# docker
docker compose restart
# kubernetes
kubectl -n ocpp-proxy rollout restart deploy/ocpp-proxy
```

The proxy exits within about two seconds and closes both CSMS sessions with
code `1001`, so clients see an intentional close rather than a timeout.

## Policy changes without a restart

```sh
printf '{"mode":"monitor","cooldown_seconds":30}' | sudo tee /etc/ocpp-proxy/policy.json
journalctl -u ocpp-proxy -n 5 | grep 'policy reloaded'
```

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| charge point connects, `upstream connect failed` | wrong URL, TLS problem, upstream rejects the `Authorization` header | check `OCPP_UPSTREAM_URL`, try `OCPP_DEBUG=true`, compare with a direct connection |
| `shadow ... failed: 404` or immediate close | Home Assistant does not know the charge point id yet | add the OCPP integration entry for the CPID, or let its discovery flow finish; the proxy backs off to 60 s |
| observer entities unavailable | no shadow session (charger offline) | the mirror only exists while the charge point is connected |
| observer commands answer `Rejected` | policy refused them | look at the `POLICY reject ... : reason` line |
| charge point reconnects in a loop | upstream closes the session | check upstream logs and credentials; the proxy forwards the close |
| container restarts by itself | liveness probe failing | keep the probe on `/healthz` with a 2-3 s timeout, not a TCP probe on a busy port |

## Upgrading

The proxy is one Python file plus its pinned dependency (`websockets==12.0`).
Upgrade by replacing `ocpp_proxy.py`, restarting, and watching for
`upstream connected` and `shadow connected` on the next charge point boot.
Keep the previous file next to it for a one-command rollback.
