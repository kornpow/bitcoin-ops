"""Assemble and inspect SegWit blocks from a node-selected transaction template."""

import io
import os
from hashlib import sha256

from embit import compact, script
from embit.transaction import Transaction, TransactionInput, TransactionOutput, Witness

MINER_MESSAGE = b"bitcoin-ops | rbitcoin | Apple Metal | testnet4"


def sha256d(raw):
    return sha256(sha256(raw).digest()).digest()


def merkle_root(leaves):
    level = list(leaves)
    if not level:
        raise ValueError("Empty Merkle tree")
    while len(level) > 1:
        if len(level) % 2:
            level.append(level[-1])
        level = [sha256d(level[i] + level[i + 1]) for i in range(0, len(level), 2)]
    return level[0]


def subsidy(height):
    return 5_000_000_000 >> (height // 210000)


def assemble_transactions(template, payout):
    """Keep the template's dependency order and claim exactly subsidy plus fees."""
    height = template["height"]
    entries = template["transactions"]
    txs = []
    for index, entry in enumerate(entries, 1):
        if any(dep < 1 or dep >= index for dep in entry.get("depends", [])):
            raise ValueError("Template transactions are not dependency ordered")
        raw = bytes.fromhex(entry["data"])
        tx = Transaction.parse(raw)
        if tx.hash()[::-1].hex() != entry["txid"]:
            raise ValueError("Template txid mismatch")
        if sha256d(raw)[::-1].hex() != entry["hash"]:
            raise ValueError("Template witness hash mismatch")
        txs.append(tx)
    fees = sum(entry["fee"] for entry in entries)
    reward = subsidy(height) + fees
    if reward != template["coinbasevalue"] or fees < 0:
        raise ValueError("Template coinbase value mismatch")
    number = height.to_bytes(max(1, (height.bit_length() + 7) // 8), "little")
    if number[-1] & 128:
        number += b"\0"
    height_script = bytes([len(number)]) + number + b"bitcoin-ops Metal" + os.urandom(8)
    witness_root = merkle_root([bytes(32), *(sha256d(tx.serialize()) for tx in txs)])
    commitment = bytes.fromhex("6a24aa21a9ed") + sha256d(witness_root + bytes(32))
    coinbase = Transaction(
        version=1,
        vin=[
            TransactionInput(
                bytes(32),
                0xFFFFFFFF,
                script.Script(height_script),
                witness=Witness([bytes(32)]),
            )
        ],
        vout=[
            TransactionOutput(reward, script.Script(payout)),
            TransactionOutput(
                0, script.Script(b"\x6a" + bytes([len(MINER_MESSAGE)]) + MINER_MESSAGE)
            ),
            TransactionOutput(0, script.Script(commitment)),
        ],
    )
    transactions = [coinbase, *txs]
    payload = compact.to_bytes(len(transactions)) + b"".join(
        tx.serialize() for tx in transactions
    )
    stripped = 80 + len(compact.to_bytes(len(transactions)))
    stripped += sum(len_without_witness(tx) for tx in transactions)
    weight = stripped * 3 + 80 + len(payload)
    if weight > min(template.get("weightlimit", 4_000_000), 4_000_000):
        raise ValueError("Template exceeds block weight limit")
    if 80 + len(payload) > template.get("sizelimit", 4_000_000):
        raise ValueError("Template exceeds block size limit")
    if sum(entry["sigops"] for entry in entries) > template.get("sigoplimit", 80_000):
        raise ValueError("Template exceeds sigop limit")
    return payload, merkle_root(tx.hash() for tx in transactions), fees, weight


def len_without_witness(tx):
    return (
        4
        + len(compact.to_bytes(len(tx.vin)))
        + sum(len(v.serialize()) for v in tx.vin)
        + len(compact.to_bytes(len(tx.vout)))
        + sum(len(v.serialize()) for v in tx.vout)
        + 4
    )


def parse_block_transactions(raw):
    stream = io.BytesIO(raw[80:])
    count = compact.read_from(stream)
    if not 1 <= count <= 100_000:
        raise ValueError("Invalid block transaction count")
    txs = [Transaction.read_from(stream) for _ in range(count)]
    if stream.read(1):
        raise ValueError("Trailing block data")
    if merkle_root(tx.hash() for tx in txs) != raw[36:68]:
        raise ValueError("Invalid transaction Merkle root")
    commitments = [
        out.script_pubkey.data
        for out in txs[0].vout
        if out.script_pubkey.data.startswith(bytes.fromhex("6a24aa21a9ed"))
        and len(out.script_pubkey.data) >= 38
    ]
    if commitments:
        items = txs[0].vin[0].witness.items
        if len(items) != 1 or len(items[0]) != 32:
            raise ValueError("Invalid coinbase witness reserved value")
        root = merkle_root([bytes(32), *(sha256d(tx.serialize()) for tx in txs[1:])])
        if commitments[-1][6:38] != sha256d(root + items[0]):
            raise ValueError("Invalid witness commitment")
    elif any(tx.is_segwit for tx in txs):
        raise ValueError("Missing witness commitment")
    return txs
