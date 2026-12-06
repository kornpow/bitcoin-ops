#!/usr/bin/env python3
"""Continuous local rbitcoin testnet4 miner, using the Metal SHA-256d kernel."""

import argparse
import hashlib
import json
import os
import struct
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BITS = 0x1D00FFFF
TARGET = 0xFFFF << 208


def sha256d(data):
    return hashlib.sha256(hashlib.sha256(data).digest()).digest()


def coinbase(height, payout):
    number = height.to_bytes((height.bit_length() + 7) // 8, "little")
    if number[-1] & 128:
        number += b"\0"
    script = bytes([len(number)]) + number + b"bitcoin-ops Metal" + os.urandom(8)
    return (
        struct.pack("<I", 1)
        + b"\x01"
        + bytes(32)
        + struct.pack("<I", 0xFFFFFFFF)
        + bytes([len(script)])
        + script
        + struct.pack("<I", 0xFFFFFFFF)
        + b"\x01"
        + struct.pack("<Q", 5_000_000_000 >> (height // 210000))
        + bytes([len(payout)])
        + payout
        + bytes(4)
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("address")
    parser.add_argument("--datadir", default=str(ROOT / "datadir"))
    parser.add_argument("--poll", type=int, default=10)
    args = parser.parse_args()
    from embit import script

    payout = script.address_to_scriptpubkey(args.address).data
    if not args.address.startswith("tb1"):
        raise SystemExit("A testnet receiving address is required")
    rpc_prefix = [str(Path.home() / "bin/rbitcoin-cli"), "--datadir", args.datadir]

    def rpc(method, *params):
        result = subprocess.run(
            [*rpc_prefix, method, *map(str, params)],
            capture_output=True,
            text=True,
            timeout=120,
            check=True,
        )
        value = result.stdout.strip()
        try:
            return json.loads(value) if value else None
        except json.JSONDecodeError:
            return value

    records = ROOT / "logs" / "mined-blocks.jsonl"
    records.parent.mkdir(exist_ok=True)
    print(f"Metal miner paying {args.address}", flush=True)
    while True:
        try:
            info = rpc("getblockchaininfo")
            if info["chain"] != "testnet4" or info["initialblockdownload"]:
                raise RuntimeError("A synced testnet4 node is required")
            height, parent = info["blocks"] + 1, info["bestblockhash"]
            timestamp = max(
                info["time"] + 1201, info["mediantime"] + 1, int(time.time())
            )
            if height % 2016 == 0:
                print(f"Waiting for retarget block {height}", flush=True)
                time.sleep(args.poll)
                continue
            tx = coinbase(height, payout)
            head = (
                struct.pack("<I", 0x20000000)
                + bytes.fromhex(parent)[::-1]
                + sha256d(tx)
            )
            head += struct.pack("<II", timestamp, BITS)
            begin = time.monotonic()
            print(f"Grinding block {height} on {parent[:16]}", flush=True)
            process = subprocess.Popen(
                [str(ROOT / "miner_metal"), TARGET.to_bytes(32, "little").hex()],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
            )
            try:
                assert process.stdin is not None and process.stdout is not None
                process.stdin.write(head)
                process.stdin.close()
                process.stdin = None
                stale = False
                while process.poll() is None:
                    time.sleep(1)
                    if int(time.monotonic() - begin) % 10 == 0 and (
                        rpc("getbestblockhash") != parent
                        or time.monotonic() - begin > 60
                    ):
                        stale = True
                        break
                if stale:
                    continue
                output = process.stdout.read()
                if process.returncode:
                    continue
                nonce = int(output)
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait()
                if process.stdout is not None:
                    process.stdout.close()
            header = head + struct.pack("<I", nonce)
            digest = sha256d(header)
            if int.from_bytes(digest, "little") > TARGET:
                raise RuntimeError("Metal proof of work failed hashlib verification")
            block_hash = digest[::-1].hex()
            block = header + b"\x01" + tx
            (records.parent / f"{block_hash}.hex").write_text(block.hex() + "\n")
            grind_seconds = round(time.monotonic() - begin, 3)
            print(f"Solved {height}: {block_hash} in {grind_seconds}s", flush=True)
            last_wait = None
            while timestamp > int(time.time()) + 7200:
                if rpc("getbestblockhash") != parent:
                    break
                delay = timestamp - int(time.time()) - 7200
                if delay // 60 != last_wait:
                    print(
                        f"Holding solved block {height}; submit in {delay}s", flush=True
                    )
                    last_wait = delay // 60
                time.sleep(min(1, max(0.001, timestamp - 7200 - time.time())))
            if rpc("getbestblockhash") not in (parent, block_hash):
                print(f"Discarding stale block {height}", flush=True)
                continue
            rejection = rpc("submitblock", block.hex())
            if rejection not in (None, "duplicate", "duplicate-inconclusive"):
                print(f"Rejected {block_hash}: {rejection}", flush=True)
                continue
            canonical = rpc("getblockhash", height) == block_hash
            if rejection is not None and not canonical:
                print(f"Duplicate side block {block_hash}", flush=True)
                continue
            record = {
                "height": height,
                "hash": block_hash,
                "canonical": canonical,
                "address": args.address,
                "grind_seconds": grind_seconds,
            }
            with records.open("a") as file:
                file.write(json.dumps(record) + "\n")
            print(f"ACCEPTED {json.dumps(record)}", flush=True)
        except KeyboardInterrupt:
            break
        except Exception as exc:
            print(f"Error: {exc}", flush=True)
            time.sleep(args.poll)


if __name__ == "__main__":
    main()
