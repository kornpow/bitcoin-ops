#!/usr/bin/env python3
"""Discover public testnet4 relay nodes using Bitcoin's getaddr message."""

import concurrent.futures
import ipaddress
import json
import struct
import time
from pathlib import Path

from relay_testnet4 import connect_peer, message, receive

ROOT = Path(__file__).resolve().parent


def compact(data):
    first = data[0]
    if first < 253:
        return first, 1
    size = {253: 2, 254: 4, 255: 8}[first]
    return int.from_bytes(data[1 : 1 + size], "little"), 1 + size


def discover(host):
    sock = None
    try:
        sock, _, _ = connect_peer(host, 165165)
        sock.sendall(message("getaddr"))
        until = time.monotonic() + 8
        while time.monotonic() < until:
            command, payload = receive(sock)
            if command == "ping":
                sock.sendall(message("pong", payload))
            if command != "addr":
                continue
            count, offset = compact(payload)
            if count > 1000 or len(payload) < offset + 30 * count:
                raise ValueError("Invalid address list")
            found = []
            for _ in range(count):
                record = payload[offset : offset + 30]
                offset += 30
                stamp, services = struct.unpack("<IQ", record[:12])
                raw_ip = record[12:28]
                if raw_ip[:12] == bytes(10) + b"\xff\xff":
                    raw_ip = raw_ip[12:]
                address = ipaddress.ip_address(raw_ip)
                port = struct.unpack(">H", record[28:30])[0]
                if (
                    not address.is_global
                    or address.is_multicast
                    or port != 48333
                    or services & 9 != 9
                ):
                    continue
                if not time.time() - 30 * 86400 <= stamp <= time.time() + 600:
                    continue
                found.append(
                    {
                        "address": str(address),
                        "port": port,
                        "network": "ipv4" if address.version == 4 else "ipv6",
                        "time": stamp,
                        "services": services,
                        "reported_by": host,
                    }
                )
            return host, found
        return host, []
    except Exception as exc:
        print(f"Discovery {host}: {exc}", flush=True)
        return host, []
    finally:
        if sock:
            sock.close()


def main():
    peers = [
        "103.165.192.210:48333",
        "168.119.11.220:48333",
        "37.60.238.117:48333",
        "185.232.70.226:48333",
        "89.58.9.219:48333",
    ]
    results = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        for host, found in pool.map(discover, peers):
            print(f"{host}: {len(found)} public full-node addresses", flush=True)
            for item in found:
                key = (item["address"], item["port"])
                if key not in results or item["time"] > results[key]["time"]:
                    results[key] = item
    values = sorted(results.values(), key=lambda item: item["time"], reverse=True)
    path = ROOT / "logs/discovered-peers.json"
    path.write_text(
        json.dumps({"checked_at": int(time.time()), "peers": values}, indent=2) + "\n"
    )
    print(
        f"Discovered {len(values)} distinct public testnet4 nodes; {sum(peer['network'] == 'ipv4' for peer in values)} IPv4",
        flush=True,
    )


if __name__ == "__main__":
    main()
