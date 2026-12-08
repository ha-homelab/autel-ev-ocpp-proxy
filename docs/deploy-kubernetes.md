# Deploy on Kubernetes or k3s

The manifests in `k8s/` are a starting point: one replica, no cluster-wide
permissions, HTTP probes on `/healthz`.

## 1. Build and publish an image

```sh
docker build -t registry.example.com/ocpp-proxy:1.0.0 .
docker push registry.example.com/ocpp-proxy:1.0.0
```

Then set `image:` in `k8s/deployment.yaml`. Alternatives: build on the node
with `k3s ctr images import`, or use a `nodeSelector` for a node with the image
already present. Avoid `:latest`; a pinned tag makes rollback trivial.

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

A charge point has one WebSocket. Two proxy replicas would fight over the same
upstream session, and the charge point would see random disconnects. The
Deployment therefore uses `strategy: Recreate` and `replicas: 1`; do not add
an HPA and do not use a rolling update strategy.

## 7. Updating

```sh
kubectl -n ocpp-proxy set image deploy/ocpp-proxy \
  ocpp-proxy=registry.example.com/ocpp-proxy:1.0.1
kubectl -n ocpp-proxy rollout status deploy/ocpp-proxy
kubectl -n ocpp-proxy logs deploy/ocpp-proxy -f
```

The pod terminates in about two seconds: the proxy closes the charge point and
CSMS sessions with code `1001`, then exits. The charge point reconnects on its
own schedule, so update while no car is charging.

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
