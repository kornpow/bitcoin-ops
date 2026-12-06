"""Validate testnet4 P2P framing before using it for prepared block relay."""

import socket

import pytest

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
