"""Bounded, fresh P2P observations of the active child of a mined parent."""

import concurrent.futures
import json
import struct
import time
from pathlib import Path

from relay_testnet4 import connect_peer, message, receive, rpc, sha256d

ROOT = Path(__file__).resolve().parent
MAX_PEERS = 16
MAX_AGE = 90
REFRESH_AFTER = 60


def active_child(address, height, parent):
    sock = None
    try:
        sock, _, _ = connect_peer(address, height)
        locator = (
            struct.pack("<I", 70016) + b"\x01" + bytes.fromhex(parent)[::-1] + bytes(32)
        )
        sock.sendall(message("getheaders", locator))
        until = time.monotonic() + 5
        while time.monotonic() < until:
            sock.settimeout(max(0.01, until - time.monotonic()))
            command, payload = receive(sock)
            if command == "ping":
                sock.sendall(message("pong", payload))
            elif command == "headers":
                if not payload:
                    return None
                count, offset = payload[0], 1
                if count == 253 and len(payload) >= 3:
                    count, offset = struct.unpack("<H", payload[1:3])[0], 3
                if not 0 < count <= 2000 or len(payload) != offset + count * 81:
                    return None
                header = payload[offset : offset + 80]
                # A locator on a side branch can return an earlier common
                # ancestor's child. That is not a vote at the queried height.
                if header[4:36][::-1].hex() != parent or payload[offset + 80] != 0:
                    return None
                return sha256d(header)[::-1].hex()
    except (OSError, ValueError, ConnectionError):
        return None
    finally:
        if sock is not None:
            sock.close()
    return None


def sample_peers():
    peers = [p["addr"] for p in rpc("getpeerinfo") if p["network"] == "ipv4"]
    path = ROOT / "logs/relay-peer-quality.json"
    if path.exists():
        quality = json.loads(path.read_text())
        if 0 <= time.time() - quality["checked_at"] <= 86400:
            peers += [
                f"{p['address']}:{p['port']}"
                for p in quality["peers"]
                if p["network"] == "ipv4"
            ]
    selected, groups = [], set()
    for address in dict.fromkeys(peers):
        group = ".".join(address.rsplit(":", 1)[0].split(".")[:2])
        if group in groups:
            continue
        groups.add(group)
        selected.append(address)
        if len(selected) == MAX_PEERS:
            break
    return selected


def observations(block_hash):
    """Refresh at most once per minute; failures never reuse an old vote."""
    folder = ROOT / "logs/peer-adoption"
    folder.mkdir(exist_ok=True)
    path = folder / f"{block_hash}.json"
    if path.exists():
        cached = json.loads(path.read_text())
        if 0 <= time.time() - cached["checked_at"] < REFRESH_AFTER:
            return cached
    raw = bytes.fromhex((ROOT / "logs" / f"{block_hash}.hex").read_text())
    if len(raw) < 80 or sha256d(raw[:80])[::-1].hex() != block_hash:
        raise ValueError("Mined block file does not match requested hash")
    parent = raw[4:36][::-1].hex()
    height = rpc("getblockheader", block_hash)["height"]
    peers = sample_peers()
    started = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda p: active_child(p, height, parent), peers))
    snapshot = {
        "hash": block_hash,
        "parent": parent,
        "checked_at": started,
        "completed_at": time.time(),
        "attempted": len(peers),
        "observations": {p: h for p, h in zip(peers, results) if h is not None},
    }
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(snapshot, indent=2) + "\n")
    temporary.replace(path)
    return snapshot
