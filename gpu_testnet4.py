#!/usr/bin/env python3
"""Continuous local rbitcoin testnet4 miner, using the Metal SHA-256d kernel."""

import argparse
import hashlib
import json
import struct
import subprocess
import time
from pathlib import Path

from mining_blocks import assemble_transactions
from mining_stack import prepare_descendants

ROOT = Path(__file__).resolve().parent
BITS = 0x1D00FFFF
TARGET = 0xFFFF << 208


def sha256d(data):
    return hashlib.sha256(hashlib.sha256(data).digest()).digest()


def grind_header(prefix, should_stop):
    process = subprocess.Popen(
        [str(ROOT / "miner_metal"), TARGET.to_bytes(32, "little").hex()],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    try:
        assert process.stdin is not None and process.stdout is not None
        process.stdin.write(prefix)
        process.stdin.close()
        while process.poll() is None:
            if should_stop():
                return None
            time.sleep(0.1)
        output = process.stdout.read()
        if process.returncode:
            return None
        header = prefix + struct.pack("<I", int(output))
        if int.from_bytes(sha256d(header), "little") > TARGET:
            raise RuntimeError("Metal proof of work failed hashlib verification")
        return header
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()
        if process.stdout is not None:
            process.stdout.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("address")
    parser.add_argument("--datadir", default=str(ROOT / "datadir"))
    parser.add_argument("--poll", type=int, default=10)
    parser.add_argument(
        "--refresh", type=int, default=60, help="mempool template refresh interval"
    )
    parser.add_argument(
        "--stack-depth",
        type=int,
        default=1,
        help="pre-mine up to this many linked blocks (1-6)",
    )
    args = parser.parse_args()
    if not 1 <= args.stack_depth <= 6:
        parser.error("--stack-depth must be between 1 and 6")
    from embit import script

    payout = script.address_to_scriptpubkey(args.address).data
    if not args.address.startswith("tb1"):
        raise SystemExit("A testnet receiving address is required")
    rpc_prefix = [str(Path.home() / "bin/rbitcoin-cli"), "--datadir", args.datadir]

    def rpc(method, *params):
        result = subprocess.run(
            [*rpc_prefix, "--stdin", method],
            input="\n".join(map(str, params)) + ("\n" if params else ""),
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
    prepared = []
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
            template = rpc("getblocktemplate", json.dumps({"rules": ["segwit"]}))
            if template["previousblockhash"] != parent or template["height"] != height:
                continue
            payload, merkle, fees, weight = assemble_transactions(template, payout)
            timestamp = max(timestamp, template["mintime"])
            # Validate the transaction set at the node's current template time
            # and target, before pregrinding our future relief timestamp.
            proposal_header = (
                struct.pack("<I", template["version"])
                + bytes.fromhex(parent)[::-1]
                + merkle
                + struct.pack("<III", template["curtime"], int(template["bits"], 16), 0)
            )
            validation = rpc(
                "getblocktemplate",
                json.dumps(
                    {
                        "mode": "proposal",
                        "rules": ["segwit"],
                        "data": (proposal_header + payload).hex(),
                    }
                ),
            )
            if validation is not None:
                raise RuntimeError(f"Transaction template rejected: {validation}")
            head = (
                struct.pack("<I", template["version"])
                + bytes.fromhex(parent)[::-1]
                + merkle
            )
            head += struct.pack("<II", timestamp, BITS)
            begin = time.monotonic()
            print(
                f"Grinding block {height} on {parent[:16]}; mempool_txs={len(template['transactions'])} fees={fees} sats weight={weight}",
                flush=True,
            )
            expected_txids = tuple(tx["txid"] for tx in template["transactions"])
            cached = next(
                (
                    item
                    for item in prepared
                    if item["parent"] == parent
                    and item["timestamp"] == timestamp
                    and item["txids"] == expected_txids
                ),
                None,
            )
            prepared = []
            if cached:
                block = cached["block"]
                header = block[:80]
                cached_proposal = (
                    header[:68]
                    + struct.pack(
                        "<III", template["curtime"], int(template["bits"], 16), 0
                    )
                    + block[80:]
                )
                rejection = rpc(
                    "getblocktemplate",
                    json.dumps(
                        {
                            "mode": "proposal",
                            "rules": ["segwit"],
                            "data": cached_proposal.hex(),
                        }
                    ),
                )
                if rejection is not None:
                    raise RuntimeError(f"Cached stack candidate rejected: {rejection}")
                print(f"Using pre-mined stack block {height}", flush=True)
            else:
                begin_tip_check = [0.0]

                def root_stopped():
                    if time.monotonic() - begin > 60:
                        return True
                    if time.monotonic() - begin_tip_check[0] >= 1:
                        begin_tip_check[0] = time.monotonic()
                        return rpc("getbestblockhash") != parent
                    return False

                header = grind_header(head, root_stopped)
                if header is None:
                    continue
                block = header + payload
            block_hash = sha256d(header)[::-1].hex()
            candidate_path = records.parent / f"{block_hash}.hex"
            temporary = candidate_path.with_suffix(".tmp")
            temporary.write_text(block.hex() + "\n")
            temporary.replace(candidate_path)
            grind_seconds = round(time.monotonic() - begin, 3)
            print(f"Solved {height}: {block_hash} in {grind_seconds}s", flush=True)
            last_wait = None
            refresh_at = time.monotonic() + max(10, args.refresh)
            refresh = False
            # Prepare linked children during the otherwise idle timestamp wait.
            # Stop well before the relay gate; never delay a valid parent.
            stack_last_check = [0.0]

            def stack_stopped():
                if (
                    time.monotonic() >= refresh_at
                    or time.time() >= timestamp - 7200 - 30
                ):
                    return True
                if time.monotonic() - stack_last_check[0] >= 1:
                    stack_last_check[0] = time.monotonic()
                    return rpc("getbestblockhash") != parent
                return False

            if args.stack_depth > 1 and not stack_stopped():
                root = {"height": height, "hash": block_hash, "timestamp": timestamp}
                prepared = prepare_descendants(
                    root,
                    template,
                    payout,
                    args.stack_depth,
                    rpc,
                    grind_header,
                    stack_stopped,
                )
                folder = records.parent / "stacks"
                folder.mkdir(exist_ok=True)
                for candidate in prepared:
                    (folder / f"{candidate['hash']}.hex").write_text(
                        candidate["block"].hex() + "\n"
                    )
                state = {
                    "root": block_hash,
                    "root_height": height,
                    "depth": 1 + len(prepared),
                    "checked_at": int(time.time()),
                    "descendants": [
                        {k: v for k, v in item.items() if k != "block"}
                        for item in prepared
                    ],
                }
                temporary = folder / "prepared.tmp"
                temporary.write_text(json.dumps(state, indent=2) + "\n")
                temporary.replace(folder / "prepared.json")
                print(f"Prepared stack: {1 + len(prepared)} linked blocks", flush=True)
            while timestamp > int(time.time()) + 7200:
                if rpc("getbestblockhash") != parent:
                    break
                delay = timestamp - int(time.time()) - 7200
                if delay > 45 and time.monotonic() >= refresh_at:
                    refresh = True
                    break
                if delay // 60 != last_wait:
                    print(
                        f"Holding solved block {height}; submit in {delay}s", flush=True
                    )
                    last_wait = delay // 60
                time.sleep(min(1, max(0.001, timestamp - 7200 - time.time())))
            if refresh:
                candidate_path.unlink(missing_ok=True)
                print(f"Refreshing mempool template for {height}", flush=True)
                continue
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
                "mempool_transactions": len(template["transactions"]),
                "fees_sats": fees,
                "weight": weight,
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
