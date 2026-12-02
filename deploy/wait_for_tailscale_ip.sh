#!/bin/sh
# Wait for a specific Tailscale IPv4 address to be configured on the
# tailscale0 interface before starting the application.
#
# Why this exists: tailscaled.service reporting "active" (systemd state)
# does not guarantee that the tailscale0 interface already has its IP
# address assigned. That can happen a few seconds later during boot,
# after tailscaled finishes authenticating and bringing the interface
# up. If Gunicorn were started before the IP exists, it would fail to
# bind to it and exit immediately. This script polls until the IP
# appears (or a timeout is reached), so systemd's Restart= policy only
# needs to be a safety net for genuine failures, not for normal
# boot-time timing races.
#
# Used as ExecStartPre= in deploy/time-tracker.service. If this script
# exits non-zero (timeout reached), systemd treats the start attempt as
# failed and applies the unit's Restart= policy.
#
# Usage: wait_for_tailscale_ip.sh <ipv4-address> [max_wait_seconds]

set -eu

TARGET_IP="${1:?usage: wait_for_tailscale_ip.sh <ipv4-address> [max_wait_seconds]}"
MAX_WAIT="${2:-60}"
INTERVAL=2
elapsed=0

while [ "$elapsed" -lt "$MAX_WAIT" ]; do
    # -F (fixed string, not regex): the IP address contains literal dots,
    # which are regex "any character" wildcards under plain `grep -q`.
    # That could in theory match a different, similar-looking address
    # (e.g. 100.69.126.25 vs 100a69x126y25) as a false positive. -F
    # matches the string exactly as given, with no metacharacter risk.
    if ip -4 addr show tailscale0 2>/dev/null | grep -Fq "inet ${TARGET_IP}/"; then
        exit 0
    fi
    sleep "$INTERVAL"
    elapsed=$((elapsed + INTERVAL))
done

echo "Tailscale IP ${TARGET_IP} not available on tailscale0 after ${MAX_WAIT}s" >&2
exit 1
