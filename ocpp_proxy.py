#!/usr/bin/env python3
"""OCPP 1.6-J proxy that fans one charge point out to two CSMS back ends.

A charge point speaks OCPP over exactly one WebSocket to one CSMS.  This
process terminates that WebSocket, opens its own session to the real CSMS
("upstream"), and in parallel replays the charge point's messages to a second
CSMS ("shadow", typically Home Assistant) as if the charge point had connected
there too.

Routing rules:
  * charge point -> upstream: every frame, unchanged.
  * charge point -> shadow:   CALLs only, with their ids rewritten so shadow
                              replies never reach upstream.
  * shadow -> charge point:   CALLs pass the arbitration policy; allowed ones
                              are sent through the charge point session with a
                              rewritten id.  The answer goes back to the shadow
                              and never to upstream.
  * upstream -> charge point: every frame, unchanged.

Policy ("who may command the charge point"):
  read     GetConfiguration, GetDiagnostics, GetLocalListVersion,
           GetCompositeSchedule, DataTransfer, TriggerMessage, Heartbeat
           -> always allowed (they do not change charging).
  control  SetChargingProfile, ClearChargingProfile, ChangeConfiguration,
           ChangeAvailability, SendLocalList, ReserveNow, CancelReservation
           -> allowed only while no transaction is running, because the
              upstream CSMS owns the active session.
  session  RemoteStartTransaction, RemoteStopTransaction
           -> rejected unless remote session control is enabled.
  danger   Reset, UnlockConnector, UpdateFirmware
           -> allowed when idle and at most once per cooldown.
  policy=monitor rejects everything except the read class; policy=open allows
  everything and only logs the decisions.

Configuration is taken from the environment and may be overridden by command
line flags; see docs/configuration.md and `--help` for every setting.
"""

import argparse
import asyncio
import json
import logging
import os
import signal
import socket
import ssl
import sys
import time
import urllib.parse
from http import HTTPStatus

import websockets

LOG = logging.getLogger("ocpp-proxy")

READ_ACTIONS = {
    "GetConfiguration",
    "GetDiagnostics",
    "GetLocalListVersion",
    "GetCompositeSchedule",
    "DataTransfer",
    "TriggerMessage",
    "Heartbeat",
}
CONTROL_ACTIONS = {
    "SetChargingProfile",
    "ClearChargingProfile",
    "ChangeConfiguration",
    "ChangeAvailability",
    "SendLocalList",
    "ReserveNow",
    "CancelReservation",
}
SESSION_ACTIONS = {"RemoteStartTransaction", "RemoteStopTransaction"}
DANGER_ACTIONS = {"Reset", "UnlockConnector", "UpdateFirmware"}

HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
    "host",
    "sec-websocket-key",
    "sec-websocket-version",
    "sec-websocket-extensions",
    "sec-websocket-accept",
    "sec-websocket-protocol",
}

ENV_PREFIX = "OCPP_"

# Frames held for a shadow that is down. The mirror is a copy of the charge
# point's traffic, so the queue is bounded: past this limit a frame is dropped,
# counted and logged instead of letting the buffer grow with every MeterValues
# of a long session.
SHADOW_BUFFER_LIMIT = 200

# Readings kept for the local snapshot. The list is fixed on purpose: the charge
# point sends many measurands, and a consumer on the LAN only needs the ones a
# charger dashboard shows. Units stay exactly as the charge point sent them.
METERED_MEASURANDS = (
    "Energy.Active.Import.Register",
    "Power.Active.Import",
    "Power.Active.Import.Phase.L1",
    "Power.Active.Import.Phase.L2",
    "Power.Active.Import.Phase.L3",
    "Current.Import",
    "Current.Import.Phase.L1",
    "Current.Import.Phase.L2",
    "Current.Import.Phase.L3",
    "Voltage",
    "Voltage.Phase.L1",
    "Voltage.Phase.L2",
    "Voltage.Phase.L3",
)


def utc_stamp():
    """Second-resolution UTC timestamp in the form OCPP and ISO-8601 use."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def short(text, limit=240):
    text = text if isinstance(text, str) else repr(text)
    return text if len(text) <= limit else text[:limit] + "..."


def sanitize_cpid(cpid):
    """Make a charge point id acceptable to Home Assistant entity ids."""
    cleaned = "".join(c if (c.isalnum() or c == "_") else "_" for c in cpid)
    return cleaned.lower().strip("_") or "charge_point"


def classify(raw):
    """Return (type, id, action) for an OCPP-J frame, or (None, None, None)."""
    try:
        msg = json.loads(raw)
    except Exception:
        return None, None, None
    if not isinstance(msg, list) or not msg:
        return None, None, None
    mtype = msg[0]
    mid = msg[1] if len(msg) > 1 else None
    action = msg[2] if mtype == 2 and len(msg) > 2 else None
    return mtype, mid, action


def parse_ws_url(url, setting="upstream url"):
    """Split a ws:// or wss:// URL into (scheme, host, port, path)."""
    url = (url or "").strip()
    if not url:
        raise ValueError("%s is required (for example wss://csms.example.com/ocpp)" % setting)
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("ws", "wss"):
        raise ValueError("%s must start with ws:// or wss://, got %r" % (setting, url))
    if not parts.hostname:
        raise ValueError("%s has no host: %r" % (setting, url))
    port = parts.port or (443 if parts.scheme == "wss" else 80)
    path = parts.path or ""
    if parts.query:
        path = "%s?%s" % (path, parts.query)
    return parts.scheme, parts.hostname, port, path


