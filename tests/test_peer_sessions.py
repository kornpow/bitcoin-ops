"""Exercise persistent sockets and ownership using real local socket pairs."""

import socket
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import relay_testnet4 as relay
from peer_sessions import PeerSession, WarmPeers
from relay_testnet4 import message, receive


def test_reuses_socket_and_answers_idle_ping():
    left, right = socket.socketpair()
    connections = []

    def connect(*_):
        connections.append(left)
        return left, 0.1, 0.2

    pool = WarmPeers(connect, receive, message)
    try:
        pool.warm(["peer"], 10)
        assert pool.sessions["peer"].ready.wait(1)
        first = pool.run("peer", lambda sock, _: id(sock))
        right.sendall(message("ping", b"12345678"))
        right.settimeout(1)
        assert receive(right) == ("pong", b"12345678")
        second = pool.run("peer", lambda sock, _: id(sock))
        assert first == second
        assert len(connections) == 1
    finally:
        pool.close()
        pool.sessions["peer"].thread.join(1)
        right.close()
    assert left.fileno() == -1


def test_disconnect_reconnects_and_does_not_reuse_failed_socket():
    pairs = [socket.socketpair(), socket.socketpair()]
    connections = []
    reconnected = threading.Event()

    def connect(*_):
        index = len(connections)
        connections.append(pairs[index][0])
        if index == 1:
            reconnected.set()
        return pairs[index][0], 0.1, 0.2

    session = PeerSession("peer", 10, connect, receive, message)
    try:
        assert session.ready.wait(1)

        def broken(*_):
            raise ConnectionError("lost socket")

        with pytest.raises(ConnectionError):
            session.submit(broken).result(timeout=1)
        assert reconnected.wait(3)
        assert session.submit(lambda sock, _: id(sock)).result(timeout=1) == id(
            pairs[1][0]
        )
        assert pairs[0][0].fileno() == -1
    finally:
        session.close()
        session.thread.join(1)
        for _, remote in pairs:
            remote.close()


def test_cancelled_queued_job_never_runs_after_connection_arrives():
    left, right = socket.socketpair()
    connecting, release = threading.Event(), threading.Event()
    called = []

    def connect(*_):
        connecting.set()
        assert release.wait(2)
        return left, 0.1, 0.2

    session = PeerSession("peer", 10, connect, receive, message)
    try:
        assert connecting.wait(1)
        future = session.submit(lambda *_: called.append(True))
        assert future.cancel()
        processed = threading.Event()
        original = future.set_running_or_notify_cancel

        def consume_cancelled():
            result = original()
            processed.set()
            return result

        future.set_running_or_notify_cancel = consume_cancelled
        release.set()
        assert session.ready.wait(1)
        assert processed.wait(1)
        session.submit(lambda *_: None).result(timeout=1)
        assert called == []
    finally:
        release.set()
        session.close()
        session.thread.join(1)
        right.close()


def test_failed_handshake_fails_waiting_job():
    connecting, release = threading.Event(), threading.Event()

    def connect(*_):
        connecting.set()
        assert release.wait(2)
        raise ConnectionError("handshake failed")

    session = PeerSession("peer", 10, connect, receive, message)
    try:
        assert connecting.wait(1)
        future = session.submit(lambda *_: pytest.fail("must not run"))
        release.set()
        with pytest.raises(ConnectionError, match="handshake failed"):
            future.result(timeout=1)
    finally:
        release.set()
        session.close()
        session.thread.join(1)


def test_two_block_relays_keep_the_same_connection(monkeypatch):
    left, right = socket.socketpair()
    connections = []

    def connect(*_):
        connections.append(left)
        return left, 0.01, 0.02

    monkeypatch.setattr(
        relay, "select", SimpleNamespace(select=lambda *_: ([], [], []))
    )
    monkeypatch.setattr(relay, "relay_margins", lambda _: (0.0,))
    block = bytes.fromhex(
        (Path(__file__).parent / "fixtures/synthetic_miner_block.hex").read_text()
    )
    pool = WarmPeers(connect, receive, message)
    try:
        pool.warm(["peer"], 10)
        assert pool.sessions["peer"].ready.wait(1)
        for _ in range(2):
            assert relay.relay_peer("peer", 10, block, None, time.time() - 1, pool)
            right.settimeout(1)
            assert receive(right)[0] == "headers"
            assert receive(right) == ("block", block)
            assert receive(right)[0] == "getheaders"
        assert len(connections) == 1
    finally:
        pool.close()
        pool.sessions["peer"].thread.join(1)
        right.close()
