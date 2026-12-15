#!/usr/bin/env python3
"""Account for mined rewards using the fully validating testnet4 node."""

import argparse
import json
import time

from relay_testnet4 import ROOT, rpc
from verify_testnet4_wins import inspect_candidate


def audit(address):
    info = rpc("getblockchaininfo")
    if info["chain"] != "testnet4" or info["initialblockdownload"]:
        raise RuntimeError("testnet4 node must be synced")
    published = {
        json.loads(line)["hash"]
        for line in (ROOT / "logs/mined-blocks.jsonl").read_text().splitlines()
        if line.strip()
    }
    # Include older owned blocks whose original receipt was not recorded.
    previous = ROOT / "logs/public-wins.json"
    if previous.exists():
        published.update(b["hash"] for b in json.loads(previous.read_text())["blocks"])
    blocks = []
    for block_hash in sorted(published):
        path = ROOT / "logs" / f"{block_hash}.hex"
        if not path.exists():
            raise RuntimeError(f"Missing owned block artifact: {block_hash}")
        candidate = inspect_candidate(path, address)
        if candidate is None:
            raise RuntimeError(f"Invalid owned block artifact: {block_hash}")
        if candidate["height"] > info["blocks"]:
            continue
        if rpc("getblockhash", candidate["height"]) != block_hash:
            continue
        header = rpc("getblockheader", block_hash)
        if header.get("confirmations", 0) < 1:
            raise RuntimeError("Chain changed during audit")
        candidate["confirmations"] = header["confirmations"]
        blocks.append(candidate)
    if rpc("getbestblockhash") != info["bestblockhash"]:
        raise RuntimeError("Chain changed during audit; retry next pass")
    return {
        "source": "rbitcoin RPC validated active chain",
        "checked_at": int(time.time()),
        "tip_hash": info["bestblockhash"],
        "tip_height": info["blocks"],
        "chainwork": info["chainwork"],
        "active_chain_wins": len(blocks),
        "blocks": sorted(blocks, key=lambda b: b["height"]),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("address")
    parser.add_argument("--continuous", action="store_true")
    parser.add_argument("--interval", type=int, default=60)
    args = parser.parse_args()
    while True:
        try:
            report = audit(args.address)
            path = ROOT / "logs/node-wins.json"
            temporary = path.with_suffix(".tmp")
            temporary.write_text(json.dumps(report, indent=2) + "\n")
            temporary.replace(path)
            print(
                json.dumps({k: v for k, v in report.items() if k != "blocks"}),
                flush=True,
            )
        except Exception as exc:
            print(
                f"Node audit incomplete; preserving previous report: {exc}", flush=True
            )
            if not args.continuous:
                raise
        if not args.continuous:
            return
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
