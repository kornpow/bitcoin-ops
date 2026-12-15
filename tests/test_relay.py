"""Validate testnet4 P2P framing before using it for prepared block relay."""

import socket

import pytest

import relay_testnet4 as relay
from relay_testnet4 import message, receive


@pytest.mark.parametrize("command,payload", [("verack", b""), ("ping", b"12345678")])
def test_roundtrip(command, payload):
    left, right = socket.socketpair()
    with left, right:
        left.sendall(message(command, payload))
        assert receive(right) == (command, payload)


@pytest.mark.parametrize("index", [0, 20])
def test_reject_corrupted_network_or_checksum(index):
    packet = bytearray(message("ping", b"12345678"))
    packet[index] ^= 1
    left, right = socket.socketpair()
    with left, right:
        left.sendall(packet)
        with pytest.raises(ValueError):
            receive(right)


def test_expanded_peer_target_preserves_active_peers_and_deduplicates(
    tmp_path, monkeypatch
):
    (tmp_path / "logs").mkdir()
    monkeypatch.setattr(relay, "ROOT", tmp_path)

    def rpc(method, *args):
        if method == "getpeerinfo":
            return [{"addr": "8.8.8.8:48333", "network": "ipv4"}]
        assert args == (400,)
        return [{"address": "8.8.8.8", "port": 48333, "network": "ipv4"}] + [
            {"address": f"9.1.{i // 256}.{i % 256}", "port": 48333, "network": "ipv4"}
            for i in range(300)
        ]

    monkeypatch.setattr(relay, "rpc", rpc)
    peers = relay.relay_targets(200)
    assert len(peers) == len(set(peers)) == 200
    assert peers[0] == "8.8.8.8:48333"
    retained = relay.relay_targets(200, connected=["1.1.1.1:48333"])
    assert retained[0] == "1.1.1.1:48333"
    assert len(retained) == 200
