"""Prefer a widely relayed equal-work tip after two independent polling rounds."""

import concurrent.futures
import time

from peer_adoption import active_child, sample_peers
from relay_testnet4 import rpc, sha256d


def eligible(info, header):
    return (
        info["chain"] == "testnet4"
        and not info["initialblockdownload"]
        and info["blocks"] == info["headers"] == header["height"]
        and int(info["chainwork"], 16) == int(header["chainwork"], 16)
        and info["bestblockhash"] != header["hash"]
    )


def poll(previous=None):
    info = rpc("getblockchaininfo")
    for tip in rpc("getchaintips"):
        if (
            tip["status"] not in ("valid-fork", "valid-headers")
            or tip["height"] != info["blocks"]
            or not 1 <= tip["branchlen"] <= 32
        ):
            continue
        header = rpc("getblockheader", tip["hash"])
        if not eligible(info, header):
            continue
        peers = sample_peers()
        if len(peers) < 8:
            return None
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            votes = list(
                pool.map(
                    lambda addr: active_child(
                        addr, header["height"], header["previousblockhash"]
                    ),
                    peers,
                )
            )
        support = votes.count(header["hash"])
        print(
            "Alternative",
            header["hash"],
            "support",
            support,
            "/",
            len(peers),
            flush=True,
        )
        if support * 100 < 55 * len(peers):
            continue
        pair = (info["bestblockhash"], header["hash"])
        if previous != pair:
            return pair
        cursor = header["hash"]
        for _ in range(tip["branchlen"]):
            raw = bytes.fromhex(rpc("getblock", cursor, 0))
            if len(raw) <= 80 or sha256d(raw[:80])[::-1].hex() != cursor:
                raise ValueError("Missing or mismatched fork block")
            cursor = raw[4:36][::-1].hex()
        if cursor != rpc("getblockhash", info["blocks"] - tip["branchlen"]):
            return None
        current = rpc("getblockchaininfo")
        if current["bestblockhash"] != pair[0] or not eligible(current, header):
            return None
        rpc("preciousblock", pair[1])
        print("Node tip after preference", rpc("getbestblockhash"), flush=True)
        return None
    return None


if __name__ == "__main__":
    previous = None
    while True:
        try:
            previous = poll(previous)
        except Exception as exc:
            previous = None
            print("Fork check deferred", exc, flush=True)
        time.sleep(90)
