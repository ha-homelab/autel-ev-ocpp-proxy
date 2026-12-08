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

### What a restart costs

Any restart - a manual one or a rolling image update - costs **about 60 seconds
without `MeterValues`**. Measured on a MaxiCharger AC behind a rolling update:
the old pod closed both sessions at `05:39:49`, the replacement had been
listening since `05:39:44`, and the charge point redialled at `05:40:49` - 60.0
seconds after the close, with no request failing in between.

The silence comes from the charge point, not from the route. The proxy closes
cleanly with `1001` in well under a second, and `maxSurge: 1` with
`maxUnavailable: 0` keeps a ready pod behind the Service the whole time, so the
first redial lands on a pod that is waiting for it. Nothing in the Deployment
shortens the gap: a longer `terminationGracePeriodSeconds` (or a `preStop`
sleep) only postpones the close, and a second replica does not help because one
charge point holds one session with the pod it dialled and a rolling update
replaces that pod anyway. Community reports for the same model range between
"reconnects immediately" and 6-19 minutes depending on firmware; 60 s is what
this firmware does after a clean close, and no OCPP configuration key controls
it (`WebSocketPingInterval` only affects detecting a silently dead link).

Charging is not interrupted: the charger keeps the transaction and keeps
reporting cumulative `MeterValues`, so the CSMS reconciles on the next one after
the gap. If the gap matters for the graph, deploy while no car is charging.

## Rolling out a merge without editing the tag

`k8s/image-follow.yaml` installs a CronJob (`image-follow`, every 10 minutes)
that asks GitHub which commit the last **successful** `publish.yml` run on
`main` built and patches the Deployment only when its image differs. The
Deployment keeps running a `sha-<commit>` tag, so a rollback is still a tag
change, but nobody bumps that tag by hand after a merge.

```sh
kubectl apply -f k8s/image-follow.yaml
kubectl -n ocpp-proxy create job --from=cronjob/image-follow image-follow-once
kubectl -n ocpp-proxy logs job/image-follow-once
```

Its only two outcomes are these lines, and it exits 0 for both:

```
moved ghcr.io/.../autel-ev-ocpp-proxy:sha-2c14fb6... -> ghcr.io/...:sha-92dd9b8...
already at sha-92dd9b8...
```

Expect the tag to move on a **later** run, not the first one after a merge. The
GitHub runs list trails a finished run by a few seconds, and `publish.yml`
needs under a minute on its own, so a job that fires moments after a merge
still sees the previous commit as the newest success and prints
`already at sha-<old>`. That is not a failure and loses nothing: the next run
ten minutes later finds the new commit and patches the Deployment. Seen after
the `731a5e7` merge: the first run reported the previous commit, because the
publish run for `731a5e7` finished only at `05:50:31`. A merge therefore reaches
the cluster within one schedule interval, and its ~60 s of `MeterValues` is
paid then, not at merge time.

A run that finds a transaction running leaves the Deployment alone. It reads
`STATE_URL` from the CronJob - `http://ocpp-proxy.ocpp-proxy.svc:8080/state` in
`k8s/image-follow.yaml` - which the proxy answers with
`{"chargePoint": true, "idle": false, "transactionId": 4108, ...}` from the
listener that also answers `/healthz`, and prints

```
transaction 4108 is running; leaving sha-<new> for the next run
```

The next run, ten minutes later or whenever the session ends, moves the tag, so
the ~60 s gap falls between sessions instead of into one. Two things are
deliberate: an unreachable or unreadable endpoint is not an error - the run
prints `state unavailable ...; rolling anyway` and behaves as before, so a wrong
`STATE_URL` cannot freeze updates and an image older than `/state` still gets
replaced - and an empty `STATE_URL` turns the check off. The state is the
policy's own view of `StartTransaction`, `StopTransaction`, `MeterValues` and an
`Available` connector, so a process that has just started reports idle until the
charge point's next `MeterValues`; that only matters for a second rollout within
half a minute of the first.

Why it works this way:

- GitHub, not the registry, is the source of truth: the commit behind the last
  successful publish is the commit that has an image, so a build that failed or
  has not finished cannot be picked.
- One anonymous API call per run (60 per hour unauthenticated, six used here). A
  non-200 answer exits non-zero, leaves the Deployment alone, and the next run
  in ten minutes retries.
- No registry credentials are mounted and there is nothing to rotate; the job
  behaves the same while the package is private and after it becomes public.
- Its RBAC is `get` and `patch` on `Deployments` in one namespace.
- The patch is an ordinary rolling update, so a bad image stalls the rollout
  with the old pod still serving instead of emptying the Service.
- Renaming `publish.yml` makes the job fail with `github api failed` rather
  than silently following nothing.
- A merge that changes only `docs/`, Markdown, `LICENSE` or `.github/` builds no
  image (`publish.yml` ignores those paths), so there is nothing to roll and the
  job keeps reporting `already at`.
- `TARGET_NAMESPACE`, `TARGET_DEPLOYMENT`, `TARGET_CONTAINER`, `IMAGE_REPO` and
  `STATE_URL` are read from the environment; the defaults match
  `k8s/deployment.yaml`. The idle check is one HTTP GET, so it needs no extra
  RBAC: the job still only has `get` and `patch` on `Deployments`.

Each bump replaces the pod, which is what costs the ~60 s of `MeterValues`
described above - hence the wait for an idle session. Roll back by setting the previous
`sha-<commit>` tag by hand (`kubectl -n ocpp-proxy set image ...`); the next job
run moves it forward again, so stop the CronJob
(`kubectl -n ocpp-proxy patch cronjob image-follow -p '{"spec":{"suspend":true}}'`)
if you want the rollback to stick.

### Noticing a job that stopped moving the tag

A failed run leaves nothing behind in the Deployment: the pod keeps serving the
image it has, so the only symptom is that a merge never arrives. The CronJob's
own status is enough to see it. `lastScheduleTime` moves every ten minutes,
`lastSuccessfulTime` only after a run that exited 0 - which both `moved` and
`already at` do, so a missing update means every run is failing:

```sh
kubectl -n ocpp-proxy get cronjob image-follow \
  -o jsonpath='{.status.lastScheduleTime} {.status.lastSuccessfulTime}{"\n"}'
```

More than about twenty minutes between the two means the last two runs failed.
The three failed Jobs kept by `failedJobsHistoryLimit` and their logs name the
cause:

```sh
kubectl -n ocpp-proxy get jobs
kubectl -n ocpp-proxy logs job/<failed job>
```

Nothing alerts on this; those two fields are the check.

It does not catch a broken `publish.yml`. There the job keeps reporting
`already at sha-<old>` while `main` has moved on, because no new image was
published at all. When a merge seems to have gone nowhere, compare the running
tag with `main`:

```sh
kubectl -n ocpp-proxy get deploy ocpp-proxy \
  -o jsonpath='{.spec.template.spec.containers[0].image}{"\n"}'
git rev-parse --short=12 origin/main    # the tag suffix should start with this
```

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
