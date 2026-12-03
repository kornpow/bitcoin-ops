"""Tests for the Electrum JSON-RPC client (no real network needed)."""

import json
from unittest import mock

import pytest

from bitcoin_ops.electrum import ElectrumClient
from bitcoin_ops.errors import BitcoinOpsError

TXID = "ab" * 32


class FakeSocket:
    """Fake connected socket that replies with a canned JSON-RPC line."""

    def __init__(self, response: dict, record: list):
        self.response = response
        self.record = record
        self.sent = b""

    def sendall(self, data):
        self.sent += data
        self.record.append(json.loads(data.decode()))

    def recv(self, _size):
        if self.response is None:
            return b""
        payload, self.response = self.response, None
        return (json.dumps(payload) + "\n").encode()

    def close(self):
        pass


def make_client(response: dict) -> tuple[ElectrumClient, FakeSocket]:
    """ElectrumClient whose connections return the canned response."""
    client = ElectrumClient("127.0.0.1", 50001)
    fake = FakeSocket(response, [])
    patcher = mock.patch.object(client, "_connect", return_value=fake)
    patcher.start()
    return client, fake


class TestParseUrl:
    def test_host_and_port(self):
        client = ElectrumClient.parse_url("192.168.1.50:50001")
        assert (client.host, client.port) == ("192.168.1.50", 50001)

    def test_default_port(self):
        client = ElectrumClient.parse_url("electrum.example.org")
        assert (client.host, client.port) == ("electrum.example.org", 50001)

    def test_ipv6_brackets(self):
        client = ElectrumClient.parse_url("[::1]:51001")
        assert (client.host, client.port) == ("::1", 51001)

    def test_invalid_port_raises(self):
        with pytest.raises(BitcoinOpsError, match="Invalid Electrum server"):
            ElectrumClient.parse_url("host:notaport")


class TestBroadcast:
    def test_broadcast_returns_txid(self):
        client, fake = make_client({"jsonrpc": "2.0", "id": 1, "result": TXID})
        assert client.broadcast("deadbeef") == TXID
        assert fake.record[0]["method"] == "blockchain.transaction.broadcast"
        assert fake.record[0]["params"] == ["deadbeef"]

    def test_error_result_string_raises(self):
        client, _ = make_client(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "result": "the transaction was rejected by network rules",
            }
        )
        with pytest.raises(BitcoinOpsError, match="rejected by network rules"):
            client.broadcast("deadbeef")

    def test_jsonrpc_error_raises(self):
        client, _ = make_client(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "error": {"code": -26, "message": "insufficient fee"},
            }
        )
        with pytest.raises(BitcoinOpsError, match="insufficient fee"):
            client.broadcast("deadbeef")

    def test_connection_refused_raises(self):
        client = ElectrumClient("127.0.0.1", 1, timeout=0.1)
        with pytest.raises(BitcoinOpsError, match="Could not connect"):
            client.broadcast("deadbeef")

    def test_empty_response_raises(self):
        client, _ = make_client({"jsonrpc": "2.0", "id": 1, "result": ""})
        with (
            mock.patch.object(
                ElectrumClient,
                "_read_line",
                side_effect=BitcoinOpsError("Empty response"),
            ),
            pytest.raises(BitcoinOpsError, match="Empty response"),
        ):
            client.call("server.version", [])


class TestServerInfo:
    def test_server_info_combines_version_and_height(self):
        responses = iter(
            [
                {"jsonrpc": "2.0", "id": 1, "result": ["Fulcrum 2.1.4", "1.4"]},
                {"jsonrpc": "2.0", "id": 2, "result": {"height": 978582, "hex": "00"}},
            ]
        )

        def fake_call(self, method, params):
            return next(responses).get("result")

        with mock.patch.object(ElectrumClient, "call", fake_call):
            info = ElectrumClient("h", 50001).server_info()
        assert info["version"] == ["Fulcrum 2.1.4", "1.4"]
        assert info["height"] == 978582