def parse_host_list(text, default_port):
    """Turn "10.0.0.10,10.0.0.11:8080" into [(host, port), ...].

    Pinning TCP targets is optional; it exists so an inline gateway can send
    traffic to a known address even when local DNS is wrong or missing.
    """
    targets = []
    for item in (text or "").split(","):
        item = item.strip()
        if not item:
            continue
        if item.startswith("["):  # bare IPv6 literal with brackets
            host, _, rest = item[1:].partition("]")
            port = int(rest.lstrip(":") or default_port)
        elif item.count(":") == 1:
            host, _, port_text = item.partition(":")
            port = int(port_text or default_port)
        else:
            host, port = item, default_port
        targets.append((host, port))
    return targets


class Config:
    """Runtime configuration; built from environment values and CLI flags."""

    def __init__(self, values):
        self.bind = values["bind"]
        self.port = int(values["port"])
        self.debug = bool(values["debug"])
        self.policy = values["policy"]
        self.policy_file = values["policy_file"]
        self.allow_remote = bool(values["allow_remote"])
        self.cooldown = int(values["cooldown"])
        self.id_prefix = values["id_prefix"]
        self.health_path = values["health_path"]
        self.state_path = values["state_path"]
        self.snapshot_path = values.get("snapshot_path", "/snapshot")
        self.shadow_cpid = values["shadow_cpid"]

        scheme, host, port, path = parse_ws_url(values["upstream_url"], "OCPP_UPSTREAM_URL")
        self.upstream_scheme = scheme
        self.upstream_host = host
        self.upstream_port = port
        self.upstream_path = path
        self.upstream_hosts = parse_host_list(values["upstream_hosts"], port)

        if values["shadow_url"]:
            shadow_scheme, shadow_host, shadow_port, shadow_path = parse_ws_url(
                values["shadow_url"], "OCPP_SHADOW_URL"
            )
            self.shadow_scheme = shadow_scheme
            self.shadow_host = shadow_host
            self.shadow_port = shadow_port
            self.shadow_path = shadow_path
            self.shadow_url = "%s://%s:%d%s" % (
                shadow_scheme,
                shadow_host,
                shadow_port,
                shadow_path.rstrip("/"),
            )
        else:
            self.shadow_scheme = ""
            self.shadow_host = ""
            self.shadow_port = 0
            self.shadow_path = ""
            self.shadow_url = ""

        self.upstream_uri = "%s://%s:%d%s (pinned: %s)" % (
            self.upstream_scheme,
            self.upstream_host,
            self.upstream_port,
            self.upstream_path or "/",
            ", ".join("%s:%d" % target for target in self.upstream_hosts) or "no",
        )

    @property
    def shadow_enabled(self):
        return bool(self.shadow_url)


def env_default(name, fallback):
    return os.getenv(ENV_PREFIX + name, fallback)


