"""Fresh fork observations must not inherit stale relay support."""

import json
import struct
from pathlib import Path

import pytest

import peer_adoption as adoption


@pytest.mark.parametrize("same_parent,count", [(True, 1), (True, 253), (False, 1)])
def test_active_child_checks_parent_and_compact_count(monkeypatch, same_parent, count):
    parent = "a" * 64
    header = (
        bytes(4) + bytes.fromhex(parent if same_parent else "b" * 64)[::-1] + bytes(44)
    )
    prefix = bytes([count]) if count < 253 else b"\xfd" + struct.pack("<H", count)
    payload = prefix + (header + b"\x00") * count

    class Socket:
        closed = False

        def sendall(self, _):
            pass

        def settimeout(self, _):
            pass

        def close(self):
            self.closed = True

    sock = Socket()
    monkeypatch.setattr(adoption, "connect_peer", lambda *_: (sock, 0.1, 0.2))
    monkeypatch.setattr(adoption, "receive", lambda _: ("headers", payload))
    expected = adoption.sha256d(header)[::-1].hex() if same_parent else None
    assert adoption.active_child("192.0.2.1:48333", 10, parent) == expected
    assert sock.closed


def test_failed_refresh_replaces_old_support(tmp_path, monkeypatch):
    logs = tmp_path / "logs"
    logs.mkdir()
    raw = bytes.fromhex(
        (Path(__file__).parent / "fixtures/synthetic_miner_block.hex").read_text()
    )
    block_hash = adoption.sha256d(raw[:80])[::-1].hex()
    (logs / f"{block_hash}.hex").write_text(raw.hex())
    folder = logs / "peer-adoption"
    folder.mkdir()
    path = folder / f"{block_hash}.json"
    path.write_text(
        json.dumps({"checked_at": 100, "observations": {"old": block_hash}})
    )
    monkeypatch.setattr(adoption, "ROOT", tmp_path)
    monkeypatch.setattr(adoption.time, "time", lambda: 200)
    monkeypatch.setattr(adoption, "rpc", lambda *_: {"height": 10})
    monkeypatch.setattr(adoption, "sample_peers", lambda: ["192.0.2.1:48333"])
    calls = []

    def query(*args):
        calls.append(args)
        return None

    monkeypatch.setattr(adoption, "active_child", query)
    result = adoption.observations(block_hash)
    assert result["observations"] == {}
    assert json.loads(path.read_text())["observations"] == {}
    adoption.observations(block_hash)
    assert len(calls) == 1  # Fresh empty snapshots also prevent a retry storm.


def test_peer_sample_is_bounded_and_diverse(tmp_path, monkeypatch):
    (tmp_path / "logs").mkdir()
    monkeypatch.setattr(adoption, "ROOT", tmp_path)
    peers = [
        {"addr": f"8.{i}.0.{j}:48333", "network": "ipv4"}
        for i in range(30)
        for j in (1, 2)
    ]
    monkeypatch.setattr(adoption, "rpc", lambda *_: peers)
    result = adoption.sample_peers()
    assert len(result) == 16
    assert len({address.split(".")[1] for address in result}) == 16
