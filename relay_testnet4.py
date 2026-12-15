#!/usr/bin/env python3
"""Relay prepared testnet4 blocks to existing peers at their valid timestamp.

Uses Bitcoin's v1 P2P framing and testnet4 magic from Core chainparams.
Only reads candidates produced by gpu_testnet4.py; no wallet keys are used.
"""

import argparse
import concurrent.futures
import hashlib
import json
import os
import random
import select
import socket
import struct
import subprocess
import time
from pathlib import Path

from mining_time import calibrate, relay_offset, relay_send_time
from peer_sessions import WarmPeers
from relay_events import RelayEvents

ROOT = Path(__file__).resolve().parent
MAGIC = bytes.fromhex("1c163f28")
TARGET = 0xFFFF << 208
PEER_LIMIT = 64
CLI = [str(Path.home() / "bin/rbitcoin-cli"), "--datadir", str(ROOT / "datadir")]


def sha256d(data):
    return hashlib.sha256(hashlib.sha256(data).digest()).digest()


def message(command, payload=b""):
    return (
        MAGIC
        + command.encode().ljust(12, b"\0")
        + struct.pack("<I", len(payload))
        + sha256d(payload)[:4]
        + payload
    )


def receive(sock):
    def exact(size):
        output = b""
        while len(output) < size:
            chunk = sock.recv(size - len(output))
            if not chunk:
                raise ConnectionError("peer disconnected")
            output += chunk
        return output

    header = exact(24)
    if header[:4] != MAGIC:
        raise ValueError("unexpected network magic")
    size = struct.unpack("<I", header[16:20])[0]
    if size > 4_000_000:
        raise ValueError("oversized message")
    payload = exact(size)
    if sha256d(payload)[:4] != header[20:24]:
        raise ValueError("invalid message checksum")
    return header[4:16].rstrip(b"\0").decode(), payload


