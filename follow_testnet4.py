#!/usr/bin/env python3
"""Follow the public testnet4 tip when the local node remains on an equal-work fork.

Every imported block is validated by rbitcoin. A public API chooses only the
preference between valid branches; lower-work branches are never selected.
"""

import hashlib
import json
import subprocess
import time
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path

from peer_adoption import MAX_AGE, observations

ROOT = Path(__file__).resolve().parent
API = "https://blockstream.info/testnet4/api"
CLI = [str(Path.home() / "bin/rbitcoin-cli"), "--datadir", str(ROOT / "datadir")]


def rpc(method, *params, stdin=None):
    args = [*CLI]
    if stdin is not None:
        args.append("--stdin")
    args += [method, *map(str, params)]
    result = subprocess.run(
        args, input=stdin, capture_output=True, text=True, timeout=120, check=True
    )
    value = result.stdout.strip()
    try:
        return json.loads(value) if value else None
    except json.JSONDecodeError:
        return value


def api(path, raw=False):
    with urllib.request.urlopen(API + path, timeout=30) as response:
        data = response.read()
    return data if raw else json.loads(data)


def peer_supported(block_hash):
    snapshot = observations(block_hash)
    if not 0 <= time.time() - snapshot["checked_at"] <= MAX_AGE:
        return False
    votes = snapshot["observations"]
    supporters = sum(selected == block_hash for selected in votes.values())
    alternatives = Counter(
        selected for selected in votes.values() if selected != block_hash
    )
    strongest_alternative = max(alternatives.values(), default=0)
    return (
        len(votes) >= 3
        # Peers that cannot locate our parent must not disappear from the
        # denominator and turn a small minority into apparent broad support.
        and supporters >= max(len(votes), snapshot.get("attempted", len(votes))) / 3
        and supporters > strongest_alternative
    )


def supported_owned_ancestor(info, public_tip):
    cursor = info["bestblockhash"]
    public = public_tip
    for _ in range(32):
        # Support for a shared ancestor says nothing about which child won.
        if cursor == public["id"]:
            return None
        if (ROOT / "logs" / f"{cursor}.hex").exists() and peer_supported(cursor):
            return cursor
        header = rpc("getblockheader", cursor)
        cursor = header.get("previousblockhash")
        if not cursor:
            break
        public = api("/block/" + public["previousblockhash"])
    return None


def align(info, tip):
    branch = []
    block = tip
    for _ in range(32):
        if (
            block["height"] <= info["blocks"]
            and rpc("getblockhash", block["height"]) == block["id"]
        ):
            break
        branch.append(block)
        block = api("/block/" + block["previousblockhash"])
    else:
        raise RuntimeError("No common ancestor in 32 blocks")
    folder = ROOT / "logs/public-chain"
    folder.mkdir(exist_ok=True)
    for block in reversed(branch):
        path = folder / f"{block['height']}-{block['id']}.hex"
        raw = (
            bytes.fromhex(path.read_text())
            if path.exists()
            else api("/block/" + block["id"] + "/raw", raw=True)
        )
        digest = hashlib.sha256(hashlib.sha256(raw[:80]).digest()).digest()[::-1].hex()
        if digest != block["id"]:
            raise RuntimeError("Public block hash mismatch")
        path.write_text(raw.hex() + "\n")
        rejection = rpc("submitblock", stdin=raw.hex() + "\n")
        if rejection not in (
            None,
            "duplicate",
            "inconclusive",
            "duplicate-inconclusive",
        ):
            raise RuntimeError(f"Public block rejected: {rejection}")
    header = rpc("getblockheader", tip["id"])
    current = rpc("getblockchaininfo")
    if int(header["chainwork"], 16) < int(current["chainwork"], 16):
        return
    rpc("preciousblock", tip["id"])
    print(f"Selected public tip {tip['height']} {tip['id']}", flush=True)


def main():
    pending = None
    retained = None
    retry_delay = 300
    print("Following public testnet4 fork preference", flush=True)
    while True:
        try:
            info = rpc("getblockchaininfo")
            if info["chain"] != "testnet4" or info["initialblockdownload"]:
                time.sleep(10)
                continue
            tip = api("/blocks")[0]
            if info["blocks"] == tip["height"] and info["bestblockhash"] != tip["id"]:
                owned = supported_owned_ancestor(info, tip)
                if owned:
                    pending = None
                    if retained != owned:
                        print(
                            f"Retaining peer-supported mined branch {owned}; awaiting more work",
                            flush=True,
                        )
                        retained = owned
                    time.sleep(30)
                    continue
                retained = None
                state = (info["bestblockhash"], tip["id"])
                if pending is None or pending[0] != state:
                    pending = (state, time.monotonic())
                    print(
                        f"Observing equal-height fork at {tip['height']}; settling for 60s",
                        flush=True,
                    )
                elif time.monotonic() - pending[1] >= 60:
                    align(info, tip)
                    pending = None
            else:
                pending = None
            retry_delay = 300
        except KeyboardInterrupt:
            return
        except Exception as exc:
            print(f"Public tip follow: {exc}", flush=True)
            if isinstance(exc, urllib.error.HTTPError) and exc.code == 429:
                print(f"Public tip rate limited; retry in {retry_delay}s", flush=True)
                time.sleep(retry_delay)
                retry_delay = min(retry_delay * 2, 1800)
                continue
        time.sleep(30)


if __name__ == "__main__":
    main()
