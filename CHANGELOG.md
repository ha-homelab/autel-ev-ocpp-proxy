# Changelog

## 1.1.0 - Unreleased

- Add `/snapshot` (`OCPP_SNAPSHOT_PATH`): the session state plus the charge
  point's last `StatusNotification` status and last value of each metered
  measurand, with UTC timestamps. A device on the same network can read the
  charger while the internet and Home Assistant are unreachable. Values are
  stored as sent, with their unit and no conversion; `/state` is unchanged.
- The shadow queue is bounded at `SHADOW_BUFFER_LIMIT` frames and no longer drops
  silently: every frame it cannot hold is counted and logged, the next flush
  reports how many were lost, and `/state` carries `shadowDropped` and
  `shadowBuffered`. A flush that fails part-way counts its unsent frames too.
- Add `scripts/use-k8s-source-configmap.sh`: it renders the code ConfigMap from
  this repository's `ocpp_proxy.py`, so a Deployment can run the reviewed source
  without a published image and the pod cannot drift from the repository.
- Document that layout in `docs/deploy-kubernetes.md`, including the startup
  delay of a container that installs its dependency at start.
- Publish `linux/amd64` and `linux/arm64` images to GHCR on every push to `main`
  and on `v*` tags, tagged `sha-<commit>` so a Deployment can pin exactly the
  reviewed source instead of installing dependencies at start.
- `k8s/deployment.yaml` now matches what a real deployment runs: the published
  image, an exec readiness probe, and a rolling replacement
  (`maxSurge: 1`, `maxUnavailable: 0`) instead of `Recreate`, so a restart no
  longer drops the Service endpoint before the new pod listens.
- The deployment docs present the published image as the default and mark the
  source-mounting fallback as a slow start that needs readiness.
- Add `k8s/image-follow.yaml`: a CronJob that reads the commit behind the last
  successful `publish.yml` run on `main` and patches the Deployment's
  `sha-<commit>` tag, so a merge no longer needs a hand edit while the pod still
  runs a commit rather than a moving alias.
- The proxy answers `/state` (`OCPP_STATE_PATH`) with `idle`, `transactionId`
  and whether the charge point, upstream and shadow sessions are up, and
  `image-follow` waits for an idle session before it bumps the tag; an
  unreachable endpoint falls back to patching at once.
- Document both in `docs/operations.md`, including the measured cost of any
  restart or image bump: about 60 seconds without `MeterValues`, because the
  charge point redials on its own timer after a clean close.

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
