#!/usr/bin/env python3
"""Self-test for ocpp_proxy.

Runs a fake upstream CSMS (which demands an Authorization header), a fake
shadow CSMS (Home Assistant) and a simulated charge point, then checks:

  * routing in both directions,
  * that shadow replies and shadow command results never leak upstream,
  * that a blocked command never reaches the charge point,
  * the arbitration policy rules,
  * the shadow catch-up snapshot,
  * configuration parsing and the /healthz endpoint.

Run it with::

    python3 -m venv .venv
    .venv/bin/pip install websockets==12.0
    .venv/bin/python selftest.py
"""

import asyncio
import json
import logging
import socket

import websockets

import ocpp_proxy as sp

UP_PORT = 18801
SHADOW_PORT = 18802
LISTEN_PORT = 18800

seen = {"upstream": [], "shadow": [], "cp": [], "leaked_result": [], "shadow_results": []}
shadow_actions = []


async def upstream_handler(ws, path=None):
    headers = getattr(ws, "request_headers", {})
    if headers.get("Authorization") != "Basic test-token":
        await ws.close(code=1008, reason="no auth")
        return
    seen["upstream"].append(("open", path))
    async for raw in ws:
        mtype, mid, action = sp.classify(raw)
        seen["upstream"].append((mtype, action, raw))
        if mtype == 2:
            await ws.send(
                json.dumps(
                    [3, mid, {"status": "Accepted", "currentTime": "2026-01-01T00:00:00Z"}]
                )
            )
        elif mtype in (3, 4):
            seen["leaked_result"].append(raw)


async def shadow_handler(ws, path=None):
    seen["shadow"].append(("open", path))
    async for raw in ws:
        mtype, mid, action = sp.classify(raw)
        if mtype == 2:
            seen["shadow"].append(("mirror", action, raw))
            shadow_actions.append(action)
            await ws.send(json.dumps([3, mid, {"status": "Accepted"}]))
            if action == "BootNotification":
                await ws.send(json.dumps([2, "reset-1", "Reset", {"type": "Soft"}]))
            elif action == "StatusNotification":
                await ws.send(
                    json.dumps(
                        [2, "rs-1", "RemoteStopTransaction", {"transactionId": 4103}]
                    )
                )
        else:
            seen["shadow_results"].append((action, mid, raw))


def build_config():
    return sp.Config(
        {
            "bind": "127.0.0.1",
            "port": LISTEN_PORT,
            "debug": False,
            "policy": "idle-only",
            "policy_file": "",
            "allow_remote": False,
            "cooldown": 60,
            "id_prefix": "h-",
            "health_path": "/healthz",
            "state_path": "/state",
            "shadow_cpid": "",
            # The URI carries the CSMS host name; the pinned host list decides
            # where the TCP connection actually goes.
            "upstream_url": "ws://csms.example.com:%d" % UP_PORT,
            "upstream_hosts": "127.0.0.1:%d" % UP_PORT,
            "shadow_url": "ws://127.0.0.1:%d" % SHADOW_PORT,
        }
    )


def http_get(path):
    """One plain HTTP request on the OCPP port, answered by process_request."""
    with socket.create_connection(("127.0.0.1", LISTEN_PORT), timeout=5) as conn:
        request = "GET %s HTTP/1.1\r\nHost: proxy\r\nConnection: close\r\n\r\n" % (path,)
        conn.sendall(request.encode())
        data = b""
        while True:
            chunk = conn.recv(4096)
            if not chunk:
                break
            data += chunk
    return data


def healthz_check():
    """GET /healthz must answer 200 without touching the OCPP path."""
    data = http_get("/healthz")
    assert data.startswith(b"HTTP/1.1 200"), data[:80]
    assert b"ok" in data, data[-80:]


def state_check():
    """GET /state must report an idle session, which is what an updater waits on."""
    data = http_get("/state")
    assert data.startswith(b"HTTP/1.1 200"), data[:80]
    body = data.split(b"\r\n\r\n", 1)[1]
    state = json.loads(body)
    assert state["idle"] is True and state["transactionId"] is None, state
    assert "chargePoint" in state and "upstream" in state and "shadow" in state, state
    assert state["shadowDropped"] == 0 and state["shadowBuffered"] == 0, state


