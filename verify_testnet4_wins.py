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
from embit.transaction import Transaction

ROOT = Path(__file__).resolve().parent
API = "https://blockstream.info/testnet4/api"


def inspect_candidate(path, address):
    raw = bytes.fromhex(path.read_text())
    if len(raw) < 82 or raw[80] != 1:
        return None
    digest = hashlib.sha256(hashlib.sha256(raw[:80]).digest()).digest()
    if (
        digest[::-1].hex() != path.stem
        or int.from_bytes(digest, "little") > 0xFFFF << 208
    ):
        return None
    tx = Transaction.parse(raw[81:])
    if tx.hash() != raw[36:68]:
        return None
    if len(tx.vin) != 1 or tx.vin[0].txid != bytes(32) or tx.vin[0].vout != 0xFFFFFFFF:
        return None
    height_script = tx.vin[0].script_sig.data
    height = int.from_bytes(height_script[1 : 1 + height_script[0]], "little")
    expected = script.address_to_scriptpubkey(address).data
    subsidy = 5_000_000_000 >> (height // 210000)
    if not any(
        out.script_pubkey.data == expected and out.value == subsidy for out in tx.vout
    ):
        return None
    return {
        "height": height,
        "hash": path.stem,
        "address": address,
        "subsidy_sats": subsidy,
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
    args = parser.parse_args()
    previous = None
    while True:
        verified = []
        pending = []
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
        verified.sort(key=lambda block: block["height"])
        proof = {
            "verified_public_wins": len(verified),
            "target": args.count,
            "blocks": verified,
            "unconfirmed_candidates": pending,
            "checked_at": int(time.time()),
            "source": API,
        }
        (ROOT / "logs/public-wins.json").write_text(json.dumps(proof, indent=2) + "\n")
        state = tuple(block["hash"] for block in verified)
        if state != previous:
            print(json.dumps(proof), flush=True)
            previous = state
        if len(verified) >= args.count:
            return
        if not args.watch:
            raise SystemExit(1)
        time.sleep(30)


if __name__ == "__main__":
    main()
