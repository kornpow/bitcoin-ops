"""Prepare linked descendants without repeating transactions or crossing retargets."""

import struct
import time

from mining_blocks import assemble_transactions, sha256d, subsidy


def descendant_template(template, height, used_txids):
    entries = template["transactions"]
    selected = [
        (index, entry)
        for index, entry in enumerate(entries, 1)
        if entry["txid"] not in used_txids
    ]
    new_indices = {old: new for new, (old, _) in enumerate(selected, 1)}
    transactions: list[dict] = []
    for _, entry in selected:
        transactions.append(
            {
                **entry,
                "depends": [
                    new_indices[dep]
                    for dep in entry.get("depends", [])
                    if dep in new_indices
                ],
            }
        )
    return {
        **template,
        "height": height,
        "transactions": transactions,
        "coinbasevalue": subsidy(height) + sum(tx["fee"] for tx in transactions),
    }


def prepare_descendants(root, root_template, payout, depth, rpc, grind, should_stop):
    """Return a speculative chain; node validation still gates later submission."""
    prepared = []
    used = {tx["txid"] for tx in root_template["transactions"]}
    parent = root
    for _ in range(depth - 1):
        height = parent["height"] + 1
        if height % 2016 == 0 or should_stop():
            break
        template = rpc("getblocktemplate", '{"rules":["segwit"]}')
        if template["previousblockhash"] != root_template["previousblockhash"]:
            break
        template = descendant_template(template, height, used)
        timestamp = parent["timestamp"] + 1201
        started = time.monotonic()
        while not should_stop():
            payload, merkle, fees, weight = assemble_transactions(template, payout)
            prefix = (
                struct.pack("<I", template["version"])
                + bytes.fromhex(parent["hash"])[::-1]
                + merkle
                + struct.pack("<II", timestamp, 0x1D00FFFF)
            )
            header = grind(prefix, should_stop)
            if header is None:
                continue
            block = header + payload
            candidate: dict = dict(
                height=height,
                hash=sha256d(header)[::-1].hex(),
                parent=parent["hash"],
                timestamp=timestamp,
                block=block,
                fees=fees,
                weight=weight,
                txids=tuple(tx["txid"] for tx in template["transactions"]),
                grind_seconds=round(time.monotonic() - started, 3),
            )
            prepared.append(candidate)
            used.update(candidate["txids"])
            parent = candidate
            print(
                f"Stack prepared {height}: {candidate['hash']}; mempool_txs={len(candidate['txids'])}",
                flush=True,
            )
            break
        else:
            break
    return prepared