def snapshot_check():
    """GET /snapshot must answer with the session keys plus empty telemetry."""
    data = http_get("/snapshot")
    assert data.startswith(b"HTTP/1.1 200"), data[:80]
    body = data.split(b"\r\n\r\n", 1)[1]
    snap = json.loads(body)
    assert snap["idle"] is True and snap["transactionId"] is None, snap
    assert snap["status"] is None and snap["meter"] == {}, snap
    assert snap["statusUpdatedAt"] is None and snap["meterUpdatedAt"] is None, snap
    for key in (
        "chargePoint",
        "upstream",
        "shadow",
        "shadowDropped",
        "shadowBuffered",
    ):
        assert key in snap, snap


async def routing_test():
    cfg = build_config()
    async with websockets.serve(upstream_handler, "127.0.0.1", UP_PORT), websockets.serve(
        shadow_handler, "127.0.0.1", SHADOW_PORT
    ):
        serve_task = asyncio.ensure_future(sp.serve(cfg))
        await asyncio.sleep(0.5)
        # The check uses a blocking socket, so keep it out of the event loop
        # that also runs the proxy under test.
        await asyncio.to_thread(healthz_check)
        await asyncio.to_thread(state_check)
        await asyncio.to_thread(snapshot_check)

        cp = await websockets.connect(
            "ws://127.0.0.1:%d/EXAMPLE-CP-1" % LISTEN_PORT,
            subprotocols=["ocpp1.6"],
            extra_headers=[("Authorization", "Basic test-token")],
        )
        await cp.send(
            json.dumps(
                [
                    2,
                    "1",
                    "BootNotification",
                    {"chargePointVendor": "Example", "chargePointModel": "AC-11kW"},
                ]
            )
        )
        reply = json.loads(await asyncio.wait_for(cp.recv(), 5))
        assert reply[0] == 3 and reply[2]["status"] == "Accepted", reply

        # Idle: Reset is allowed and must reach the charge point.
        reset = json.loads(await asyncio.wait_for(cp.recv(), 5))
        assert reset[2] == "Reset" and reset[1].startswith("h-"), reset
        await cp.send(json.dumps([3, reset[1], {"status": "Accepted"}]))

        await cp.send(
            json.dumps(
                [
                    2,
                    "2",
                    "StatusNotification",
                    {"connectorId": 1, "status": "Available", "errorCode": "NoError"},
                ]
            )
        )
        # RemoteStopTransaction is rejected by policy: no CALL may reach the CP.
        deadline = asyncio.get_running_loop().time() + 1.5
        while True:
            left = deadline - asyncio.get_running_loop().time()
            if left <= 0:
                break
            try:
                extra = json.loads(await asyncio.wait_for(cp.recv(), left))
            except asyncio.TimeoutError:
                break
            assert extra[0] != 2, "charge point received a blocked command: %r" % (extra,)

        await asyncio.sleep(0.3)
        await cp.close()
        await asyncio.sleep(0.3)
        serve_task.cancel()

    up_actions = [e[1] for e in seen["upstream"] if len(e) == 3 and e[0] == 2]
    print("upstream saw:", up_actions)
    print("shadow got mirrors:", shadow_actions)
    print("shadow results:", [(a, m) for a, m, _ in seen["shadow_results"]])
    print("leaked results to upstream:", seen["leaked_result"])
    assert up_actions == ["BootNotification", "StatusNotification"], up_actions
    assert shadow_actions == ["BootNotification", "StatusNotification"], shadow_actions
    assert not seen["leaked_result"], seen["leaked_result"]
    rejected = [
        raw for _, _, raw in seen["shadow_results"] if "Rejected" in raw and "rs-1" in raw
    ]
    assert rejected, seen["shadow_results"]
    print("ROUTING TEST OK")


async def snapshot_test():
    """The shadow catch-up snapshot keeps one entry per kind/connector."""
    cfg = build_config()
    s = sp.Splitter(cfg)
    s.remember("StatusNotification", {"connectorId": 1, "status": "Available"})
    s.remember("StatusNotification", {"connectorId": 2, "status": "Faulted"})
    s.remember("MeterValues", {"connectorId": 1, "transactionId": 0, "meterValue": []})
    s.remember(
        "MeterValues", {"connectorId": 1, "transactionId": 0, "meterValue": [{"x": 1}]}
    )
    s.remember("Heartbeat", {})
    s.remember("Authorize", {"idTag": "x"})
    keys = sorted(s.snapshot)
    assert keys == ["MeterValues", "StatusNotification:1", "StatusNotification:2"], keys
    assert len(s.snapshot["MeterValues"][1]["meterValue"]) == 1, "latest MeterValues wins"

    sent = []

    class FakeShadow:
        closed = False

        async def send(self, raw):
            sent.append(raw)

    s.shadow = FakeShadow()
    await s.replay_snapshot()
    frames = [json.loads(raw) for raw in sent]
    assert [f[2] for f in frames] == [
        "StatusNotification",
        "StatusNotification",
        "MeterValues",
    ], frames
    assert all(f[0] == 2 and f[1].startswith("h-replay") for f in frames), frames
    assert frames[0][3]["status"] == "Available", frames[0]
    assert frames[1][3]["status"] == "Faulted", frames[1]
    assert frames[2][3]["meterValue"] == [{"x": 1}], frames[2]
    print("SNAPSHOT TEST OK")


