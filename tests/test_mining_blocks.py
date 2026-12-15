"""Exercise multi-transaction assembly, witness commitments, and relay budgets."""

import struct

import pytest
from embit import compact, script
from embit.transaction import Transaction, TransactionInput, TransactionOutput, Witness

from mining_blocks import (
    assemble_transactions,
    parse_block_transactions,
    sha256d,
)
from relay_testnet4 import relay_margins

ADDRESS = "tb1q0xcqpzrky6eff2g52qdye53xkk9jxkvraulyla"


def template_with_dependencies():
    parent = Transaction(
        vin=[TransactionInput(bytes([1]) * 32, 0, witness=Witness([b"signature"]))],
        vout=[TransactionOutput(1000, script.Script(b"\x51"))],
    )
    child = Transaction(
        vin=[TransactionInput(parent.txid(), 0)],
        vout=[TransactionOutput(900, script.Script(b"\x51"))],
    )
    entries = []
    for tx, fee, depends in [(parent, 200, []), (child, 100, [1])]:
        entries.append(
            dict(
                data=tx.serialize().hex(),
                txid=tx.txid().hex(),
                hash=sha256d(tx.serialize())[::-1].hex(),
                fee=fee,
                depends=depends,
                sigops=0,
            )
        )
    return dict(
        height=12345,
        transactions=entries,
        coinbasevalue=5_000_000_300,
        weightlimit=4_000_000,
        sigoplimit=80000,
        sizelimit=4_000_000,
    )


def block(template):
    payload, root, fees, weight = assemble_transactions(
        template, script.address_to_scriptpubkey(ADDRESS).data
    )
    header = (
        struct.pack("<I", 0x20000000)
        + bytes(32)
        + root
        + struct.pack("<III", 1, 0x1D00FFFF, 0)
    )
    return header + payload, fees, weight


def test_segwit_dependency_order_coinbase_fees_and_weight():
    raw, fees, weight = block(template_with_dependencies())
    txs = parse_block_transactions(raw)
    assert len(txs) == 3
    assert txs[2].vin[0].txid == txs[1].txid()
    assert fees == 300
    assert txs[0].vout[0].value == 5_000_000_300
    assert txs[0].vin[0].witness.items == [bytes(32)]
    message = b"bitcoin-ops | rbitcoin | Apple Metal | testnet4"
    assert txs[0].vout[1].value == 0
    assert (
        txs[0].vout[1].script_pubkey.data == b"\x6a" + bytes([len(message)]) + message
    )
    stripped = Transaction.parse(txs[0].serialize())
    for tx in txs:
        for vin in tx.vin:
            vin.witness = Witness([])
    base_size = 80 + len(compact.to_bytes(3)) + sum(len(tx.serialize()) for tx in txs)
    assert weight == base_size * 3 + len(raw)
    assert stripped.vout[-1].script_pubkey.data.startswith(
        bytes.fromhex("6a24aa21a9ed")
    )


def test_changed_witness_rejected_even_with_unchanged_txids():
    raw, _, _ = block(template_with_dependencies())
    assert b"signature" in raw
    with pytest.raises(ValueError, match="witness commitment"):
        parse_block_transactions(raw.replace(b"signature", b"Signature"))


def test_bad_dependency_and_excess_weight_rejected():
    template = template_with_dependencies()
    template["transactions"][1]["depends"] = [2]
    with pytest.raises(ValueError, match="dependency"):
        block(template)
    template = template_with_dependencies()
    template["weightlimit"] = 100
    with pytest.raises(ValueError, match="weight"):
        block(template)


def test_incorrect_fee_total_and_txid_rejected():
    template = template_with_dependencies()
    template["coinbasevalue"] += 1
    with pytest.raises(ValueError, match="coinbase value"):
        block(template)
    template = template_with_dependencies()
    template["transactions"][0]["txid"] = "00" * 32
    with pytest.raises(ValueError, match="txid"):
        block(template)


def test_large_blocks_have_bounded_retries():
    assert len(relay_margins(300)) > 50
    assert relay_margins(84_000)[0] == -0.150
    assert len(relay_margins(84_000)) == 8
    assert len(relay_margins(200_000)) == 4
    assert relay_margins(1_000_000) == (0.025, 0.300)


def test_compact_size_count_above_252():
    template = template_with_dependencies()
    entries = []
    for index in range(252):
        tx = Transaction(
            vin=[TransactionInput((index + 1).to_bytes(32, "little"), 0)],
            vout=[TransactionOutput(900, script.Script(b"\x51"))],
        )
        entries.append(
            dict(
                data=tx.serialize().hex(),
                txid=tx.txid().hex(),
                hash=sha256d(tx.serialize())[::-1].hex(),
                fee=0,
                depends=[],
                sigops=0,
            )
        )
    template["transactions"] = entries
    template["coinbasevalue"] = 5_000_000_000
    raw, _, _ = block(template)
    assert raw[80:83] == b"\xfd\xfd\x00"
    assert len(parse_block_transactions(raw)) == 253
