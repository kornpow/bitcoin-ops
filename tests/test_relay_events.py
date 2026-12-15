"""Announcement measurements must distinguish block inventory from transactions."""

import json
import struct
from pathlib import Path

import pytest

from relay_events import RelayEvents, block_events


def test_inventory_filters_transactions_and_handles_witness_flag():
    payload = b"\x03" + struct.pack("<I", 1) + b"a" * 32
    payload += struct.pack("<I", 2) + b"b" * 32
    payload += struct.pack("<I", 0x40000002) + b"c" * 32
    assert block_events("inv", payload) == [
        {"hash": (b"b" * 32).hex()},
        {"hash": (b"c" * 32).hex()},
    ]


@pytest.mark.parametrize(
    "payload", [b"", b"\x01", b"\xfd\x01\x00" + bytes(36), b"\xfe\xff"]
)
def test_truncated_or_nonminimal_inventory_is_ignored(payload):
    assert block_events("inv", payload) == []


def test_headers_and_send_events_share_block_identity(tmp_path):
    raw = bytes.fromhex(
        (Path(__file__).parent / "fixtures/synthetic_miner_block.hex").read_text()
    )
    header = raw[:80]
    expected = block_events("headers", b"\x01" + header + b"\x00")
    assert len(expected) == 1
    assert expected == block_events("local_send_start", header)
    assert block_events("headers", b"\x01" + header + b"\x01") == []
    path = tmp_path / "events.jsonl"
    recorder = RelayEvents(path)
    recorder("peer", "local_send_start", header)
    recorder("peer", "headers", b"\x01" + header + b"\x00")
    recorder.close()
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert [row["event"] for row in rows] == ["local_send_start", "headers"]
    assert rows[0]["hash"] == rows[1]["hash"]
    assert rows[0]["monotonic_ns"] <= rows[1]["monotonic_ns"]
