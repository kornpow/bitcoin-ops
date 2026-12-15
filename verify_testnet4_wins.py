#!/usr/bin/env python3
"""Verify owned mined candidates against the public testnet4 chain."""

import argparse
import contextlib
import hashlib
import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

from embit import script

from mining_blocks import parse_block_transactions

ROOT = Path(__file__).resolve().parent
API = "https://blockstream.info/testnet4/api"


def inspect_candidate(path, address):
    raw = bytes.fromhex(path.read_text())
    if len(raw) < 82:
        return None
    digest = hashlib.sha256(hashlib.sha256(raw[:80]).digest()).digest()
    if (
        digest[::-1].hex() != path.stem
        or int.from_bytes(digest, "little") > 0xFFFF << 208
    ):
        return None
    try:
        transactions = parse_block_transactions(raw)
    except Exception:
        return None
    tx = transactions[0]
    if len(tx.vin) != 1 or tx.vin[0].txid != bytes(32) or tx.vin[0].vout != 0xFFFFFFFF:
        return None
    height_script = tx.vin[0].script_sig.data
    height = int.from_bytes(height_script[1 : 1 + height_script[0]], "little")
    expected = script.address_to_scriptpubkey(address).data
    subsidy = 5_000_000_000 >> (height // 210000)
    payout = sum(out.value for out in tx.vout if out.script_pubkey.data == expected)
    if payout < subsidy:
        return None
    return {
        "height": height,
        "hash": path.stem,
        "address": address,
        "subsidy_sats": subsidy,
        "payout_sats": payout,
        "fees_sats": payout - subsidy,
        "transactions": len(transactions),
    }


def public_status(block_hash):
    try:
        with urllib.request.urlopen(
            f"{API}/block/{block_hash}/status", timeout=15
        ) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {"in_best_chain": False}
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("address")
    parser.add_argument("--count", type=int, default=3)
    parser.add_argument("--watch", action="store_true")
    parser.add_argument(
        "--continuous",
        action="store_true",
        help="verify indefinitely without a win limit",
    )
    parser.add_argument(
        "--interval", type=int, default=60, help="verification interval in seconds"
    )
    args = parser.parse_args()
    previous = None
    retry_delay = 300
    while True:
        verified = []
        pending = []
        incomplete = False
        published = set()
        records = ROOT / "logs/mined-blocks.jsonl"
        if records.exists():
            for line in records.read_text().splitlines():
                with contextlib.suppress(json.JSONDecodeError, KeyError):
                    published.add(json.loads(line)["hash"])
        relay_log = ROOT / "logs/relay.log"
        if relay_log.exists():
            published.update(
                re.findall(r"Relayed ([0-9a-f]{64})", relay_log.read_text())
            )
        for path in (ROOT / "logs").glob("*.hex"):
            if path.stem not in published:
                continue
            try:
                raw = bytes.fromhex(path.read_text())
                if int.from_bytes(raw[68:72], "little") > int(time.time()) + 7200:
                    continue
                candidate = inspect_candidate(path, args.address)
                if not candidate:
                    continue
                status = public_status(candidate["hash"])
                if (
                    status.get("in_best_chain")
                    and status.get("height") == candidate["height"]
                ):
                    verified.append(candidate)
                else:
                    pending.append(candidate["hash"])
            except Exception as exc:
                print(f"Verification {path.stem}: {exc}", flush=True)
                incomplete = True
                if isinstance(exc, urllib.error.HTTPError) and exc.code == 429:
                    break
        if incomplete:
            print(
                f"Verification incomplete; preserving last report; retry in {retry_delay}s",
                flush=True,
            )
            if not (args.watch or args.continuous):
                raise SystemExit(1)
            time.sleep(retry_delay)
            retry_delay = min(retry_delay * 2, 1800)
            continue
        retry_delay = 300
        verified.sort(key=lambda block: block["height"])
        proof = {
            "verified_public_wins": len(verified),
            "target": None if args.continuous else args.count,
            "blocks": verified,
            "unconfirmed_candidates": pending,
            "checked_at": int(time.time()),
            "source": API,
        }
        proof_path = ROOT / "logs/public-wins.json"
        temporary = proof_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(proof, indent=2) + "\n")
        temporary.replace(proof_path)
        state = tuple(block["hash"] for block in verified)
        if state != previous:
            print(json.dumps(proof), flush=True)
            previous = state
        if not args.continuous and len(verified) >= args.count:
            return
        if not (args.watch or args.continuous):
            raise SystemExit(1)
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
