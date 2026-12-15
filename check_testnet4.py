"""Cross-check the local tip and latest owned block using fresh peer headers."""

import argparse
import json
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from peer_adoption import active_child, sample_peers
from relay_testnet4 import rpc
from verify_node_wins import audit


def summarize(expected, replies):
    counts = Counter(replies)
    unknown = counts.pop(None, 0)
    matches = counts.pop(expected, 0)
    if counts:
        status = "conflict"
    elif len(replies) >= 8 and matches * 4 >= len(replies) * 3:
        status = "corroborated"
    else:
        status = "inconclusive"
    return dict(
        status=status,
        attempted=len(replies),
        matches=matches,
        inconclusive=unknown,
        other_hashes=dict(counts),
    )


def check(address):
    report = audit(address)
    height = report["tip_height"]
    targets = {"tip": (height, report["tip_hash"])}
    if report["blocks"]:
        latest = report["blocks"][-1]
        targets["latest_owned"] = (latest["height"], latest["hash"])
    peers = sample_peers()
    results = {}
    with ThreadPoolExecutor(8) as pool:
        for h, expected in dict.fromkeys(targets.values()):
            parent = rpc("getblockhash", h - 1)
            replies = list(
                pool.map(
                    active_child, peers, [height] * len(peers), [parent] * len(peers)
                )
            )
            results[h, expected] = dict(
                height=h,
                hash=expected,
                confirmations=height - h + 1,
                **summarize(expected, replies),
            )
    if rpc("getbestblockhash") != report["tip_hash"]:
        raise RuntimeError("Tip changed during peer sampling. Retry the check.")
    return {
        "checked_at": int(time.time()),
        "chainwork": report["chainwork"],
        "local_active_count": report["active_chain_wins"],
        **{key: results[target] for key, target in targets.items()},
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("address")
    result = check(parser.parse_args().address)
    print(json.dumps(result, indent=2))
    if any(
        result[k]["status"] != "corroborated"
        for k in ("tip", "latest_owned")
        if k in result
    ):
        raise SystemExit(1)
