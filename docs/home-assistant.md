# Home Assistant OCPP integration

The proxy presents the charge point to Home Assistant as a normal OCPP 1.6
charge point, so the built-in `ocpp` integration works unmodified.

## 1. Add the charge point to Home Assistant

The integration listens on port 9000 of the Home Assistant host by default
(`ws://<ha-host>:9000`). The proxy connects there and appends the charge point
id.

```yaml
# configuration.yaml
ocpp:
  - port: 9000
```

Restart Home Assistant, then add the integration (Settings → Devices & services
→ Add integration → OCPP) and enter the same charge point id the proxy uses:

```sh
OCPP_SHADOW_CPID=garage_charger
```

**The id must match `^[0-9a-z_]+$`.** Home Assistant creates entities from it,
so `EXAMPLE-CP-1` is rejected; the proxy's default sanitizes the charger's
own id (`example_cp_1`), but an explicit, short id is easier to live with.

If you skip the CPID, the proxy derives it; whatever the proxy sends is what
Home Assistant must be configured for.

## 2. Expected behaviour

- Unknown charge point id: Home Assistant closes the socket and starts a
  discovery flow. The proxy treats a session shorter than 10 s as a discovery
  attempt and backs off to 60 s instead of reconnecting in a tight loop.
- Known id: the proxy is greeted with the charge point's own
  `BootNotification`, buffered frames are flushed and the catch-up snapshot is
  replayed. Entities become available within seconds, even after a Home
  Assistant restart.
- Charge point offline: the mirror session does not exist, so the integration's
  entities show `unavailable` until the charger reconnects. This is expected —
  the observer only exists while the real session does.

## 3. Commands from Home Assistant

Everything Home Assistant sends passes the arbitration policy. With the default
`idle-only`:

| Home Assistant action | Result |
|---|---|
| read configuration, trigger a message, get diagnostics | forwarded to the charger |
| change a configuration key | forwarded only while no car is charging, otherwise `Rejected` |
| remote start / remote stop | refused unless `OCPP_ALLOW_REMOTE=true` |
| reset / unlock connector | forwarded while idle, at most once per `OCPP_COOLDOWN` |

`Rejected` is a local, immediate answer; the log line names the reason:

```
POLICY reject ChangeConfiguration: transaction 4108 is owned by the upstream CSMS
```

If you want Home Assistant to be able to stop a session, set
`OCPP_ALLOW_REMOTE=true` and accept that two systems can then command the same
charger.

## 4. Typical entities

The integration derives sensors from the mirrored frames: status, error code,
connectors, transaction id, meter values (power, current, voltage, energy),
heartbeat, firmware/model/vendor and the transaction session
(`energy_session`, `time_session`, `energy_meter_start`).

The energy and session sensors only count while the observer tracks the same
transaction id that the charger reports in its `MeterValues`. If the numbers
look wrong, compare `transaction_id` with the id inside the charger's
`MeterValues` frames.

## 5. Troubleshooting

| Symptom | Check |
|---|---|
| entities never appear | does the log show `shadow connected`? Is the integration entry created with the same CPID? |
| `shadow ... failed: 404` | integration entry missing for that CPID |
| entities `unavailable` while charging | Home Assistant session dropped; look for `shadow disconnected` and the reconnect |
| commands always `Rejected` | policy mode and `POLICY reject` reasons in the proxy log |
| values stay at zero | the charge point is not sending `MeterValues` (idle, or charging paused) |