async def telemetry_snapshot_test():
    """Status and meter values are stored as sent, and the newest value wins."""
    cfg = build_config()
    s = sp.Splitter(cfg)
    base = sp.session_state(s)
    snap = sp.telemetry_snapshot(s)
    assert snap["status"] is None and snap["meter"] == {}, snap
    assert set(snap) == set(base) | {
        "status",
        "statusUpdatedAt",
        "meter",
        "meterUpdatedAt",
    }, snap

    s.track_telemetry("StatusNotification", {"connectorId": 1, "status": "Charging"})
    s.track_telemetry(
        "MeterValues",
        {
            "connectorId": 1,
            "transactionId": 42,
            "meterValue": [
                {
                    "timestamp": "2026-12-08T10:00:00Z",
                    "sampledValue": [
                        {
                            "value": "313014",
                            "measurand": "Energy.Active.Import.Register",
                            "unit": "Wh",
                        },
                        {"value": "7412.5", "measurand": "Power.Active.Import", "unit": "W"},
                        {"value": "32.1", "measurand": "Current.Import.Phase.L1", "unit": "A"},
                        {"value": "231.4", "measurand": "Voltage", "unit": "V"},
                        {"value": "88", "measurand": "Temperature", "unit": "C"},
                        {"value": "0", "measurand": "Power.Active.Export", "unit": "W"},
                    ],
                }
            ],
        },
    )
    snap = sp.telemetry_snapshot(s)
    assert snap["status"] == "Charging", snap
    assert snap["meter"]["Power.Active.Import"] == {"value": 7412.5, "unit": "W"}, snap
    assert snap["meter"]["Energy.Active.Import.Register"] == {
        "value": 313014.0,
        "unit": "Wh",
    }, snap
    assert "Temperature" not in snap["meter"], snap
    assert "Power.Active.Export" not in snap["meter"], snap
    assert snap["meterUpdatedAt"].endswith("Z"), snap
    assert snap["statusUpdatedAt"].endswith("Z"), snap

    # A newer frame replaces the value instead of keeping two entries.
    s.track_telemetry(
        "MeterValues",
        {
            "connectorId": 1,
            "transactionId": 42,
            "meterValue": [
                {
                    "sampledValue": [
                        {"value": "7450", "measurand": "Power.Active.Import", "unit": "W"}
                    ]
                }
            ],
        },
    )
    snap = sp.telemetry_snapshot(s)
    assert snap["meter"]["Power.Active.Import"]["value"] == 7450.0, snap
    assert len(snap["meter"]) == 4, snap["meter"]

    # A sample without a measurand is the active energy register (OCPP 1.6).
    s.track_telemetry(
        "MeterValues",
        {
            "connectorId": 1,
            "transactionId": 42,
            "meterValue": [{"sampledValue": [{"value": "313100", "unit": "Wh"}]}],
        },
    )
    snap = sp.telemetry_snapshot(s)
    assert snap["meter"]["Energy.Active.Import.Register"]["value"] == 313100.0, snap

    # A broken frame must not crash the proxy or wipe the last good reading.
    s.track_telemetry(
        "MeterValues",
        {
            "connectorId": 1,
            "meterValue": [
                {"sampledValue": [{"value": "n/a", "measurand": "Power.Active.Import"}]}
            ],
        },
    )
    s.track_telemetry("MeterValues", {"connectorId": 1, "meterValue": "not a list"})
    s.track_telemetry("Heartbeat", {})
    snap = sp.telemetry_snapshot(s)
    assert snap["meter"]["Power.Active.Import"]["value"] == 7450.0, snap

    # /state keeps its exact keys: image-follow parses it field by field.
    assert "meter" not in sp.session_state(s)
    print("TELEMETRY SNAPSHOT TEST OK")


