# Integration with Victron `dbus-ev` (Venus OS)

[`dbus-ev`](https://github.com/victron-venus/dbus-ev) exports a vehicle and an
optional charger as Venus OS D-Bus services
(`com.victronenergy.ev.<suffix>`, `com.victronenergy.evcharger.<instance>`)
so VRM, the GUI and Home Assistant see the charge session in the Victron
ecosystem. It is a telemetry bridge: it does not own a physical command path.

The proxy and `dbus-ev` are complementary:

| Component | Runs on | Owns |
|---|---|---|
| `ocpp-proxy` | wherever the OCPP traffic passes (Pi gateway, k3s, Cerbo) | the charge point's OCPP session and the mirror to Home Assistant |
| `dbus-ev` | Venus OS device | the Victron D-Bus services, VRM upload, local MQTT telemetry |

## The shared setting: the OCPP endpoint

Keep **one** value that describes where the charge point's OCPP traffic goes,
and use it on both sides:

| Side | Setting | Value |
|---|---|---|
| Victron / `dbus-ev` | OCPP endpoint (environment or `local_config.py`; see your `dbus-ev` release for the exact key) | `wss://csms.example.com/ocpp` |
| Proxy | `OCPP_UPSTREAM_URL` | `wss://csms.example.com/ocpp` |

The Victron side records the endpoint so a Victron installation is
self-describing — the OCPP destination lives next to the rest of the device
configuration instead of only in the charger's web UI. The proxy uses the same
value as its upstream, which is what makes the two agree.

Typical layout:

```
 charge point ──OCPP──> ocpp-proxy (Pi/k3s) ──wss──> vendor CSMS
                              │
                              └──ws──> Home Assistant OCPP integration
                                            │
                                     MQTT/D-Bus telemetry
                                            │
                                    Cerbo GX: dbus-ev ──> VRM
```

`dbus-ev` gets the session data from Home Assistant (or from its own
provider); it does not need to be in the OCPP path.

## Recommended sequence

1. Install and start the proxy ([Venus OS](deploy-venus-os.md) or
   [Raspberry Pi](deploy-raspberry-pi.md)).
2. Point the charge point at the proxy (direct address, or gateway redirect).
3. Confirm `upstream connected` and `shadow connected` in the proxy log.
4. Set the same endpoint on the Victron side and restart `dbus-ev`.
5. Verify in Home Assistant that the OCPP entities update, and in VRM that the
   EV/charger services appear.

## What not to do

- Do not publish the endpoint, tokens or the `dbus-ev` `local_config.py`
  contents in an issue or a fork. The endpoint alone is harmless, but it often
  names a private account or tenant.
- Do not enable two command owners: if `dbus-ev` (or Home Assistant) can start
  and stop charging, keep remote session control out of the other one. The
  proxy's default `idle-only` policy enforces this for the observer.
- Do not run the proxy on the same Venus device that is already loaded with
  Node-RED, Signal K and a dozen services unless you have checked free RAM;
  a separate Pi gateway keeps the Cerbo GX responsive.
