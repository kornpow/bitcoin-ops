"""Check speculative chain linkage, transaction ownership, and stopping rules."""

import struct

from embit import script
from embit.transaction import Transaction, TransactionInput, TransactionOutput

from mining_blocks import parse_block_transactions, sha256d, subsidy
from mining_stack import descendant_template, prepare_descendants


def entry(number, fee, depends=None):
    tx = Transaction(
        vin=[TransactionInput(number.to_bytes(32, "little"), 0)],
        vout=[TransactionOutput(100, script.Script(b"\x51"))],
    )
    return dict(
        txid=tx.txid().hex(),
        hash=sha256d(tx.serialize())[::-1].hex(),
        data=tx.serialize().hex(),
        fee=fee,
        sigops=0,
        depends=depends or [],
    )


def test_descendants_do_not_repeat_transactions_and_reindex_dependencies():
    transactions = [entry(1, 1), entry(2, 2, [1]), entry(3, 3, [2])]
    template = dict(transactions=transactions)
    child = descendant_template(template, 210000, {transactions[0]["txid"]})
    assert child["coinbasevalue"] == subsidy(210000) + 5
    assert [tx["depends"] for tx in child["transactions"]] == [[], [1]]


def test_linked_stack_advances_timestamp_and_bip34_height():
    original = entry(1, 10)
    new = entry(2, 20)
    root_template = dict(
        height=12345,
        previousblockhash="11" * 32,
        version=0x20000000,
        transactions=[original],
    )
    root = dict(height=12345, hash="22" * 32, timestamp=123456)
    snapshots = []

    def rpc(*args):
        snapshots.append(args)
        return {**root_template, "transactions": [original, new]}

    # Fake only grinding: these fixtures test assembly, not proof of work.
    result = prepare_descendants(
        root,
        root_template,
        b"\x51",
        6,
        rpc,
        lambda prefix, stop: prefix + bytes(4),
        lambda: False,
    )
    assert len(result) == 5
    previous: dict = root
    for candidate in result:
        assert candidate["parent"] == previous["hash"]
        assert candidate["timestamp"] == previous["timestamp"] + 1201
        assert candidate["block"][4:36][::-1].hex() == previous["hash"]
        txs = parse_block_transactions(candidate["block"])
        height_script = txs[0].vin[0].script_sig.data
        assert (
            int.from_bytes(height_script[1 : 1 + height_script[0]], "little")
            == candidate["height"]
        )
        assert (
            struct.unpack("<I", candidate["block"][68:72])[0] == candidate["timestamp"]
        )
        previous = candidate
    assert result[0]["txids"] == (new["txid"],)
    assert result[0]["fees"] == 20
    assert all(
        candidate["txids"] == () and candidate["fees"] == 0 for candidate in result[1:]
    )


def test_stack_stops_at_retarget_and_when_cancelled():
    root = dict(height=2015, hash="22" * 32, timestamp=123456)

    def unexpected(*args):
        raise AssertionError("Must stop before requesting or grinding work")

    assert (
        prepare_descendants(
            root,
            {"transactions": []},
            b"\x51",
            6,
            unexpected,
            unexpected,
            lambda: False,
        )
        == []
    )
    root["height"] = 12345
    assert (
        prepare_descendants(
            root, {"transactions": []}, b"\x51", 6, unexpected, unexpected, lambda: True
        )
        == []
    )
