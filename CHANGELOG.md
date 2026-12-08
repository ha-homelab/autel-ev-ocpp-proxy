# Changelog

## 1.1.0 - Unreleased

- Add `scripts/use-k8s-source-configmap.sh`: it renders the code ConfigMap from
  this repository's `ocpp_proxy.py`, so a Deployment can run the reviewed source
  without a published image and the pod cannot drift from the repository.
- Document that layout in `docs/deploy-kubernetes.md`, including the startup
  delay of a container that installs its dependency at start.
- Publish `linux/amd64` and `linux/arm64` images to GHCR on every push to `main`
  and on `v*` tags, tagged `sha-<commit>` so a Deployment can pin exactly the
  reviewed source instead of installing dependencies at start.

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