def rpc(method, *params):
    result = subprocess.run(
        [*CLI, method, *map(str, params)],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    value = result.stdout.strip()
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


def connect_peer(address, height, metadata=None):
    host, port = address.rsplit(":", 1)
    host = host.strip("[]")
    sock = socket.create_connection((host, int(port)), timeout=5)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    sock.settimeout(5)
    # Version net_addr: services + IPv4-mapped IPv6 + network-order port.
    peer_ip = b"\0" * 10 + b"\xff\xff" + socket.inet_aton(host)
    addr = struct.pack("<Q", 0) + peer_ip + struct.pack(">H", int(port))
    agent = b"/bitcoin-ops:0.4.0/"
    version = struct.pack("<iQq", 70016, 0, int(time.time())) + addr + bytes(26)
    version += (
        os.urandom(8) + bytes([len(agent)]) + agent + struct.pack("<i?", height, False)
    )
    begin = time.monotonic()
    try:
        sock.sendall(message("version", version))
        got_version = got_verack = False
        handshake_deadline = time.monotonic() + 5
        while not (got_version and got_verack):
            if time.monotonic() > handshake_deadline:
                raise TimeoutError("version handshake deadline")
            command, payload = receive(sock)
            if command == "version":
                if metadata is not None and len(payload) >= 81 and payload[80] < 253:
                    agent_length = payload[80]
                    if len(payload) >= 85 + agent_length:
                        metadata.update(
                            services=struct.unpack("<Q", payload[4:12])[0],
                            agent=payload[81 : 81 + agent_length].decode(
                                errors="replace"
                            ),
                            height=struct.unpack(
                                "<i", payload[81 + agent_length : 85 + agent_length]
                            )[0],
                        )
                got_version = True
                sock.sendall(message("verack"))
            elif command == "verack":
                got_verack = True
            elif command == "ping":
                sock.sendall(message("pong", payload))
        nonce = os.urandom(8)
        sock.sendall(message("ping", nonce))
        ping_start = time.monotonic()
        while True:
            if time.monotonic() - ping_start > 5:
                raise TimeoutError("initial ping deadline")
            command, payload = receive(sock)
            if command == "pong" and payload == nonce:
                break
            if command == "ping":
                sock.sendall(message("pong", payload))
        return sock, time.monotonic() - ping_start, time.monotonic() - begin
    except BaseException:
        sock.close()
        raise


def relay_margins(block_size):
    # Keep the early timing sweep for small blocks. Transaction-filled blocks
    # use a sparse sweep capped around 1 MB/peer (or two full-size copies).
    if block_size <= 1024:
        return (-0.150, *(milliseconds / 1000 for milliseconds in range(-145, 301, 5)))
    if block_size <= 128_000:
        return (-0.150, -0.100, -0.050, 0.0, 0.050, 0.100, 0.200, 0.300)
    if block_size <= 256_000:
        return (-0.150, 0.0, 0.100, 0.300)
    return (0.025, 0.300)


def relay_peer(address, height, block, parent_block, deadline, sessions=None):
    sock = None
    try:

        def operation(connection, rtt):
            return relay_connected(
                address,
                connection,
                rtt,
                block,
                parent_block,
                deadline,
                sessions.observer if sessions is not None else None,
            )

        if sessions is not None:
            return sessions.run(address, operation)
        sock, rtt, _ = connect_peer(address, height)
        return operation(sock, rtt)
    except Exception as exc:
        print(f"Relay {address}: {exc}", flush=True)
        return False
    finally:
        if sock is not None:
            sock.close()


def relay_connected(address, sock, rtt, block, parent_block, deadline, observer=None):
    if parent_block:
        sock.sendall(
            message("headers", b"\x01" + parent_block[:80] + b"\x00")
            + message("block", parent_block)
        )
    # Aim for arrival just after the peer's integer-second validation gate.
    offset = relay_offset()
    margins = relay_margins(len(block))
    send_at = relay_send_time(deadline, rtt, margins[0], offset=offset)
    while time.time() < send_at:
        time.sleep(max(0, min(0.05, send_at - time.time())))
    frame = message("headers", b"\x01" + block[:80] + b"\x00") + message("block", block)
    if observer is not None:
        observer(address, "local_send_start", block[:80])
    sock.sendall(frame)
    if observer is not None:
        observer(address, "local_send_complete", block[:80])
    print(
        f"Relayed {sha256d(block[:80])[::-1].hex()} to {address} at {time.time():.6f}",
        flush=True,
    )
    # A bounded sub-second retry window covers measured route asymmetry
    # and peer clock differences, with sparse retries for larger blocks.
    for margin in margins[1:]:
        retry_at = relay_send_time(deadline, rtt, margin, offset=offset)
        time.sleep(max(0.001, retry_at - time.time()))
        sock.sendall(frame)
    locator = struct.pack("<I", 70016) + b"\x01" + block[4:36] + bytes(32)
    sock.sendall(message("getheaders", locator))
    until = time.monotonic() + 5
    while time.monotonic() < until:
        sock.settimeout(max(0.01, until - time.monotonic()))
        if not select.select([sock], [], [], max(0, until - time.monotonic()))[0]:
            break
        command, payload = receive(sock)
        if observer is not None:
            observer(address, command, payload)
        if command == "ping":
            sock.sendall(message("pong", payload))
        elif (
            command == "headers"
            and payload
            and 0 < payload[0] < 253
            and len(payload) >= 81
        ):
            selected = sha256d(payload[1:81])[::-1].hex()
            print(
                f"Peer {address} active child {selected}; ours={selected == sha256d(block[:80])[::-1].hex()}",
                flush=True,
            )
        elif command == "getdata":
            # The parent can be an equal-work side block until the child
            # header arrives. Serve either block if the peer requests it.
            known = {sha256d(block[:80]): block}
            if parent_block:
                known[sha256d(parent_block[:80])] = parent_block
            for ancestor_file in (ROOT / "logs/public-chain").glob("*.hex"):
                ancestor = bytes.fromhex(ancestor_file.read_text())
                known[sha256d(ancestor[:80])] = ancestor
            if payload and payload[0] < 253:
                for vector_offset in range(
                    1, min(len(payload), 1 + 36 * payload[0]), 36
                ):
                    vector = payload[vector_offset : vector_offset + 36]
                    if len(vector) != 36:
                        break
                    kind = struct.unpack("<I", vector[:4])[0] & 0x3FFFFFFF
                    requested = known.get(vector[4:])
                    if kind in (2, 4) and requested:
                        sock.sendall(message("block", requested))
        elif command == "reject":
            print(f"Peer {address} reject: {payload!r}", flush=True)
    return True


def relay_targets(limit=PEER_LIMIT, connected=()):
    # Do not evict working sockets just because an address catalogue aged out
    # or getnodeaddresses returned a different random sample.
    peers: list[str] = list(connected)
    peers += [peer["addr"] for peer in rpc("getpeerinfo") if peer["network"] == "ipv4"]
    quality_file = ROOT / "logs/relay-peer-quality.json"
    if quality_file.exists():
        quality = json.loads(quality_file.read_text())
        if time.time() - quality["checked_at"] < 86400:
            peers += [
                f"{peer['address']}:{peer['port']}"
                for peer in quality["peers"][:limit]
                if peer["network"] == "ipv4"
            ]
    peers += [
        f"{peer['address']}:{peer['port']}"
        for peer in rpc("getnodeaddresses", limit * 2)
        if peer["network"] == "ipv4"
    ]
    discovered_file = ROOT / "logs/discovered-peers.json"
    if discovered_file.exists():
        discovered = json.loads(discovered_file.read_text())
        if time.time() - discovered["checked_at"] < 86400:
            fallback = [
                f"{peer['address']}:{peer['port']}"
                for peer in discovered["peers"]
                if peer["network"] == "ipv4"
            ]
            random.SystemRandom().shuffle(fallback)
            peers += fallback
    peers = list(dict.fromkeys(peers))[:limit]
    return peers


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--peers", type=int, default=PEER_LIMIT)
    args = parser.parse_args()
    if not 1 <= args.peers <= 256:
        parser.error("--peers must be between 1 and 256")
    sent = set()
    last_calibration = 0.0
    next_peer_refresh = 0.0
    target_peers = []
    events = RelayEvents(ROOT / "logs/relay-events.jsonl")
    sessions = WarmPeers(connect_peer, receive, message, events)
    while True:
        try:
            info = rpc("getblockchaininfo")
            if info["chain"] != "testnet4" or info["initialblockdownload"]:
                time.sleep(5)
                continue
            if time.monotonic() >= next_peer_refresh:
                connected = [
                    address
                    for address, session in sessions.sessions.items()
                    if session.ready.is_set()
                ]
                target_peers = relay_targets(args.peers, connected)
                sessions.warm(target_peers, info["blocks"])
                next_peer_refresh = time.monotonic() + 300
                print(
                    f"Maintaining {len(target_peers)} persistent relay peers",
                    flush=True,
                )
            parent = info["bestblockhash"]
            candidates = []
            for path in (ROOT / "logs").glob("*.hex"):
                block = bytes.fromhex(path.read_text())
                if block[4:36][::-1].hex() != parent:
                    continue
                digest = sha256d(block[:80])
                if (
                    int.from_bytes(digest, "little") > TARGET
                    or struct.unpack("<I", block[72:76])[0] != 0x1D00FFFF
                ):
                    continue
                block_hash = digest[::-1].hex()
                if block_hash in sent:
                    continue
                timestamp = struct.unpack("<I", block[68:72])[0]
                if timestamp - 7200 < time.time() - 30:
                    continue
                candidates.append(
                    (path.stat().st_mtime, block, block_hash, timestamp - 7200)
                )
            if not candidates:
                time.sleep(2)
                continue
            _, block, block_hash, deadline = max(candidates)
            if (
                deadline - time.time() > 60
                and time.monotonic() - last_calibration > 300
            ):
                try:
                    calibrate()
                except Exception as exc:
                    print(f"Timing calibration: {exc}", flush=True)
                last_calibration = time.monotonic()
                continue
            if deadline - time.time() > 20:
                time.sleep(min(5, deadline - time.time() - 20))
                continue
            parent_file = ROOT / "logs" / f"{parent}.hex"
            if not parent_file.exists():
                public_parent = list(
                    (ROOT / "logs/public-chain").glob(f"*-{parent}.hex")
                )
                if public_parent:
                    parent_file = public_parent[0]
            parent_block = (
                bytes.fromhex(parent_file.read_text()) if parent_file.exists() else None
            )
            try:
                calibrate(cached_only=True)
            except Exception as exc:
                print(f"Final timing calibration: {exc}", flush=True)
            peers = target_peers
            print(
                f"Preparing direct relay {block_hash} to {len(peers)} peers; gate={deadline}",
                flush=True,
            )
            with concurrent.futures.ThreadPoolExecutor(
                max_workers=min(args.peers, len(peers) or 1)
            ) as pool:
                results = list(
                    pool.map(
                        lambda addr: relay_peer(
                            addr,
                            info["blocks"],
                            block,
                            parent_block,
                            deadline,
                            sessions,
                        ),
                        peers,
                    )
                )
            print(
                f"Direct relay completed: {sum(results)}/{len(results)} peers",
                flush=True,
            )
            sent.add(block_hash)
        except KeyboardInterrupt:
            sessions.close()
            events.close()
            return
        except Exception as exc:
            print(f"Relay loop: {exc}", flush=True)
            time.sleep(5)


if __name__ == "__main__":
    main()