def build_parser():
    p = argparse.ArgumentParser(
        description="OCPP 1.6-J proxy for one charge point and two CSMS back ends.",
        epilog="Every flag has an environment equivalent, for example "
        "--upstream-url <-> OCPP_UPSTREAM_URL.",
    )
    p.add_argument("--bind", default=env_default("BIND", "0.0.0.0"),
                   help="address to listen on [OCPP_BIND]")
    p.add_argument("--port", default=env_default("PORT", "8080"),
                   help="port to listen on [OCPP_PORT]")
    p.add_argument("--upstream-url", default=env_default("UPSTREAM_URL", ""),
                   help="ws:// or wss:// URL of the real CSMS [OCPP_UPSTREAM_URL]")
    p.add_argument("--upstream-hosts", default=env_default("UPSTREAM_HOSTS", ""),
                   help="optional comma separated host[:port] list to connect to "
                        "instead of resolving the upstream host [OCPP_UPSTREAM_HOSTS]")
    p.add_argument("--shadow-url", default=env_default("SHADOW_URL", ""),
                   help="ws:// or wss:// base URL of the second CSMS (Home Assistant); "
                        "empty disables the shadow session [OCPP_SHADOW_URL]")
    p.add_argument("--shadow-cpid", default=env_default("SHADOW_CPID", ""),
                   help="charge point id to present to the shadow CSMS "
                        "[OCPP_SHADOW_CPID, default: sanitized charge point path]")
    p.add_argument("--policy", default=env_default("POLICY", "idle-only"),
                   choices=["idle-only", "monitor", "open"],
                   help="command arbitration mode [OCPP_POLICY]")
    p.add_argument("--policy-file", default=env_default("POLICY_FILE", ""),
                   help="JSON policy document reloaded when it changes on disk "
                        "[OCPP_POLICY_FILE]")
    p.add_argument("--allow-remote",
                   action="store_true",
                   default=env_default("ALLOW_REMOTE", "").lower() in ("1", "true", "yes", "on"),
                   help="let the shadow CSMS start and stop transactions [OCPP_ALLOW_REMOTE]")
    p.add_argument("--cooldown", default=env_default("COOLDOWN", "60"),
                   help="seconds between two Reset/UnlockConnector/UpdateFirmware "
                        "commands from the shadow CSMS [OCPP_COOLDOWN]")
    p.add_argument("--id-prefix", default=env_default("ID_PREFIX", "h-"),
                   help="prefix added to message ids sent to the shadow CSMS [OCPP_ID_PREFIX]")
    p.add_argument("--health-path", default=env_default("HEALTH_PATH", "/healthz"),
                   help="HTTP path answered with 200 OK for load balancers and "
                        "probes [OCPP_HEALTH_PATH]")
    p.add_argument("--state-path", default=env_default("STATE_PATH", "/state"),
                   help="HTTP path answered with the session state as JSON, so an "
                        "updater can wait for the end of a transaction instead "
                        "of restarting inside one [OCPP_STATE_PATH]")
    p.add_argument("--snapshot-path", default=env_default("SNAPSHOT_PATH", "/snapshot"),
                   help="HTTP path answered with the charger's last status and "
                        "meter readings, so a device on the same network can "
                        "read them without internet or Home Assistant "
                        "[OCPP_SNAPSHOT_PATH]")
    p.add_argument("--debug", action="store_true",
                   default=env_default("DEBUG", "").lower() in ("1", "true", "yes", "on"),
                   help="log at DEBUG and keep the websockets library chatty [OCPP_DEBUG]")
    return p


