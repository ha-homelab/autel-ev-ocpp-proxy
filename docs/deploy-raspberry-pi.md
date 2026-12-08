# Raspberry Pi inline gateway

A Raspberry Pi with two network paths — the house LAN on Ethernet and the
charger on a second USB-Ethernet adapter (or on Wi-Fi, if the charger's network
is reachable) — can redirect the charger's OCPP traffic through the proxy
without changing anything on the charge point.

This is the "transparent" deployment: the charger keeps its configured CSMS
address, and the Pi rewrites the traffic on the way out.

## 1. Hardware and OS

- Raspberry Pi 4/5 or a Pi Zero 2 W for a single charger (the proxy is tiny:
  roughly 30 MB RAM, no measurable CPU).
- Raspberry Pi OS Lite 64-bit (Bookworm or newer) on a good SD card or SSD.
- Second network interface: a USB-Ethernet adapter for the charger segment is
  the most reliable option. Keep the charger on its own L2 segment; do not
  bridge it to the house LAN.
- The charger must reach the Pi's charger-side address. A static address on
  that interface (for example `192.0.2.10/24`) avoids surprises.

## 2. Install

```sh
sudo apt-get update
sudo apt-get install -y python3-venv nftables conntrack curl
git clone https://github.com/ha-homelab/autel-ev-ocpp-proxy.git
cd autel-ev-ocpp-proxy
sudo scripts/install-systemd.sh
sudoedit /etc/ocpp-proxy/ocpp-proxy.env
```

Set at least:

```sh
OCPP_PORT=8080
OCPP_UPSTREAM_URL=wss://csms.example.com/ocpp
OCPP_SHADOW_URL=ws://homeassistant.local:9000
OCPP_SHADOW_CPID=garage_charger
```

If DNS on the Pi is unreliable for the CSMS name, pin the addresses:

```sh
OCPP_UPSTREAM_HOSTS=198.51.100.10,203.0.113.5
```

Check it:

```sh
sudo systemctl restart ocpp-proxy.service
curl -sS http://127.0.0.1:8080/healthz
journalctl -u ocpp-proxy -f
```

## 3. Redirect the charger's traffic

Enable forwarding once:

```sh
echo 'net.ipv4.ip_forward=1' | sudo tee /etc/sysctl.d/90-ocpp-proxy.conf
sudo sysctl --system
```

Preview the rules (nothing is changed without `APPLY=1`):

```sh
CHARGER_IP=192.0.2.50 \
PROXY_IP=192.0.2.10 \
CSMS_IPS="198.51.100.10 203.0.113.5" \
  scripts/pi-gateway-nat.sh
```

Apply them:

```sh
CHARGER_IP=192.0.2.50 PROXY_IP=192.0.2.10 \
CSMS_IPS="198.51.100.10 203.0.113.5" APPLY=1 \
  scripts/pi-gateway-nat.sh
```

Two rules are involved:

- `prerouting`: packets from the charger to the CSMS addresses on port 80
  become packets to the Pi's proxy.
- `postrouting`: the proxy's replies are source-NATed to the charger-side
  address, otherwise the charger would receive them from a different address
  and drop them.

Persist both rules in `/etc/nftables.conf` (or your distribution's firewall
configuration) so they survive a reboot, and add the `conntrack -D` line to the
Pi's boot script if you change addresses.

> Keep a serial console or a second SSH session open while you change firewall
> rules on a gateway. A mistyped rule can cut off your own access.

## 4. Verify

```sh
journalctl -u ocpp-proxy -f
# expected after the charger retries:
#   charge point connected from ('192.0.2.50', …) path=/<cp-id>
#   upstream connected (...)
#   shadow connected: ws://homeassistant.local:9000/garage_charger
```

If nothing appears, check in this order:

1. `sudo nft list ruleset | grep -A2 dnat` — are the rules there?
2. `sudo conntrack -L | grep <charger-ip>` — is traffic reaching the Pi?
3. `sudo tcpdump -ni any 'host <charger-ip> and tcp port 80'` — does the
   charger connect at all? A charger that was disconnected may back off for
   minutes before retrying.
4. `OCPP_DEBUG=true` in the env file and `systemctl restart ocpp-proxy`.

## 5. Power and reliability

- The Pi must survive a power cut better than the charger: use a UPS or power
  the Pi from a separate circuit, otherwise the charger may be online while
  the proxy is not.
- `Restart=always` and socket activation make a crash recover in about a
  second, but the charge point's own reconnect timer still applies.
- Keep the SD card read-mostly: the proxy writes no files. Logs go to the
  journal; set `SystemMaxUse=` in `/etc/systemd/journald.conf` if the card is
  small.

## 6. Alternatives

- Docker on the Pi: see [deploy-docker.md](deploy-docker.md); the NAT rules are
  the same, with `PROXY_PORT` set to the published container port.
- Venus OS on a Pi (Cerbo-class device): see [deploy-venus-os.md](deploy-venus-os.md).
