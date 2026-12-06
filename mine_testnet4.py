#!/usr/bin/env python3
"""A tiny testnet4 self-faucet: mines minimum-difficulty blocks to your address.

Testnet4 keeps testnet3's relief rule: when the previous block is more than
20 minutes old, the next block may be built at minimum difficulty (bits
0x1d00ffff). When the chain's ACTIVE difficulty already equals the minimum,
the relief rule isn't needed — the miner grinds continuously.

Blocks are ground in parallel by miner_grind.c (one process per core) and
submitted either through rbitcoin's RPC (submitblock — no third party) or an
Esplora API.

Usage:
    uv run python mine_testnet4.py <p2wpkh-address> \
        [--api URL] [--submit-rpc DATADIR] [--once] [--poll N]

Coins mature after 100 confirmations (coinbase rule).
"""

import argparse
import hashlib
import json
import os
import struct
import subprocess
import time
import urllib.request

API_DEFAULT = "https://blockstream.info/testnet4/api"
POW_LIMIT_BITS = 0x1D00FFFF
TARGET_SPACING = 600
RELIEF_AGE = TARGET_SPACING * 2
GRIND_BINARY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "miner_grind")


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


def block_subsidy(height: int) -> int:
    """Testnet4's consensus subsidy: 50 BTC at genesis, halving every 210k blocks."""
    return 5_000_000_000 >> (height // 210_000)


def coinbase_tx(height: int, address_script: bytes, value: int, extra: bytes) -> bytes:
    """Coinbase-only block payload: one input (BIP34 height + extra), one output."""
    script_sig = script_num(height) + b"bitcoin-ops miner" + extra
    return (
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
    """Pure-Python fallback grind. Returns (nonce, elapsed)."""
    begin = time.time()
    nonce = start_nonce
    while nonce < 0xFFFFFFFF:
        h = double_sha(header_head + struct.pack("<I", nonce))
        if int.from_bytes(h, "little") < target:
            return nonce, time.time() - begin
        nonce += 1
    raise RuntimeError("nonce space exhausted")


def grind_parallel(head76: bytes, target_le: str, workers: int | None = None):
    """Grind in parallel: one miner_grind process per nonce-range slice.

    First process to find a nonce wins; the rest are killed. Returns
    (nonce, elapsed) or None on failure.
    """
    workers = workers or min(10, os.cpu_count() or 4)
    slice_width = 0x1_0000_0000 // workers
    begin = time.time()
    procs = []
    try:
        for w in range(workers):
            start = (w * slice_width) & 0xFFFFFFFF
            procs.append(
                subprocess.Popen(
                    [GRIND_BINARY, target_le, str(start)],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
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
        ok = out.returncode == 0 and "error" not in text and "rejected" not in text
        if ok:
            return 200, text
        return 500, text[:200]
    return api_post(api, "/block", block)


def mine_one_block(
    api: str, address_script: bytes, verbose: bool = True, rpc: list | None = None
) -> dict | None:
    """Mine and submit one block. Returns result dict, or None to retry later."""
    height, tip_hash, tip_time = tip(api)
    subsidy = block_subsidy(height + 1)
    tip_block = api_get(api, f"/block/{tip_hash}")
    int(tip_block.get("bits", POW_LIMIT_BITS))

    recent = api_get(api, "/blocks")
    if len(recent) < 11:
        older = api_get(api, f"/blocks/{recent[-1]['height'] - 1}")
        recent = recent + (older if isinstance(older, list) else [older])
    mtp = sorted(b["timestamp"] for b in recent[:11])[len(recent[:11]) // 2]

    # ALWAYS date the block at tip_time + 2*spacing: that satisfies the
    # min-difficulty relief exception by construction, regardless of the
    # tip's clock skew — as long as it stays within MTP + 2h (time-too-new).
    block_time = tip_time + RELIEF_AGE + 1
    if block_time > mtp + 7200:
        if verbose:
            print(f"tip {height}: relief timestamp beyond time-too-new limit — waiting")
        return None
    if verbose:
        print(f"⛏️  sniping block {height + 1} (dated tip+1201s, min difficulty)")

    attempt = 0
    while True:
        extra = struct.pack("<Q", int(time.time())) + attempt.to_bytes(2, "little")
        cb = coinbase_tx(height + 1, address_script, subsidy, extra)
        merkle = merkle_single(cb)
        header_head = (
            struct.pack("<I", 0x20000000)
            + bytes.fromhex(tip_hash)[::-1]
            + merkle
            + struct.pack("<III", block_time, POW_LIMIT_BITS, 0)
        )[:-4]

        target_le = target_from_bits(POW_LIMIT_BITS).to_bytes(32, "little").hex()
        ground = None
        if os.path.exists(GRIND_BINARY):
            ground = grind_parallel(header_head, target_le)
        if ground is None:
            nonce, elapsed = grind_header(header_head, target_from_bits(POW_LIMIT_BITS))
        else:
            nonce, elapsed = ground

        header = header_head + struct.pack("<I", nonce)
        block = header + b"\x01" + cb
        block_hash = double_sha(header)[::-1].hex()
        if verbose:
            print(
                f"  block {height + 1} candidate {block_hash[:20]}… "
                f"(nonce {nonce:,} in {elapsed:.2f} s) — submitting"
            )
        status, body = submit_block(api, block, rpc)
        if status == 200:
            return {"height": height + 1, "hash": block_hash, "grind_s": elapsed}
        if verbose:
            print(f"  rejected ({status} {body[:120]}) — re-checking tip")
        height, tip_hash, tip_time = tip(api)
        attempt += 1


def main():
    parser = argparse.ArgumentParser(description="testnet4 self-faucet miner")
    parser.add_argument("address", help="P2WPKH address to pay the subsidy to")
    parser.add_argument(
        "--api", default=API_DEFAULT, help=f"Esplora API (default {API_DEFAULT})"
    )
    parser.add_argument(
        "--once", action="store_true", help="mine at most one block, then exit"
    )
    parser.add_argument(
        "--poll", type=int, default=30, help="tip poll interval in seconds"
    )
    parser.add_argument(
        "--submit-rpc",
        metavar="DATADIR",
        help="Submit via rbitcoin-cli --datadir DATADIR submitblock (local node)",
    )
    args = parser.parse_args()

    from embit import script

    import bitcoin_ops.networks  # noqa: F401 — registers testnet4 in embit

    addr_script = script.address_to_scriptpubkey(args.address)

    rpc = None
    if args.submit_rpc:
        cli = os.path.expanduser("~/bin/rbitcoin-cli")
        rpc = [cli, "--datadir", os.path.expanduser(args.submit_rpc)]
        print(f"submission via rbitcoin RPC ({args.submit_rpc})")

    # Kill orphaned grinders from previous runs (stale headers steal CPU)
    subprocess.run(["pkill", "-f", "miner_grind"], capture_output=True)

    print(f"⛏️  testnet4 self-faucet: mining blocks to {args.address}")
    mined = 0
    while True:
        try:
            result = mine_one_block(args.api, addr_script.data, rpc=rpc)
        except Exception as exc:  # keep looping through transient errors
            print(f"  error: {exc}")
            result = None
        if result:
            mined += 1
            print(
                f"✅ MINED block {result['height']} ({result['grind_s']:.1f} s grind): {result['hash']}"
            )
            print(f"   https://mempool.space/testnet4/block/{result['height']}")
            if args.once:
                break
        time.sleep(args.poll if not result else 5)


if __name__ == "__main__":
    main()
