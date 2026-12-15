#!/usr/bin/env python3
"""Measure a bounded diverse sample of discovered public testnet4 peers."""

import argparse
import concurrent.futures
import json
import random
import time
from pathlib import Path

from relay_testnet4 import connect_peer, rpc

ROOT = Path(__file__).resolve().parent


def probe(peer, height):
    sock = None
    address = f"{peer['address']}:{peer['port']}"
    metadata = {}
    try:
        sock, rtt, handshake = connect_peer(address, height, metadata=metadata)
        if (
            metadata.get("services", 0) & 9 != 9
            or metadata.get("height", 0) < height - 2
        ):
            return None
        return {
            **peer,
            **metadata,
            "rtt": rtt,
            "handshake": handshake,
            "checked_at": int(time.time()),
        }
    except Exception:
        return None
    finally:
        if sock:
            sock.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=128)
    args = parser.parse_args()
    if not 1 <= args.limit <= 256:
        parser.error("--limit must be between 1 and 256")
    height = rpc("getblockcount")
    candidates = json.loads((ROOT / "logs/discovered-peers.json").read_text())["peers"]
    random.SystemRandom().shuffle(candidates)
    quality_path = ROOT / "logs/relay-peer-quality.json"
    if quality_path.exists():
        # Recheck known fast peers before sampling new network groups.
        candidates = json.loads(quality_path.read_text())["peers"] + candidates
    chosen = []
    groups = set()
    for peer in candidates:
        if peer["network"] != "ipv4":
            continue
        group = ".".join(peer["address"].split(".")[:2])
        if group in groups:
            continue
        groups.add(group)
        chosen.append(peer)
        if len(chosen) >= args.limit:
            break
    print(
        f"Checking {len(chosen)} diverse public testnet4 peers at height {height}",
        flush=True,
    )
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        futures = [pool.submit(probe, peer, height) for peer in chosen]
        for future in concurrent.futures.as_completed(futures):
            result = future.result()
            if result:
                results.append(result)
                print(
                    f"{result['address']} {result['rtt'] * 1000:.1f}ms height={result['height']} {result['agent']}",
                    flush=True,
                )
    results.sort(key=lambda peer: peer["rtt"])
    temporary = quality_path.with_suffix(".tmp")
    temporary.write_text(
        json.dumps({"checked_at": int(time.time()), "peers": results}, indent=2) + "\n"
    )
    temporary.replace(quality_path)
    print(f"Found {len(results)} responsive synced peers", flush=True)


if __name__ == "__main__":
    main()
