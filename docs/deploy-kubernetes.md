# Deploy on Kubernetes or k3s

The manifests in `k8s/` are a starting point: one replica, no cluster-wide
permissions, readiness and liveness probes that check the listener.

## 1. Choose an image

Every push to `main` and every `v*` tag publishes the image to GHCR for
`linux/amd64` and `linux/arm64` (`.github/workflows/publish.yml`):

```
ghcr.io/ha-homelab/autel-ev-ocpp-proxy:sha-<commit>   # exactly this commit
ghcr.io/ha-homelab/autel-ev-ocpp-proxy:latest        # follows main
ghcr.io/ha-homelab/autel-ev-ocpp-proxy:vX.Y.Z        # release tags
```

Set `image:` in `k8s/deployment.yaml` to a `sha-` or `v` tag rather than
`:latest`: the image then runs exactly the source you reviewed, and rollback is
a tag change. Dependencies are installed in the image, so the process listens
within a second of container start.

To build your own instead:

```sh
docker build -t registry.example.com/ocpp-proxy:1.0.0 .
docker push registry.example.com/ocpp-proxy:1.0.0
```

Other options: build on the node with `k3s ctr images import`, or use a
`nodeSelector` for a node with the image already present.

## 2. Configure

Edit `k8s/configmap.yaml`:

```yaml
  OCPP_UPSTREAM_URL: "wss://csms.example.com/ocpp"
  OCPP_SHADOW_URL: "ws://home-assistant.homeassistant.svc.cluster.local:9000"
  OCPP_SHADOW_CPID: "garage_charger"
```

The same ConfigMap carries `policy.json`, mounted read-only at
`/etc/ocpp-proxy/policy.json`; change the ConfigMap and restart the pod to
apply a new policy (a live edit of the mounted file is not possible because
ConfigMap volumes are read-only).

No Secret is needed: the proxy keeps no credentials. If you ever add one, put
it in a Secret and reference it with `envFrom`/`env`, never in the ConfigMap.

## 3. Apply

```sh
kubectl apply -f k8s/namespace.yaml
kubectl apply -f k8s/configmap.yaml
kubectl apply -f k8s/deployment.yaml
kubectl apply -f k8s/service.yaml
kubectl -n ocpp-proxy rollout status deploy/ocpp-proxy
kubectl -n ocpp-proxy get pods,svc
```

## 4. Expose it to the charge point

Three common shapes:

1. **NodePort / LoadBalancer** — the charge point connects to the node address
   directly:

   ```yaml
   spec:
     type: NodePort
     ports:
       - name: ocpp
         port: 8080
         targetPort: ocpp
         nodePort: 30080
   ```

   Then point the charger (or the gateway redirect) at `ws://<node>:30080`.

2. **Ingress / reverse proxy** with WebSocket support (Traefik, nginx with
   `Upgrade`/`Connection` headers). Terminate the charger's connection there
   and forward to the `ocpp-proxy` Service. If the proxy must receive the
   charger's original `Authorization` header, make sure the proxy preserves it.

3. **Tunnel** (Cloudflare Tunnel, Tailscale, WireGuard) when the cluster has no
   public address. Publish the Service, do not publish the whole cluster.

## 5. Probes

Readiness and liveness use `httpGet /healthz` with a 2-3 s timeout. Do **not**
use a `tcpSocket` probe: a TCP probe connects and immediately closes without
an HTTP upgrade, which the WebSocket server sees as an unfinished handshake.
That is harmless but noisy, and a probe with a very short timeout can flap
while the process is busy.

## 6. One replica, always

A charge point has one WebSocket. Two proxy replicas that both hold a session
for it would fight over the upstream connection, and the charge point would see
random disconnects. Keep `replicas: 1` and do not add an HPA.

A rolling replacement is safe, and it is what the manifest does: the proxy only
opens an upstream session for a charge point that is connected to that pod, so a
new pod that has no charge point yet is idle. `maxSurge: 1` with
`maxUnavailable: 0` and a readiness probe means the old pod stays in the Service
until the new one is listening, so a restart does not leave a hole in the route
and the charge point reconnects to a pod that is ready for it.

## 7. Updating

```sh
kubectl -n ocpp-proxy set image deploy/ocpp-proxy \
  ocpp-proxy=registry.example.com/ocpp-proxy:1.0.1
kubectl -n ocpp-proxy rollout status deploy/ocpp-proxy
kubectl -n ocpp-proxy logs deploy/ocpp-proxy -f
```

The pod terminates in about two seconds: the proxy closes the charge point and
CSMS sessions with code `1001`, then exits. The charge point reconnects on its
own schedule to whichever ready pod the Service points at; with the rolling
update in the manifest the new pod is already listening by then, so the redial
succeeds on the first attempt.

Or let the `image-follow` CronJob do the bump for you after every merge to
`main` - it patches the tag to the commit behind the last successful publish -
and budget the same ~60 s of `MeterValues` per rollout. Both are described in
[operations.md](operations.md).

Rollback:

```sh
kubectl -n ocpp-proxy rollout undo deploy/ocpp-proxy
```

## k3s notes

- Images must be reachable from every node, or imported on the node that runs
  the pod (`k3s ctr images import ocpp-proxy.tar`).
- With the default Traefik ingress, WebSocket upgrades work without extra
  annotations; the connection timeout is the only setting worth raising for
  long-lived charge point sessions.
- `kubectl -n ocpp-proxy logs -f` shows the same lines as the systemd journal;
  `POLICY` lines tell you why an observer command was refused.

## Running the source file without a published image

Prefer the published image. This fallback exists for setups with no registry at
all, and it costs a startup window: the container installs its dependency before
it listens, so for tens of seconds it accepts a connection and answers nothing.
Keep readiness enabled if you use it, so a Service or ingress only sends traffic
to a pod that is already listening.

A deployment can mount the current source straight from this repository instead
of building and publishing an image:

```sh
./scripts/use-k8s-source-configmap.sh
kubectl -n ocpp-proxy rollout restart deployment/ocpp-proxy
```

The script renders the ConfigMap from `ocpp_proxy.py` in the working tree, so
`kubectl -n ocpp-proxy get configmap ocpp-proxy-src -o jsonpath='{.data.ocpp_proxy\.py}'`
returns exactly the file you reviewed; there is no second copy of the code to
keep in sync. The matching container section:

```yaml
      containers:
        - name: proxy
          image: python:3.12-slim
          command:
            - sh
            - -c
            # Slow start; readiness keeps the Service endpoint away until the
            # listener exists.
            - pip install --no-cache-dir --quiet websockets==12.0 && exec python3 -u /app/ocpp_proxy.py
          envFrom:
            - configMapRef:
                name: ocpp-proxy
          volumeMounts:
            - name: source
              mountPath: /app
      volumes:
        - name: source
          configMap:
            name: ocpp-proxy-src
```

Installing the dependency at start delays the listener by up to a minute on a
slow node. Give the pod a `startupProbe` on `/healthz` and keep readiness
lenient: a flapping readiness gate drops the pod from the Service, and the
charge point then loses its route.
