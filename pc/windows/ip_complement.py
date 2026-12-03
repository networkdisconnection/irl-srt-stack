#!/usr/bin/env python3
"""Print the IPv4 ranges that are NOT in the given allow list.

Windows Firewall block rules beat allow rules, and the OBS installer adds an
allow-all rule for obs64.exe. So to restrict TCP 4455 you block every range
except the ones you want to allow. Paste the output into $block in
fw-obs-websocket-4455.ps1.

列出「允許清單以外」的 IPv4 範圍，貼到 fw-obs-websocket-4455.ps1 的 $block。

Usage / 用法:
    python3 ip_complement.py 127.0.0.0/8 192.168.6.0/24 192.168.1.148
"""
import ipaddress
import sys

LAST = 0xFFFFFFFF


def complement(entries):
    """Return (start, end) integer pairs covering IPv4 space minus entries."""
    nets = sorted((ipaddress.IPv4Network(e, strict=False) for e in entries),
                  key=lambda n: int(n.network_address))
    merged = []
    for net in nets:
        start, end = int(net.network_address), int(net.broadcast_address)
        if merged and start <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    gaps, cursor = [], 0
    for start, end in merged:
        if start > cursor:
            gaps.append((cursor, start - 1))
        cursor = end + 1
    if cursor <= LAST:
        gaps.append((cursor, LAST))
    return gaps


def main(argv):
    if not argv:
        print(__doc__.strip())
        return 2
    for start, end in complement(argv):
        print(f"    '{ipaddress.IPv4Address(start)}-{ipaddress.IPv4Address(end)}',")
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