def config_from_args(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return Config(
            {
                "bind": args.bind,
                "port": args.port,
                "debug": args.debug,
                "policy": args.policy,
                "policy_file": args.policy_file,
                "allow_remote": args.allow_remote,
                "cooldown": args.cooldown,
                "id_prefix": args.id_prefix,
                "health_path": args.health_path,
                "state_path": args.state_path,
                "snapshot_path": args.snapshot_path,
                "shadow_cpid": args.shadow_cpid,
                "upstream_url": args.upstream_url,
                "upstream_hosts": args.upstream_hosts,
                "shadow_url": args.shadow_url,
            }
        )
    except ValueError as exc:
        raise SystemExit("configuration error: %s" % (exc,))


class Policy:
    """Decides whether a shadow (Home Assistant) command may reach the charger."""

    def __init__(self, mode="idle-only", allow_remote=False, cooldown=60):
        self.mode = mode
        self.allow_remote = allow_remote
        self.cooldown = cooldown
        self.last_danger = {}
        self.tx_active = None  # transaction id reported by the charge point
        self.counters = {"allow": 0, "reject": 0}

    def apply_config(self, config):
        """Take over a policy document (hot reload, no restart).

        Only settings change; the tracked transaction and the cooldown clock
        are kept, so reloading never resets arbitration state.
        """
        mode = config.get("mode", self.mode)
        if mode not in ("idle-only", "monitor", "open"):
            raise ValueError("unknown policy mode %r" % (mode,))
        self.mode = mode
        self.allow_remote = bool(config.get("allow_remote", self.allow_remote))
        self.cooldown = int(config.get("cooldown_seconds", self.cooldown))
        return self.mode, self.allow_remote, self.cooldown

    # -- charge point state -------------------------------------------------

    def observe(self, action, payload):
        """Track whether a transaction is running (the upstream CSMS owns it)."""
        if action == "StartTransaction":
            self.tx_active = payload.get("transactionId") or self.tx_active
            LOG.info("policy: transaction %s became active", self.tx_active)
        elif action == "StopTransaction":
            LOG.info("policy: transaction %s ended", payload.get("transactionId"))
            if payload.get("transactionId") in (None, self.tx_active):
                self.tx_active = None
        elif action == "MeterValues" and self.tx_active is None:
            tx = payload.get("transactionId")
            if tx not in (None, 0):
                self.tx_active = tx
                LOG.info("policy: transaction %s inferred from MeterValues", tx)
        elif action == "StatusNotification" and payload.get("status") == "Available":
            # An available connector cannot hold a running transaction.
            if self.tx_active is not None and payload.get("connectorId"):
                LOG.info(
                    "policy: connector available, assuming transaction %s ended",
                    self.tx_active,
                )
                self.tx_active = None

    # -- decisions ----------------------------------------------------------

    def decide(self, action):
        """Return (allowed, reason)."""
        if action in READ_ACTIONS:
            return True, "read-only"
        if self.mode == "open":
            return True, "policy=open"
        if self.mode == "monitor":
            return False, "policy=monitor"
        if action in CONTROL_ACTIONS:
            if self.tx_active is not None:
                return False, "transaction %s is owned by the upstream CSMS" % self.tx_active
            return True, "idle, upstream has no running transaction"
        if action in SESSION_ACTIONS:
            if self.allow_remote:
                return True, "remote session control enabled"
            return False, "session control belongs to the upstream CSMS"
        if action in DANGER_ACTIONS:
            if self.tx_active is not None:
                return False, "transaction %s is running" % self.tx_active
            now = time.monotonic()
            last = self.last_danger.get(action)
            if last is not None and now - last < self.cooldown:
                return False, "cooldown %.0fs after the previous %s" % (
                    self.cooldown - (now - last),
                    action,
                )
            self.last_danger[action] = time.monotonic()
            return True, "idle and outside the cooldown window"
        return True, "unclassified action, forwarded"


class Splitter:
    def __init__(self, cfg):
        self.cfg = cfg
        self.policy = Policy(cfg.policy, getattr(cfg, "allow_remote", False), cfg.cooldown)
        self.cp = None
        self.upstream = None
        self.shadow = None
        self.ha_pending = {}      # rewritten id -> original id from the shadow
        self.cp_to_shadow = {}    # rewritten id -> original id from the charger
        self.shadow_task = None
        self.shadow_ready = asyncio.Event()
        self.shadow_buffer = []   # frames held while the shadow is (re)connecting
        self.shadow_flush_mark = 0  # shadow_dropped value at the last flush
        self.boot_frame = None    # last BootNotification seen from the charge point
        self.snapshot = {}        # action (or action:connector) -> last CALL payload
        self.replay_seq = 0
        # Local telemetry for /snapshot: the charge point is the only writer,
        # and every field keeps the last value it sent, not a computed average.
        self.status = None
        self.status_updated = None
        self.meter = {}           # measurand -> {"value": float, "unit": str}
        self.meter_updated = None
        self.stats = {
            "cp_up": 0,
            "up_cp": 0,
            "cp_shadow": 0,
            "shadow_cp": 0,
            "shadow_dropped": 0,
        }

    @property
    def shadow_enabled(self):
        return bool(getattr(self.cfg, "shadow_url", ""))

    # ---------------------------------------------------------------- setup

    async def handle(self, ws, path=None):
        peer = getattr(ws, "remote_address", None)
        # websockets >= 12 no longer passes the path to the handler.
        path = (
            getattr(getattr(ws, "request", None), "path", None)
            or getattr(ws, "path", None)
            or path
            or "/"
        )
        LOG.info("charge point connected from %s path=%s", peer, path)

        headers = getattr(ws, "request_headers", {}) or {}
        auth = headers.get("Authorization")
        proto = headers.get("Sec-WebSocket-Protocol")
        LOG.info(
            "handshake: path=%s subprotocol=%s authorization=%s",
            path,
            proto or getattr(ws, "subprotocol", None),
            "present" if auth else "absent",
        )

        try:
            self.upstream = await self.connect_upstream(path, headers)
        except Exception as exc:  # noqa: BLE001 - we want it in the log
            LOG.error("upstream connect failed: %r", exc)
            await ws.close(code=1011, reason="upstream unavailable")
            return
        LOG.info("upstream connected (%s)", self.cfg.upstream_uri)

        self.cp = ws
        if self.shadow_enabled:
            self.shadow_task = asyncio.ensure_future(self.shadow_supervisor(path))
            try:
                await asyncio.wait_for(self.shadow_ready.wait(), timeout=8)
                LOG.info("shadow ready before charge point traffic")
            except asyncio.TimeoutError:
                LOG.warning("shadow not ready after 8s; buffering charge point frames")

        try:
            await asyncio.gather(
                self.cp_loop(),
                self.upstream_loop(),
                self.shadow_loop(),
            )
        except Exception as exc:  # noqa: BLE001
            LOG.warning("session ended: %r", exc)
        finally:
            LOG.info("charge point %s disconnected; stats=%s", path, self.stats)
            await self.shutdown()

    def upstream_target_path(self, path):
        """Combine the configured upstream path with the charge point path."""
        base = (getattr(self.cfg, "upstream_path", "") or "").strip()
        cp_path = path if path.startswith("/") else "/" + path
        if base in ("", "/"):
            return cp_path
        if base.endswith("/") and cp_path.startswith("/"):
            return base.rstrip("/") + cp_path
        return base + cp_path

    async def connect_upstream(self, path, headers):
        extra = [
            (k, v) for k, v in (headers.items() if headers else [])
            if k.lower() not in HOP_BY_HOP and k.lower() != "authorization"
        ]
        if headers and headers.get("Authorization"):
            extra.append(("Authorization", headers["Authorization"]))

        scheme = getattr(self.cfg, "upstream_scheme", "ws")
        host = self.cfg.upstream_host
        port = self.cfg.upstream_port
        target_path = self.upstream_target_path(path)
        uri = "%s://%s:%d%s" % (scheme, host, port, target_path)

        ssl_context = None
        if scheme == "wss":
            ssl_context = ssl.create_default_context()

        targets = getattr(self.cfg, "upstream_hosts", []) or [(host, port)]
        last = None
        for target_host, target_port in targets:
            kwargs = {}
            if (target_host, target_port) != (host, port):
                # Connect to a pinned address; for TLS keep verifying the
                # configured host name.
                kwargs["host"] = target_host
                kwargs["port"] = target_port
                if ssl_context is not None:
                    kwargs["server_hostname"] = host
            try:
                conn = await websockets.connect(
                    uri,
                    extra_headers=extra,
                    subprotocols=["ocpp1.6"],
                    ping_interval=None,
                    max_size=2 ** 22,
                    open_timeout=8,
                    ssl=ssl_context,
                    **kwargs,
                )
                LOG.info("upstream via %s:%d (%s)", target_host, target_port, uri)
                return conn
            except Exception as exc:  # noqa: BLE001
                last = exc
                LOG.warning(
                    "upstream %s via %s:%d failed: %r", uri, target_host, target_port, exc
                )
        raise last or RuntimeError("no upstream address configured")

    async def shadow_supervisor(self, path):
        """Keep a shadow (Home Assistant) session alive for this charge point."""
        # Home Assistant's OCPP integration only accepts charge point ids that
        # match ^[0-9a-z_]+$, while the upstream id may be EXAMPLE-CP-1.
        shadow_cpid = getattr(self.cfg, "shadow_cpid", "") or sanitize_cpid(
            path.strip("/")
        )
        base_path = (getattr(self.cfg, "shadow_path", "") or "").rstrip("/")
        url = "%s://%s:%d%s/%s" % (
            self.cfg.shadow_scheme,
            self.cfg.shadow_host,
            self.cfg.shadow_port,
            base_path,
            shadow_cpid,
        )
        delay = 2
        while self.cp is not None and not self.cp.closed:
            try:
                conn = await websockets.connect(
                    url,
                    subprotocols=["ocpp1.6"],
                    ping_interval=20,
                    max_size=2 ** 22,
                    open_timeout=8,
                    ssl=ssl.create_default_context()
                    if self.cfg.shadow_scheme == "wss"
                    else None,
                )
            except Exception as exc:  # noqa: BLE001
                LOG.warning("shadow %s failed: %r (retry in %ss)", url, exc, delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30)
                continue

            LOG.info("shadow connected: %s", url)
            self.shadow = conn
            self.shadow_ready.set()
            started = time.monotonic()
            await self.greet_shadow()
            await self.flush_shadow()
            await self.replay_snapshot()
            await conn.wait_closed()
            lifetime = time.monotonic() - started
            self.shadow = None
            self.shadow_ready.clear()
            # Home Assistant closes the socket while the charge point is not
            # configured yet (it starts a discovery flow and returns), so a
            # short-lived connection must not turn into a reconnect storm.
            if lifetime < 10:
                delay = min(max(delay, 5) * 2, 60)
            else:
                delay = 2
            LOG.warning(
                "shadow disconnected after %.1fs; reconnect in %ss", lifetime, delay
            )
            await asyncio.sleep(delay)

    async def shutdown(self):
        for conn in (self.shadow, self.upstream, self.cp):
            if conn is not None:
                try:
                    await conn.close(code=1001, reason="proxy restarting")
                except Exception:  # noqa: BLE001
                    pass
        self.shadow = self.upstream = self.cp = None

    # ----------------------------------------------------------------- loops

    async def cp_loop(self):
        async for raw in self.cp:
            mtype, mid, action = classify(raw)
            if mtype in (3, 4) and mid in self.ha_pending:
                original = self.ha_pending.pop(mid)
                LOG.info("CP -> shadow result %s (shadow id %s)", mid, original)
                payload = json.loads(raw)
                payload[1] = original
                await self.send_shadow(json.dumps(payload))
                continue
            if mtype == 2:
                LOG.info("CP -> upstream call %s %s", action, short(raw))
                try:
                    payload = json.loads(raw)
                    if (
                        isinstance(payload, list)
                        and len(payload) > 3
                        and isinstance(payload[3], dict)
                    ):
                        self.policy.observe(action, payload[3])
                        self.remember(action, payload[3])
                        self.track_telemetry(action, payload[3])
                except Exception:  # noqa: BLE001
                    pass
            self.stats["cp_up"] += 1
            await self.upstream.send(raw)
            if mtype == 2:
                await self.mirror_to_shadow(raw, mid)

    async def upstream_loop(self):
        async for raw in self.upstream:
            mtype, mid, action = classify(raw)
            if mtype == 2:
                LOG.info("upstream -> CP call %s %s", action, short(raw))
            self.stats["up_cp"] += 1
            await self.cp.send(raw)

    async def shadow_loop(self):
        """Read shadow -> charge point traffic, following reconnects."""
        if not self.shadow_enabled:
            return
        while self.cp is not None and not self.cp.closed:
            await self.shadow_ready.wait()
            conn = self.shadow
            if conn is None:
                continue
            try:
                await self._shadow_read(conn)
            except Exception as exc:  # noqa: BLE001
                LOG.warning("shadow read ended: %r", exc)
                return

    async def _shadow_read(self, conn):
        async for raw in conn:
            mtype, mid, action = classify(raw)
            if mtype in (3, 4):
                # Answer to a mirrored CP call; nothing to do with it.
                self.cp_to_shadow.pop(mid, None)
                if mtype == 4:
                    LOG.info("shadow rejected mirrored call %s: %s", mid, short(raw))
                continue
            if mtype != 2:
                continue

            allowed, reason = self.policy.decide(action)
            if not allowed:
                self.policy.counters["reject"] += 1
                LOG.warning("POLICY reject %s: %s", action, reason)
                await self.send_shadow(json.dumps([3, mid, {"status": "Rejected"}]))
                continue
            self.policy.counters["allow"] += 1
            LOG.info("POLICY allow %s: %s", action, reason)

            new_id = "%s%s" % (self.cfg.id_prefix, mid)
            payload = json.loads(raw)
            payload[1] = new_id
            self.ha_pending[new_id] = mid
            LOG.info("shadow -> CP call %s (%s) id=%s", action, short(payload), new_id)
            self.stats["shadow_cp"] += 1
            try:
                await self.cp.send(json.dumps(payload))
            except Exception as exc:  # noqa: BLE001
                LOG.warning("shadow -> CP send failed: %r", exc)

    # --------------------------------------------------------------- helpers

    def hold_for_shadow(self, frame, action):
        """Queue a frame for the shadow, or count and log it when the queue is full.

        The mirror must never grow without bound while Home Assistant is away, and
        it must never lose a frame silently either: past the limit the frame is
        dropped, counted in ``stats["shadow_dropped"]`` and reported in the log and
        on ``/state``.
        """
        if len(self.shadow_buffer) < SHADOW_BUFFER_LIMIT:
            self.shadow_buffer.append(frame)
            LOG.info("shadow unavailable, buffered %s", action)
            return
        self.stats["shadow_dropped"] += 1
        LOG.warning(
            "shadow buffer full (%d frames); dropped %s, %d dropped in total",
            SHADOW_BUFFER_LIMIT,
            action,
            self.stats["shadow_dropped"],
        )

    async def mirror_to_shadow(self, raw, mid):
        if not self.shadow_enabled:
            return
        new_id = "%s%s" % (self.cfg.id_prefix, mid)
        payload = json.loads(raw)
        payload[1] = new_id
        self.cp_to_shadow[new_id] = mid
        frame = json.dumps(payload)
        action = payload[2] if len(payload) > 2 else "?"
        if self.shadow is None or self.shadow.closed:
            self.hold_for_shadow(frame, action)
            return
        if action == "BootNotification":
            self.boot_frame = frame
        self.stats["cp_shadow"] += 1
        LOG.info("CP -> shadow mirror %s id=%s", action, new_id)
        try:
            await self.shadow.send(frame)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("CP -> shadow send failed: %r", exc)
            self.hold_for_shadow(frame, action)

    async def greet_shadow(self):
        """Replay the charge point's own BootNotification so the shadow initialises."""
        if not self.boot_frame or self.shadow is None:
            return
        try:
            await self.shadow.send(self.boot_frame)
            LOG.info("shadow greeted with replayed BootNotification")
        except Exception as exc:  # noqa: BLE001
            LOG.warning("shadow greet failed: %r", exc)

    async def flush_shadow(self):
        held, self.shadow_buffer = self.shadow_buffer, []
        dropped = self.stats["shadow_dropped"] - self.shadow_flush_mark
        self.shadow_flush_mark = self.stats["shadow_dropped"]
        if dropped:
            LOG.warning(
                "shadow was away long enough to drop %d frames; delivering %d buffered frames",
                dropped,
                len(held),
            )
        for index, frame in enumerate(held):
            try:
                await self.shadow.send(frame)
                self.stats["cp_shadow"] += 1
                LOG.info("CP -> shadow buffered frame flushed")
            except Exception as exc:  # noqa: BLE001
                unsent = len(held) - index
                self.stats["shadow_dropped"] += unsent
                LOG.warning(
                    "shadow flush failed: %r; %d buffered frames dropped", exc, unsent
                )
                return

    def remember(self, action, payload):
        """Keep the latest frame of each kind so a fresh shadow can be caught up."""
        if action == "StatusNotification":
            key = "StatusNotification:%s" % payload.get("connectorId")
        elif action in ("BootNotification", "StartTransaction", "MeterValues"):
            key = action
        else:
            return
        self.snapshot[key] = (action, payload)

    def track_telemetry(self, action, payload):
        """Keep the last charger status and meter readings for the local snapshot.

        Only values the charge point sent are stored; nothing is derived. OCPP
        1.6 treats a missing ``measurand`` as the active energy register, so an
        omitted field means energy here too.
        """
        if action == "StatusNotification":
            status = payload.get("status")
            if isinstance(status, str) and status:
                self.status = status
                self.status_updated = utc_stamp()
            return
        if action != "MeterValues":
            return
        entries = payload.get("meterValue")
        if not isinstance(entries, list):
            return
        stored = False
        for entry in entries:
            samples = entry.get("sampledValue") if isinstance(entry, dict) else None
            for sample in samples or []:
                if not isinstance(sample, dict):
                    continue
                measurand = sample.get("measurand") or "Energy.Active.Import.Register"
                if measurand not in METERED_MEASURANDS:
                    continue
                try:
                    value = float(sample["value"])
                except (KeyError, TypeError, ValueError):
                    continue
                self.meter[measurand] = {
                    "value": value,
                    "unit": str(sample.get("unit") or ""),
                }
                stored = True
        if stored:
            self.meter_updated = utc_stamp()

    async def replay_snapshot(self):
        """Push the current state to a shadow that just (re)connected.

        Home Assistant keeps the charge point's entities across a restart but
        starts without any of its state, so without this it shows unknown
        values until the charge point happens to send the next frame.  The
        BootNotification is not repeated here: greet_shadow already sent it.
        """
        if self.shadow is None or self.shadow.closed:
            return
        order = ("StatusNotification", "StartTransaction", "MeterValues")
        keys = [
            key
            for name in order
            for key in self.snapshot
            if key == name or key.startswith(name + ":")
        ]
        for key in keys:
            action, payload = self.snapshot[key]
            self.replay_seq += 1
            new_id = "%sreplay%d" % (self.cfg.id_prefix, self.replay_seq)
            frame = json.dumps([2, new_id, action, payload])
            try:
                await self.shadow.send(frame)
                LOG.info("shadow caught up with %s (id=%s)", key, new_id)
            except Exception as exc:  # noqa: BLE001
                LOG.warning("shadow catch-up for %s failed: %r", key, exc)
                return

    async def send_shadow(self, raw):
        if self.shadow is None or self.shadow.closed:
            return
        try:
            await self.shadow.send(raw)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("shadow send failed: %r", exc)


async def watch_policy_file(splitter, path, interval=10):
    """Reload the policy document when it changes on disk."""
    last = None
    while True:
        try:
            stamp = os.stat(path).st_mtime
            if stamp != last:
                with open(path, encoding="utf-8") as handle:
                    config = json.load(handle)
                mode, allow_remote, cooldown = splitter.policy.apply_config(config)
                LOG.info(
                    "policy reloaded from %s: mode=%s allow_remote=%s cooldown=%ss",
                    path,
                    mode,
                    allow_remote,
                    cooldown,
                )
                last = stamp
        except FileNotFoundError:
            if last is not None:
                LOG.warning("policy file %s disappeared; keeping current policy", path)
                last = None
        except Exception as exc:  # noqa: BLE001 - bad JSON must not kill the proxy
            LOG.warning("policy file %s not applied: %r", path, exc)
        await asyncio.sleep(interval)


def listen_socket(port, host="0.0.0.0"):
    """Return the socket handed over by systemd, or bind our own."""
    fds = int(os.environ.get("LISTEN_FDS", "0"))
    if fds:
        # systemd passes descriptors starting at 3 ("SD_LISTEN_FDS_START")
        return socket.fromfd(3, socket.AF_INET, socket.SOCK_STREAM)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((host, port))
    return sock


def session_state(splitter):
    """What a restart would interrupt; the policy tracks it already.

    ``shadowDropped`` and ``shadowBuffered`` expose the mirror queue from
    outside the log: frames lost while the observer was away, and frames still
    waiting to be delivered.
    """
    transaction = splitter.policy.tx_active
    return {
        "idle": transaction is None,
        "transactionId": transaction,
        "chargePoint": splitter.cp is not None,
        "upstream": splitter.upstream is not None,
        "shadow": splitter.shadow is not None,
        "shadowDropped": splitter.stats["shadow_dropped"],
        "shadowBuffered": len(splitter.shadow_buffer),
    }


def telemetry_snapshot(splitter):
    """Session state plus the last charger status and meter readings.

    ``/state`` stays as it is because an updater polls it; this document exists
    for a device on the same LAN (a Victron GX, for example) that must show the
    charger while the internet and Home Assistant are unreachable.
    """
    snapshot = session_state(splitter)
    snapshot.update(
        {
            "status": splitter.status,
            "statusUpdatedAt": splitter.status_updated,
            "meter": splitter.meter,
            "meterUpdatedAt": splitter.meter_updated,
        }
    )
    return snapshot


async def serve(cfg):
    splitter = Splitter(cfg)

    async def handler(ws, path=None):
        await splitter.handle(ws, path)

    # Probe and port-scan noise is counted, not logged line by line: a
    # chatty log is what makes a flood look like our own hammering.
    stats = {"requests": 0, "last_report": time.monotonic()}
    health_path = getattr(cfg, "health_path", "/healthz")
    state_path = getattr(cfg, "state_path", "/state")
    snapshot_path = getattr(cfg, "snapshot_path", "/snapshot")

    def process_request(path, headers):
        route = path.split("?", 1)[0]
        if route == health_path:
            return (
                HTTPStatus.OK,
                [("Content-Type", "text/plain; charset=utf-8"), ("Cache-Control", "no-store")],
                b"ok\n",
            )
        if route == state_path:
            return (
                HTTPStatus.OK,
                [("Content-Type", "application/json"), ("Cache-Control", "no-store")],
                (json.dumps(session_state(splitter), sort_keys=True) + "\n").encode(),
            )
        if route == snapshot_path:
            return (
                HTTPStatus.OK,
                [("Content-Type", "application/json"), ("Cache-Control", "no-store")],
                (json.dumps(telemetry_snapshot(splitter), sort_keys=True) + "\n").encode(),
            )
        stats["requests"] += 1
        LOG.debug(
            "http request: %s host=%s ua=%s xff=%s",
            path,
            headers.get("Host"),
            headers.get("User-Agent"),
            headers.get("X-Forwarded-For"),
        )
        now = time.monotonic()
        if now - stats["last_report"] >= 60:
            LOG.info("handshake requests in the last minute: %d", stats["requests"])
            stats["requests"] = 0
            stats["last_report"] = now
        return None

    sock = listen_socket(cfg.port, cfg.bind)
    stop = asyncio.get_running_loop().create_future()
    policy_file = getattr(cfg, "policy_file", "")
    if policy_file:
        asyncio.ensure_future(watch_policy_file(splitter, policy_file))

    def request_stop(*_args):
        if not stop.done():
            LOG.info("stop requested; closing sessions with code 1001")
            stop.set_result(True)

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            asyncio.get_running_loop().add_signal_handler(sig, request_stop)
        except NotImplementedError:  # pragma: no cover - non-unix
            pass

    async with websockets.serve(
        handler,
        sock=sock,
        subprotocols=["ocpp1.6"],
        ping_interval=20,
        ping_timeout=20,
        max_size=2 ** 22,
        process_request=process_request,
    ) as server:
        LOG.info(
            "listening on %s:%d (socket activation: %s), upstream %s, shadow %s, policy=%s",
            cfg.bind,
            cfg.port,
            bool(int(os.environ.get("LISTEN_FDS", "0"))),
            cfg.upstream_uri,
            cfg.shadow_url or "disabled",
            cfg.policy,
        )
        await stop
        LOG.info("shutdown: policy counters %s", splitter.policy.counters)
        await splitter.shutdown()
        # A probe that connected and never sent its upgrade request would
        # otherwise hold the close for the whole handshake timeout (10s) and
        # systemd would SIGKILL us at TimeoutStopSec; give it a moment, then
        # leave without waiting for it.
        server.close(close_connections=False)
        # asyncio.wait_for() would not help here: it waits for the cancelled
        # task to finish, and wait_closed() only returns once the stuck
        # handshake times out.  asyncio.wait() gives up after the timeout
        # without waiting for the cancellation.
        closer = asyncio.ensure_future(server.wait_closed())
        _, still_open = await asyncio.wait({closer}, timeout=2)
        if still_open:
            LOG.warning("a connection kept the listener busy; exiting anyway")
        # asyncio.run() would still reap that handshake task, waiting out its
        # open_timeout (10s) and turning a clean stop into a SIGKILL.  The live
        # sessions are already closed above, so leave now.
        for log_handler in logging.getLogger().handlers:
            log_handler.flush()
        os._exit(0)


def main(argv=None):
    cfg = config_from_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if cfg.debug else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stdout,
    )
    # websockets logs every TCP probe as INFO ("connection closed",
    # "connection rejected (400)"); keep our own log for real sessions only.
    if not cfg.debug:
        logging.getLogger("websockets").setLevel(logging.WARNING)
    asyncio.run(serve(cfg))


if __name__ == "__main__":
    main()
