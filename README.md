# Autel EV charger OCPP proxy

A small, self-hosted OCPP 1.6-J proxy that lets **one charge point talk to two
CSMS back ends at the same time**: the vendor/upstream CSMS that owns the
charging session, and a second one (Home Assistant's OCPP integration) that
only observes.

The charge point keeps its normal connection and behaviour. Nothing is
invented, re-ordered or dropped: the upstream CSMS sees exactly the frames it
saw before, and the observer sees a mirror of the same traffic.

```
                       +-------------------------------+
                       |        ocpp-proxy             |
  charge point         |                               |        upstream CSMS
  (OCPP 1.6-J)  <----> |  charge point session         | <----> (owns sessions)
   ws://host/<cp-id>   |    |                          |
                       |    +--> mirror (ids rewritten)| <----> shadow CSMS
                       |    +--> command arbitration   |        (Home Assistant)
                       +-------------------------------+
```

```mermaid
flowchart LR
    CP["Charge point"] -- "OCPP 1.6-J ws" --> P["ocpp-proxy"]
    P -- "every frame, unchanged" --> UP["Upstream CSMS"]
    UP -- "commands" --> P
    P -- "CALLs only, ids prefixed" --> SH["Shadow CSMS (Home Assistant)"]
    SH -- "CALL result" --> P
    P -- "allowed commands only" --> CP2["Charge point"]
```

## Why

A charge point speaks OCPP to exactly one CSMS. If you want the vendor portal
*and* local Home Assistant control/telemetry, you normally have to choose.
This proxy terminates the charge point's WebSocket, keeps the real session
alive, and mirrors it to Home Assistant as a second charge point id.

To avoid two systems fighting over one charger, commands coming from the
observer pass an explicit arbitration policy: reads are always allowed,
configuration changes only while the charger is idle, remote start/stop is
refused by default, and dangerous actions are rate limited.

## Features

- Transparent relay: every charge point frame goes upstream unchanged.
- Mirror session with per-direction message id rewriting (no reply leaks).
- Catch-up snapshot: a reconnecting observer immediately receives the last
  `BootNotification`, `StatusNotification`s, `StartTransaction` and
  `MeterValues`, so Home Assistant does not sit at `unknown` after a restart.
- Command arbitration (`idle-only`, `monitor`, `open`) with a JSON policy file
  that reloads without a restart.
- `/healthz` for load balancers, Docker and Kubernetes probes.
- Configuration through `OCPP_*` environment variables or matching flags.
- Clean shutdown: sessions are closed with code 1001 and the process exits
  within about two seconds even if a probe left a WebSocket handshake open.

## Quick start (Docker)

```sh
cp .env.example .env
$EDITOR .env          # OCPP_UPSTREAM_URL, optionally OCPP_SHADOW_URL/CPID
docker compose up -d --build
curl -sS http://127.0.0.1:8080/healthz
```

Point the charge point's CSMS address at this proxy (or redirect it on the
gateway), then watch the log:

```sh
docker compose logs -f
```

## Quick start (no container)

```sh
python3 -m venv .venv && .venv/bin/pip install websockets==12.0
OCPP_UPSTREAM_URL=wss://csms.example.com/ocpp \
OCPP_SHADOW_URL=ws://homeassistant.local:9000 \
OCPP_SHADOW_CPID=garage_charger \
  .venv/bin/python ocpp_proxy.py
```

## Configuration

Every setting is an environment variable with a matching CLI flag; flags win.
The full table, URL semantics and the policy file format are in
[docs/configuration.md](docs/configuration.md).

| Variable | Flag | Default | Purpose |
|---|---|---|---|
| `OCPP_BIND` | `--bind` | `0.0.0.0` | listen address |
| `OCPP_PORT` | `--port` | `8080` | listen port |
| `OCPP_UPSTREAM_URL` | `--upstream-url` | *required* | real CSMS URL (`ws://`/`wss://`) |
| `OCPP_UPSTREAM_HOSTS` | `--upstream-hosts` | empty | optional TCP targets `host[:port],...` |
| `OCPP_SHADOW_URL` | `--shadow-url` | empty | observer CSMS; empty = plain relay |
| `OCPP_SHADOW_CPID` | `--shadow-cpid` | sanitized path | charge point id shown to the observer |
| `OCPP_POLICY` | `--policy` | `idle-only` | `idle-only`, `monitor`, `open` |
| `OCPP_POLICY_FILE` | `--policy-file` | empty | JSON policy, reloaded on change |
| `OCPP_ALLOW_REMOTE` | `--allow-remote` | `false` | allow remote start/stop from the observer |
| `OCPP_COOLDOWN` | `--cooldown` | `60` | seconds between dangerous commands |
| `OCPP_ID_PREFIX` | `--id-prefix` | `h-` | message id prefix used towards the observer |
| `OCPP_HEALTH_PATH` | `--health-path` | `/healthz` | health endpoint path |
| `OCPP_STATE_PATH` | `--state-path` | `/state` | session state as JSON, so an updater can wait for idle |
| `OCPP_DEBUG` | `--debug` | `false` | verbose logging |

## Deployments

| Target | Guide |
|---|---|
| Docker / docker compose | [docs/deploy-docker.md](docs/deploy-docker.md) |
| Plain Linux or macOS computer | [docs/deploy-linux.md](docs/deploy-linux.md) |
| Raspberry Pi inline gateway | [docs/deploy-raspberry-pi.md](docs/deploy-raspberry-pi.md) |
| Victron Venus OS / Cerbo GX | [docs/deploy-venus-os.md](docs/deploy-venus-os.md) |
| Kubernetes / k3s | [docs/deploy-kubernetes.md](docs/deploy-kubernetes.md) |
| Home Assistant OCPP integration | [docs/home-assistant.md](docs/home-assistant.md) |
| Victron `dbus-ev` integration | [docs/INTEGRATION-dbus-ev.md](docs/INTEGRATION-dbus-ev.md) |
| Operations and troubleshooting | [docs/operations.md](docs/operations.md) |

## Tests

```sh
python3 -m venv .venv
.venv/bin/pip install websockets==12.0
.venv/bin/python selftest.py
```

The self-test starts a fake upstream CSMS, a fake observer and a simulated
charge point, then checks routing in both directions, that nothing leaks
upstream, the policy rules, the catch-up snapshot, configuration parsing and
`/healthz`.

## Security

The proxy keeps no credentials: it forwards the charge point's own
`Authorization` header upstream and never logs it. Do not publish tokens,
private CSMS URLs or household topology in issues, forks or screenshots. See
[docs/security.md](docs/security.md) and [SECURITY.md](SECURITY.md).

## License

MIT, see [LICENSE](LICENSE).
