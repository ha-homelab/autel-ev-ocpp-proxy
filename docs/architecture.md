# Architecture

## One charge point, two CSMS

OCPP 1.6-J allows a charge point exactly one WebSocket to one CSMS. The proxy
is the endpoint of that WebSocket and holds the real session to the upstream
CSMS; a second, independent session carries a copy of the traffic to the
observer.

```
charge point ──ws──> proxy ──ws──> upstream CSMS   (authoritative)
                       └────ws──> shadow CSMS     (observer)
```

## Frame routing

Roles are decided by direction, not by content:

| Source | Destination | What is sent |
|---|---|---|
| charge point | upstream | every frame, byte for byte |
| charge point | shadow | `CALL` frames only, with a rewritten message id (`h-` prefix by default) |
| upstream | charge point | every frame, unchanged |
| shadow | charge point | `CALL` frames that pass the policy, with a rewritten id |
| charge point | shadow | `CALLRESULT`/`CALLERROR` answers to the shadow's own commands, ids restored |

Two id maps keep the sessions apart: `ha_pending` (shadow id -> original id)
and `cp_to_shadow` (mirrored id -> original id). Replies to mirrored frames
are dropped, so a shadow `CALLRESULT` can never reach the upstream CSMS and a
`CALLERROR` from the charge point never reaches the shadow under the wrong id.

### Forwarded headers

The upstream handshake reuses the charge point's headers except hop-by-hop
ones (`Connection`, `Upgrade`, `Sec-WebSocket-*`, `Host`, ...). The
`Authorization` header is passed through unchanged, so a CSMS that
authenticates charge points keeps working.

## Command arbitration

The shadow can send commands; they are filtered before they reach the charge
point:

1. Read class: always forwarded.
2. Mode `open`/`monitor`: everything allowed / everything but reads rejected.
3. Control class (`SetChargingProfile`, `ChangeConfiguration`, ...): forwarded
   only while the proxy believes no transaction is running.
4. Session class (`RemoteStartTransaction`, `RemoteStopTransaction`):
   forwarded only with remote session control enabled.
5. Danger class (`Reset`, `UnlockConnector`, `UpdateFirmware`): only while idle
   and at most once per cooldown per action.

A rejected command is answered locally with `{"status": "Rejected"}`, so the
observer sees a deterministic result and no partial state is left behind.

Transaction state is inferred from the charge point's own traffic
(`StartTransaction`, `MeterValues` with a transaction id, `StopTransaction`,
`StatusNotification: Available`), never from the observer.

## Shadow catch-up

The observer is a real CSMS: after its own restart it has no charge point
state. The proxy therefore keeps a rolling snapshot:

- the last `BootNotification`,
- the last `StatusNotification` per connector,
- the last `StartTransaction`,
- the last `MeterValues`.

Whenever the shadow session (re)connects the proxy replays the
`BootNotification`, flushes frames buffered while the shadow was away and then
replays the snapshot with fresh ids. Values already reported are updated instead
of duplicated, and a restart of Home Assistant therefore shows current state
within seconds.

The queue holds at most `SHADOW_BUFFER_LIMIT` (200) frames. It is bounded on
purpose: a long session must not grow the proxy's memory while the observer is
away. A frame that does not fit is dropped, counted in `shadow_dropped` and
logged as `shadow buffer full`, and the next successful flush reports how many
frames were lost; `/state` exposes the same number as `shadowDropped` together
with the frames still held as `shadowBuffered`. Only the mirror loses those
frames: the upstream CSMS session is unaffected. A flush that fails part-way
counts the frames it could not send instead of discarding them silently.

`/snapshot` (`OCPP_SNAPSHOT_PATH`) answers with the same session fields plus the
last value of each metered measurand and the last connector status. A device on
the same network can poll it while the internet and Home Assistant are down, so
the charger stays visible without the vendor cloud. Values are stored exactly as
the charge point sent them, with their unit and no conversion; only the listed
measurands are kept and a newer frame replaces an older one. `meterUpdatedAt`
and `statusUpdatedAt` are UTC timestamps, which lets a reader decide how old a
reading is.

```json
{"chargePoint": true, "idle": true, "meter": {"Power.Active.Import": {"value": 7412.5, "unit": "W"}},
 "meterUpdatedAt": "2026-12-08T10:00:00Z", "shadow": true, "shadowBuffered": 0, "shadowDropped": 0,
 "status": "Charging", "statusUpdatedAt": "2026-12-08T09:59:58Z", "transactionId": 4109, "upstream": true}
```

## Connection lifecycle

- Upstream connect failure closes the charge point socket with code `1011`
  ("upstream unavailable"), which is the honest signal for the charge point to
  retry later.
- Shadow connect failures are retried with exponential backoff (2 s up to
  30 s); a shadow that closes within 10 s (Home Assistant does this while an
  unknown charge point id starts its discovery flow) backs off to 60 s instead
  of producing a reconnect storm.
- Shutdown closes charge point, upstream and shadow sessions with code `1001`,
  closes the listener, waits at most two seconds for connections and exits. A
  probe that opened TCP but never sent an upgrade request cannot hold the
  process: without the bounded wait, `asyncio.run()` would keep the process
  alive for the 10 s handshake timeout and a supervisor with a 5 s stop
  timeout would `SIGKILL` it.
- `/healthz` answers `200 ok` over plain HTTP on the same port, so probes never
  have to speak WebSocket.

## Limits

- One charge point per process. Two charge points need two instances (and two
  Home Assistant charge point ids).
- OCPP 1.6-J over WebSocket only. No SOAP 1.5, no OCPP 2.0.1 security profiles
  (the proxy would forward them, but the policy classes are 1.6 actions).
- The proxy is stateful only in memory; a restart drops the charge point
  session, and the charge point reconnects on its own schedule.
- The mirror is a copy: the shadow CSMS cannot see the upstream CSMS's
  replies, only the charge point's frames (and its own commands' answers).