async def overflow_test():
    """A full shadow buffer must count and log drops, not lose frames silently."""
    cfg = build_config()
    s = sp.Splitter(cfg)
    s.shadow = None
    frame = json.dumps(
        [2, "m-1", "MeterValues", {"connectorId": 1, "transactionId": 1, "meterValue": []}]
    )
    records = []

    class Capture(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    class FakeShadow:
        closed = False

        def __init__(self):
            self.sent = []

        async def send(self, raw):
            self.sent.append(raw)

    handler = Capture()
    sp.LOG.addHandler(handler)
    try:
        for index in range(sp.SHADOW_BUFFER_LIMIT):
            await s.mirror_to_shadow(frame, "m-%d" % index)
        assert len(s.shadow_buffer) == sp.SHADOW_BUFFER_LIMIT, len(s.shadow_buffer)
        assert s.stats["shadow_dropped"] == 0, s.stats
        await s.mirror_to_shadow(frame, "overflow-1")
        await s.mirror_to_shadow(frame, "overflow-2")
        assert len(s.shadow_buffer) == sp.SHADOW_BUFFER_LIMIT, "the buffer must stay bounded"
        assert s.stats["shadow_dropped"] == 2, s.stats
        state = sp.session_state(s)
        assert state["shadowDropped"] == 2, state
        assert state["shadowBuffered"] == sp.SHADOW_BUFFER_LIMIT, state
        warnings = [line for line in records if "shadow buffer full" in line]
        assert len(warnings) == 2, records
        assert "2 dropped in total" in warnings[-1], warnings

        s.shadow = FakeShadow()
        await s.flush_shadow()
        assert len(s.shadow.sent) == sp.SHADOW_BUFFER_LIMIT, len(s.shadow.sent)
        assert s.shadow_buffer == [], s.shadow_buffer
        assert any("drop 2 frames" in line for line in records), records
        assert s.stats["shadow_dropped"] == 2, s.stats
    finally:
        sp.LOG.removeHandler(handler)
    print("OVERFLOW TEST OK")


async def flush_failure_test():
    """A flush that fails part-way must count the frames it could not send."""
    cfg = build_config()
    s = sp.Splitter(cfg)
    s.shadow = None
    frame = json.dumps(
        [2, "m-1", "MeterValues", {"connectorId": 1, "transactionId": 1, "meterValue": []}]
    )
    for index in range(5):
        await s.mirror_to_shadow(frame, "m-%d" % index)
    assert len(s.shadow_buffer) == 5, len(s.shadow_buffer)
    assert s.stats["shadow_dropped"] == 0, s.stats

    records = []

    class Capture(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    class FailingShadow:
        closed = False

        def __init__(self, fail_at):
            self.sent = []
            self.fail_at = fail_at

        async def send(self, raw):
            if len(self.sent) == self.fail_at:
                raise ConnectionResetError("shadow went away mid-flush")
            self.sent.append(raw)

    handler = Capture()
    sp.LOG.addHandler(handler)
    try:
        s.shadow = FailingShadow(fail_at=2)
        await s.flush_shadow()
    finally:
        sp.LOG.removeHandler(handler)

    assert len(s.shadow.sent) == 2, len(s.shadow.sent)
    assert s.shadow_buffer == [], "the flush owns the frames it took"
    assert s.stats["cp_shadow"] == 2, s.stats
    assert s.stats["shadow_dropped"] == 3, s.stats
    state = sp.session_state(s)
    assert state["shadowDropped"] == 3, state
    assert state["shadowBuffered"] == 0, state
    assert any("3 buffered frames dropped" in line for line in records), records
    print("FLUSH FAILURE TEST OK")


def policy_test():
    """Direct unit test of the arbitration rules."""
    p = sp.Policy("idle-only", allow_remote=False, cooldown=60)
    assert p.decide("GetConfiguration")[0] is True
    assert p.decide("SetChargingProfile")[0] is True, "idle: profile allowed"
    assert p.decide("RemoteStartTransaction")[0] is False, "session belongs to upstream"
    assert p.decide("Reset")[0] is True, "idle reset allowed"
    assert p.decide("Reset")[0] is False, "reset cooldown"

    p.observe("StartTransaction", {"transactionId": 4103, "connectorId": 1})
    assert p.tx_active == 4103
    assert p.decide("SetChargingProfile")[0] is False, "no profile changes mid-session"
    assert p.decide("ChangeConfiguration")[0] is False
    assert p.decide("UnlockConnector")[0] is False
    assert p.decide("GetConfiguration")[0] is True, "reads always allowed"

    p.observe("StopTransaction", {"transactionId": 4103})
    assert p.tx_active is None
    assert p.decide("SetChargingProfile")[0] is True

    monitor = sp.Policy("monitor", allow_remote=False, cooldown=60)
    assert monitor.decide("SetChargingProfile")[0] is False
    assert monitor.decide("TriggerMessage")[0] is True

    opened = sp.Policy("open", allow_remote=True, cooldown=0)
    assert opened.decide("RemoteStartTransaction")[0] is True

    # Hot reload changes settings but keeps arbitration state.
    reloaded = sp.Policy("idle-only", allow_remote=False, cooldown=60)
    reloaded.observe("StartTransaction", {"transactionId": 99})
    mode, allow_remote, cooldown = reloaded.apply_config(
        {"mode": "monitor", "allow_remote": True, "cooldown_seconds": 5}
    )
    assert (mode, allow_remote, cooldown) == ("monitor", True, 5)
    assert reloaded.tx_active == 99, "reload must keep the tracked transaction"
    try:
        reloaded.apply_config({"mode": "nonsense"})
    except ValueError:
        pass
    else:
        raise AssertionError("an unknown policy mode must be rejected")
    print("POLICY TEST OK")


async def config_test():
    """Configuration comes from flags or environment and is validated."""
    cfg = sp.config_from_args(
        [
            "--port",
            "9099",
            "--upstream-url",
            "wss://csms.example.com:8443/ocpp?tenant=acme",
            "--shadow-url",
            "wss://ha.example.com/ocpp",
            "--policy",
            "monitor",
            "--cooldown",
            "5",
        ]
    )
    assert (cfg.upstream_scheme, cfg.upstream_host, cfg.upstream_port) == (
        "wss",
        "csms.example.com",
        8443,
    ), cfg.upstream_uri
    assert cfg.upstream_path == "/ocpp?tenant=acme", cfg.upstream_path
    assert cfg.upstream_hosts == [], "no pinning configured"
    assert (cfg.shadow_scheme, cfg.shadow_host, cfg.shadow_port) == (
        "wss",
        "ha.example.com",
        443,
    ), cfg.shadow_url
    assert cfg.shadow_path == "/ocpp", cfg.shadow_path
    assert cfg.shadow_url == "wss://ha.example.com:443/ocpp", cfg.shadow_url
    assert cfg.shadow_enabled is True
    assert cfg.port == 9099 and cfg.policy == "monitor" and cfg.cooldown == 5
    assert cfg.state_path == "/state", cfg.state_path

    # No shadow URL at all: the proxy must run as a plain single-CSMS relay.
    plain = sp.config_from_args(["--upstream-url", "ws://csms.example.com"])
    assert plain.shadow_enabled is False, plain.shadow_url
    assert (plain.upstream_scheme, plain.upstream_port) == ("ws", 80)

    # Pinned TCP targets, including explicit ports and an IPv6 literal.
    pinned = sp.config_from_args(
        [
            "--upstream-url",
            "wss://csms.example.com",
            "--upstream-hosts",
            "10.0.0.10,10.0.0.11:8443,[2001:db8::1]:443",
        ]
    )
    assert pinned.upstream_hosts == [
        ("10.0.0.10", 443),
        ("10.0.0.11", 8443),
        ("2001:db8::1", 443),
    ], pinned.upstream_hosts

    # Path joining: a configured upstream path keeps the charge point path.
    s = sp.Splitter(pinned)
    assert s.upstream_target_path("/EXAMPLE-CP-1") == "/EXAMPLE-CP-1"
    rooted = sp.Splitter(
        sp.config_from_args(
            ["--upstream-url", "wss://csms.example.com/ocpp", "--upstream-hosts", ""]
        )
    )
    assert rooted.upstream_target_path("/CP-1") == "/ocpp/CP-1"

    for bad in ("http://csms.example.com", "", "ws://"):
        try:
            sp.config_from_args(["--upstream-url", bad])
        except SystemExit:
            continue
        raise AssertionError("invalid upstream url accepted: %r" % (bad,))

    assert sp.sanitize_cpid("EXAMPLE-CP-1") == "example_cp_1"
    print("CONFIG TEST OK")


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    asyncio.run(routing_test())
    policy_test()
    asyncio.run(snapshot_test())
    asyncio.run(telemetry_snapshot_test())
    asyncio.run(overflow_test())
    asyncio.run(flush_failure_test())
    asyncio.run(config_test())
    print("SELFTEST OK")
