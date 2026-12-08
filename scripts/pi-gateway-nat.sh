#!/bin/sh
# Documentation helper for a Raspberry Pi that sits inline between a charge
# point and its CSMS: redirect the charge point's traffic to this proxy.
#
# NOTHING IS CHANGED UNLESS APPLY=1. Read the printed rules first, keep a
# console open, and remember that runtime nftables rules disappear on reload
# unless you also persist them (for example in /etc/nftables.conf).
#
# Variables:
#   CHARGER_IP   address of the charge point
#   CSMS_IPS     space separated IPv4 addresses of the CSMS host
#   PROXY_IP     address of this Raspberry Pi
#   PROXY_PORT   port the proxy listens on (default 8080)
#   CSMS_PORT    port the charge point uses (default 80)
#
# Example:
#   CHARGER_IP=192.0.2.50 PROXY_IP=192.0.2.10 CSMS_IPS="198.51.100.10 203.0.113.5" \
#     scripts/pi-gateway-nat.sh
set -eu

CHARGER_IP=${CHARGER_IP:?set CHARGER_IP}
PROXY_IP=${PROXY_IP:?set PROXY_IP}
CSMS_IPS=${CSMS_IPS:?set CSMS_IPS}
PROXY_PORT=${PROXY_PORT:-8080}
CSMS_PORT=${CSMS_PORT:-80}
APPLY=${APPLY:-0}

# Word splitting is intended: CSMS_IPS is a space separated address list.
# shellcheck disable=SC2086
set -- $CSMS_IPS
addr_list="{ $1"
shift || true
for ip in "$@"; do addr_list="$addr_list, $ip"; done
addr_list="$addr_list }"

DNAT_RULE="ip saddr $CHARGER_IP ip daddr $addr_list tcp dport $CSMS_PORT counter dnat ip to $PROXY_IP:$PROXY_PORT"
SNAT_RULE="ip daddr $PROXY_IP tcp dport $PROXY_PORT counter snat ip to $PROXY_IP"

cat <<INFO
The charge point is redirected at the router/gateway:

  nft add rule inet filter prerouting  $DNAT_RULE
  nft add rule inet filter postrouting $SNAT_RULE

The SNAT rule is required because the proxy's reply has to travel back through
this host; without it the return path bypasses the NAT and the handshake fails.

Clear stale connections after the change:
  conntrack -D -s $CHARGER_IP
INFO

if [ "$APPLY" != "1" ]; then
    echo
    echo "dry run: re-run with APPLY=1 to add these rules now"
    exit 0
fi

# nft takes the rule as separate arguments; the variables hold a rule string.
# shellcheck disable=SC2086
nft add rule inet filter prerouting $DNAT_RULE
# shellcheck disable=SC2086
nft add rule inet filter postrouting $SNAT_RULE
if command -v conntrack >/dev/null 2>&1; then
    conntrack -D -s "$CHARGER_IP" || true
fi
echo "rules added; persist them in /etc/nftables.conf to survive a reboot"
