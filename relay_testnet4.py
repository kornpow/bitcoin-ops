#!/usr/bin/env python3
"""Relay prepared testnet4 blocks to existing peers at their valid timestamp.

Uses Bitcoin's v1 P2P framing and testnet4 magic from Core chainparams.
Only reads candidates produced by gpu_testnet4.py; no wallet keys are used.
"""

import concurrent.futures
import hashlib
import json
import os
import socket
import struct
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MAGIC = bytes.fromhex("1c163f28")
TARGET = 0xFFFF << 208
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


def connect_peer(address, height):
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
        while not (got_version and got_verack):
            command, payload = receive(sock)
            if command == "version":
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
            command, payload = receive(sock)
            if command == "pong" and payload == nonce:
                break
            if command == "ping":
                sock.sendall(message("pong", payload))
        return sock, time.monotonic() - ping_start, time.monotonic() - begin
    except BaseException:
        sock.close()
        raise


def relay_peer(address, height, block, parent_block, deadline):
    sock = None
    try:
        sock, rtt, handshake = connect_peer(address, height)
        print(
            f"Connected {address}: RTT={rtt * 1000:.1f}ms handshake={handshake:.3f}s",
            flush=True,
        )
        if parent_block:
            sock.sendall(
                message("headers", b"\x01" + parent_block[:80] + b"\x00")
                + message("block", parent_block)
            )
        # Aim for arrival just after the peer's integer-second validation gate.
        send_at = deadline - min(rtt / 2, 0.5) + 0.010
        while time.time() < send_at:
            time.sleep(min(0.05, send_at - time.time()))
        frame = message("headers", b"\x01" + block[:80] + b"\x00") + message(
            "block", block
        )
        sock.sendall(frame)
        print(
            f"Relayed {sha256d(block[:80])[::-1].hex()} to {address} at {time.time():.6f}",
            flush=True,
        )
        # Retry at two later arrival times for asymmetric routes or clock skew.
        for margin in (0.060, 0.250):
            retry_at = deadline - min(rtt / 2, 0.5) + margin
            time.sleep(max(0.001, retry_at - time.time()))
            sock.sendall(frame)
        until = time.monotonic() + 5
        while time.monotonic() < until:
            sock.settimeout(max(0.01, until - time.monotonic()))
            try:
                command, payload = receive(sock)
            except TimeoutError:
                break
            if command == "ping":
                sock.sendall(message("pong", payload))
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
                    for offset in range(1, min(len(payload), 1 + 36 * payload[0]), 36):
                        vector = payload[offset : offset + 36]
                        if len(vector) != 36:
                            break
                        kind = struct.unpack("<I", vector[:4])[0] & 0x3FFFFFFF
                        requested = known.get(vector[4:])
                        if kind in (2, 4) and requested:
                            sock.sendall(message("block", requested))
            elif command == "reject":
                print(f"Peer {address} reject: {payload!r}", flush=True)
        return True
    except Exception as exc:
        print(f"Relay {address}: {exc}", flush=True)
        return False
    finally:
        if sock:
            sock.close()


def main():
    sent = set()
    while True:
        try:
            info = rpc("getblockchaininfo")
            if info["chain"] != "testnet4" or info["initialblockdownload"]:
                time.sleep(5)
                continue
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
                candidates.append(
                    (path.stat().st_mtime, block, block_hash, timestamp - 7200)
                )
            if not candidates:
                time.sleep(2)
                continue
            _, block, block_hash, deadline = max(candidates)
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
            peers = [
                peer["addr"] for peer in rpc("getpeerinfo") if peer["network"] == "ipv4"
            ]
            print(
                f"Preparing direct relay {block_hash} to {len(peers)} peers; gate={deadline}",
                flush=True,
            )
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                results = list(
                    pool.map(
                        lambda addr: relay_peer(
                            addr, info["blocks"], block, parent_block, deadline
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
            return
        except Exception as exc:
            print(f"Relay loop: {exc}", flush=True)
            time.sleep(5)


if __name__ == "__main__":
    main()
