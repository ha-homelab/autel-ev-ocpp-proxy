# Deploy with Docker

Works on any Docker host: a server, a NAS with Docker, a Raspberry Pi, or a
laptop for a first test.

## 1. Get the files

```sh
git clone https://github.com/ha-homelab/autel-ev-ocpp-proxy.git
cd autel-ev-ocpp-proxy
```

## 2. Configure

```sh
cp .env.example .env
$EDITOR .env
```

Minimum:

```sh
OCPP_UPSTREAM_URL=wss://csms.example.com/ocpp
OCPP_SHADOW_URL=ws://homeassistant.local:9000
OCPP_SHADOW_CPID=garage_charger
```

`.env` is git-ignored. Keep it readable only by the operator (`chmod 600`).

## 3. Start

```sh
docker compose up -d --build
docker compose logs -f
curl -sS http://127.0.0.1:8080/healthz
```

The container runs as UID 10001 with a read-only root filesystem, no Linux
capabilities and `no-new-privileges`; it needs no volumes except the optional
policy file mounted by `compose.yaml`.

## 4. Point the charge point at it

Either

- change the charge point's CSMS address to `ws://<docker-host>:8080`, or
- keep the charger's configuration and redirect its traffic on the gateway
  (see [Raspberry Pi inline gateway](deploy-raspberry-pi.md)).

On port 80, publish `80:8080` and set `OCPP_PORT=8080` inside the container
(the listener inside the container does not need to be privileged).

## 5. Watch the first session

You should see, in order:

```
charge point connected from ('…', …) path=/<charge-point-id>
handshake: path=/<id> subprotocol=ocpp1.6 authorization=present
upstream connected (...)
shadow connected: ws://homeassistant.local:9000/garage_charger
CP -> upstream call BootNotification ...
CP -> shadow mirror BootNotification id=h-...
```

## Without docker compose

```sh
docker build -t ocpp-proxy:1.0.0 .
docker run -d --name ocpp-proxy \
  --restart unless-stopped \
  --env-file .env \
  --publish 8080:8080 \
  --read-only --cap-drop ALL --security-opt no-new-privileges \
  ocpp-proxy:1.0.0
```

## Building for another architecture

`docker buildx build --platform linux/arm64 -t ocpp-proxy:arm64 .` for 64-bit
Raspberry Pi OS, `linux/arm/v7` for 32-bit. The image only needs Python 3.12
and one pure-Python dependency, so builds are quick.

## Publishing an image (optional)

Every push to `main` and every `v*` tag already publishes
`ghcr.io/ha-homelab/autel-ev-ocpp-proxy` for `linux/amd64` and `linux/arm64`
(`sha-<commit>`, `latest`, and `vX.Y.Z` for release tags), so a consumer can pull
an image without building one. To publish your own build instead:

```sh
docker tag ocpp-proxy:1.0.0 ghcr.io/<owner>/autel-ev-ocpp-proxy:1.0.0
docker push ghcr.io/<owner>/autel-ev-ocpp-proxy:1.0.0
```

Never bake `.env`, tokens or private CSMS URLs into an image.
