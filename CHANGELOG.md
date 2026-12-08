# Changelog

## 1.0.0

First public release.

- OCPP 1.6-J proxy: one charge point, one upstream CSMS, one optional shadow
  CSMS (Home Assistant) with id rewriting in both directions.
- Command arbitration policy (`idle-only`, `monitor`, `open`) with JSON hot
  reload and per-action cooldown.
- Shadow catch-up snapshot: a reconnecting shadow CSMS immediately receives the
  last BootNotification, StatusNotifications, StartTransaction and MeterValues.
- `/healthz` HTTP endpoint for load balancers and container probes.
- Configuration through `OCPP_*` environment variables and matching CLI flags.
- Clean shutdown: sessions closed with code 1001, no waiting on unfinished
  WebSocket handshakes.
- Deployment assets: Docker/compose, systemd socket activation, Kubernetes,
  Raspberry Pi and Venus OS notes.
