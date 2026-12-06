#!/usr/bin/env python3
"""A tiny testnet4 self-faucet: snipes minimum-difficulty blocks.

Testnet4 keeps testnet3's relief rule: if the previous block is more than
20 minutes old, the next block may be built at minimum difficulty (bits
0x1d00ffff, ~65,536 expected hashes). This script polls the chain through an
Esplora API (blockstream.info by default) and, whenever a 20-minute gap
opens, assembles a coinbase-only block paying the block subsidy to your
address and grinds the nonce with hashlib — usually found in well under a
second on any laptop. Then it submits the block and starts over.

Usage:
    uv run python mine_testnet4.py <p2wpkh-address> [--api URL] [--once]

Coins mature after 100 confirmations (coinbase rule).
"""

import argparse
import hashlib
import json
import struct
import subprocess
import time
import urllib.request

API_DEFAULT = "https://blockstream.info/testnet4/api"
POW_LIMIT_BITS = 0x1D00FFFF
TARGET_SPACING = 600  # 10-minute blocks; relief rule kicks in at 2x
RELIEF_AGE = TARGET_SPACING * 2


def api_get(api: str, path: str):
    with urllib.request.urlopen(f"{api}{path}", timeout=15) as r:
        return json.loads(r.read())


def api_post(api: str, path: str, data: bytes):
    req = urllib.request.Request(
        f"{api}{path}",
        data=data,
        method="POST",
        headers={"Content-Type": "text/plain"},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.status, r.read().decode(errors="replace")


def tip(api: str) -> tuple[int, str, int]:
    """(height, hash, timestamp) of the current tip."""
    height = int(api_get(api, "/blocks/tip/height"))
    with urllib.request.urlopen(f"{api}/block-height/{height}", timeout=15) as r:
        block_hash = r.read().decode().strip()
    block = api_get(api, f"/block/{block_hash}")
    return height, block_hash, block["timestamp"]


def script_num(value: int) -> bytes:
    """Minimal CScriptNum encoding (BIP34)."""
    if value == 0:
        return b""
    out = b""
    while value:
        out += bytes([value & 0xFF])
        value >>= 8
    if out[-1] & 0x80:
        out += b"\x00"
    return bytes([len(out)]) + out


def coinbase_tx(height: int, address_script: bytes, value: int, extra: bytes) -> bytes:
    """Coinbase-only block payload: one input (BIP34 height + extra), one output."""
    script_sig = script_num(height) + b"bitcoin-ops miner" + extra
    tx = (
        struct.pack("<I", 1)  # version
        + b"\x01"  # input count
        + b"\x00" * 32  # prevout: null
        + struct.pack("<I", 0xFFFFFFFF)
        + bytes([len(script_sig)])
        + script_sig
        + struct.pack("<I", 0xFFFFFFFF)  # sequence
        + b"\x01"  # output count
        + struct.pack("<q", value)
        + bytes([len(address_script)])
        + address_script
        + struct.pack("<I", 0)  # locktime
    )
    return tx


def double_sha(b: bytes) -> bytes:
    return hashlib.sha256(hashlib.sha256(b).digest()).digest()


def merkle_single(tx_bytes: bytes) -> bytes:
    """Merkle root of a one-transaction block = its txid (internal order)."""
    return double_sha(tx_bytes)


def target_from_bits(bits: int) -> int:
    exponent = bits >> 24
    mantissa = bits & 0x007FFFFF
    return mantissa * (1 << (8 * (exponent - 3)))


def grind_header(
    header_head: bytes, target: int, start_nonce: int = 0
) -> tuple[int, float]:
    """Find a nonce making the header hash below target. Returns (nonce, elapsed)."""
    begin = time.time()
    nonce = start_nonce
    while nonce < 0xFFFFFFFF:
        h = double_sha(header_head + struct.pack("<I", nonce))
        if int.from_bytes(h, "little") < target:
            return nonce, time.time() - begin
        nonce += 1
    raise RuntimeError("nonce space exhausted")


def block_subsidy(height: int) -> int:
    """Testnet4's consensus subsidy: 50 BTC at genesis, halving every 210k blocks."""
    return 5_000_000_000 >> (height // 210_000)


def grind_parallel(
    head76: bytes, target_le: str, workers: int | None = None
) -> tuple[int, float] | None:
    """Grind in parallel: one miner_grind process per nonce-range slice.

    First process to find a nonce wins; the rest are killed. Returns
    (nonce, elapsed) or None on failure.
    """
    import os
    import subprocess as sp

    workers = workers or min(10, os.cpu_count() or 4)
    slice_width = 0x1_0000_0000 // workers
    begin = time.time()
    procs = []
    try:
        for w in range(workers):
            start = (w * slice_width) & 0xFFFFFFFF
            procs.append(
                sp.Popen(
                    ["./miner_grind", target_le, str(start)],
                    stdin=sp.PIPE,
                    stdout=sp.PIPE,
                )
            )
            assert procs[-1].stdin is not None  # PIPE guarantees it
            procs[-1].stdin.write(head76)
            procs[-1].stdin.close()
        while True:
            for p in procs:
                if p.poll() is not None and p.returncode == 0 and p.stdout is not None:
                    nonce = int(p.stdout.readline().strip())
                    return nonce, time.time() - begin
            if all(p.poll() is not None and p.returncode != 0 for p in procs):
                return None
            time.sleep(0.05)
    finally:
        for p in procs:
            if p.poll() is None:
                p.kill()


def submit_block(api: str, block: bytes, rpc: list | None = None):
    """Submit a block via rbitcoin RPC (submitblock) or Esplora POST /block."""
    if rpc:
        out = subprocess.run(
            [*rpc, "submitblock", block.hex()],
            capture_output=True,
            text=True,
            timeout=120,
        )
        text = (out.stdout + out.stderr).strip()
        if out.returncode == 0 and "error" not in text:
            return 200, text
        return 500, text[:200]
    return api_post(api, "/block", block)


def mine_one_block(
    api: str, address_script: bytes, verbose: bool = True, rpc: list | None = None
) -> dict | None:
    """Mine + submit a min-difficulty block when the relief rule allows it."""
    height, tip_hash, tip_time = tip(api)
    subsidy = block_subsidy(height + 1)
    tip_block = api_get(api, f"/block/{tip_hash}")
    bits = tip_block.get("bits", POW_LIMIT_BITS)

    recent = api_get(api, "/blocks")[:10]
    mtp = sorted(b["timestamp"] for b in recent)[len(recent) // 2]

    if bits != POW_LIMIT_BITS:
        # Elevated difficulty: min-difficulty blocks need the relief rule
        # (block time > tip + 2*spacing, and <= MTP + 2h for time-too-new).
        earliest = tip_time + RELIEF_AGE + 1
        if earliest > mtp + 7200:
            if verbose:
                print(
                    f"tip {height}: relief needs block time {earliest:,} > "
                    f"time-too-new limit {mtp + 7200:,} — waiting"
                )
            return None
        block_time_earliest = earliest
        if verbose:
            print(
                f"⚡ relief window open (difficulty {bits:#x}) — mining block {height + 1}"
            )
    else:
        # Difficulty already at the floor: the active target IS minimum —
        # mine continuously, no relief rule needed.
        block_time_earliest = mtp + 1
        if verbose:
            print(f"⚡ difficulty 1 — mining block {height + 1} continuously")
    attempt = 0
    while True:
        extra = struct.pack("<Q", int(time.time())) + attempt.to_bytes(2, "little")
        cb = coinbase_tx(height + 1, address_script, subsidy, extra)
        merkle = merkle_single(cb)
        block_time = max(int(time.time()), block_time_earliest)
        header_head = (
            struct.pack("<I", 0x20000000)
            + bytes.fromhex(tip_hash)[::-1]
            + merkle
            + struct.pack(
                "<III", block_time, POW_LIMIT_BITS, 0
            )  # nonce patched in grind
        )[:-4]
        ground = grind_parallel(
            header_head, target_from_bits(POW_LIMIT_BITS).to_bytes(32, "little").hex()
        )
        if ground is None:
            if verbose:
                print("  parallel grind failed — retrying")
            attempt += 1
            continue
        nonce, elapsed = ground
        header = header_head + struct.pack("<I", nonce)
        block = header + b"\x01" + cb
        block_hash = double_sha(header)[::-1].hex()
        if verbose:
            print(
                f"  block {height + 1} candidate {block_hash[:20]}… "
                f"(nonce {nonce:,} in {elapsed:.2f} s parallel grind) — submitting"
            )
        status, body = submit_block(api, block, rpc)
        if status == 200:
            return {"height": height + 1, "hash": block_hash, "hashes": attempt + nonce}
        if verbose:
            print(
                f"  rejected ({status} {body[:120]}) — a racing block may have landed, re-checking"
            )
        height, tip_hash, tip_time = tip(api)
        attempt += 1
        if time.time() - tip_time < RELIEF_AGE:
            return None


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("address", help="P2WPKH address to pay the subsidy to")
    parser.add_argument(
        "--api", default=API_DEFAULT, help=f"Esplora API (default {API_DEFAULT})"
    )
    parser.add_argument(
        "--once", action="store_true", help="mine at most one block, then exit"
    )
    parser.add_argument(
        "--submit-rpc",
        metavar="DATADIR",
        help="Submit mined blocks via rbitcoin-cli --datadir DATADIR submitblock "
        "(local node - no third-party explorer needed)",
    )
    parser.add_argument(
        "--poll", type=int, default=30, help="tip poll interval in seconds (default 30)"
    )
    args = parser.parse_args()

    from embit import script

    addr_script = script.address_to_scriptpubkey(args.address)
    if addr_script.data[:1] not in (b"\x00",):
        print("warning: non-v0 script — fine, just noting it")

    import os

    rpc = None
    if args.submit_rpc:
        cli = os.path.expanduser("~/bin/rbitcoin-cli")
        rpc = [cli, "--datadir", os.path.expanduser(args.submit_rpc)]
        print(f"submission via rbitcoin RPC ({args.submit_rpc})")

    # Kill orphaned grinders from previous runs (stale headers steal CPU;
    # their parent Pythons may have died without running the cleanup)
    subprocess.run(["pkill", "-f", "miner_grind"], capture_output=True)

    print(f"⛏️  testnet4 self-faucet: mining min-difficulty blocks to {args.address}")
    mined = 0
    while True:
        try:
            result = mine_one_block(args.api, addr_script.data, rpc=rpc)
        except Exception as exc:  # keep looping through transient API errors
            print(f"  error: {exc}")
            result = None
        if result:
            mined += 1
            print(f"✅ MINED block {result['height']}: {result['hash']}")
            print(f"   https://mempool.space/testnet4/block/{result['height']}")
            if args.once:
                break
        time.sleep(args.poll if not result else 5)


if __name__ == "__main__":
    main()
