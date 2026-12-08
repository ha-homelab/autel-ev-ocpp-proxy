# Security notes

## What the proxy handles

- OCPP 1.6-J WebSocket frames between a charge point, one or two CSMS back ends.
- The charge point's `Authorization` header, forwarded unchanged to the
  upstream CSMS. The proxy never logs its value; the log only records
  `authorization=present`.
- No credentials of its own, no tokens, no database, no files written at
  runtime.

## Threat model

| Risk | Mitigation |
|---|---|
| Anyone on the network can connect to the proxy port | bind to a trusted interface (`OCPP_BIND`), keep the port off the public internet, or front it with a tunnel/reverse proxy that authenticates the charge point |
| Two systems command one charger | `OCPP_POLICY=idle-only` by default; remote start/stop refused unless explicitly enabled; dangerous actions rate limited |
| A shadow CSMS floods the charger | every shadow command is policy-checked; rejected frames never reach the charge point |
| A probe or port scan fills the log | library-level logging raised to `WARNING`; the proxy counts handshakes and reports once a minute |
| A stuck handshake keeps the process alive | shutdown is bounded (two seconds, then exit); supervisors see a clean stop |
| Secrets in a public repo | `.env` and `*.env` are git-ignored; the example file contains only placeholders; no deployment in this repository carries real values |

## Deploying safely

- Run as an unprivileged user (the Docker image uses UID 10001; the systemd
  unit uses `ocppproxy` with `ProtectSystem=strict` and no capabilities).
- Prefer a private network path between charge point, proxy and CSMS. If the
  proxy is reachable from the internet, put TLS (`wss://`) in front of it and
  restrict the source addresses to the charger's.
- Keep `OCPP_DEBUG=false` in production: debug logging prints full frames,
  which can include id tags and meter values.
- Treat the policy file as configuration: it is read from disk and hot
  reloaded. Restrict its write access to the operator.
- Back up nothing but your own configuration. There is no state to protect; a
  restart only costs the charge point's reconnect.

## What this repository deliberately does not contain

- Real CSMS host names, IP addresses, tenants or account identifiers.
- Charge point ids, MAC addresses, serial numbers.
- Tokens, passwords, API keys, certificates or private keys.
- Household topology, network diagrams with real addresses, or screenshots of
  a live installation.

Reports that need any of the above should be sent privately; see
[SECURITY.md](../SECURITY.md).
