from unittest import mock

import pytest
from embit import ec, script
from embit.transaction import Transaction, TransactionOutput

from bitcoin_ops.providers import BlockchainProvider
from main import (
    BitcoinOpsError,
    OPReturnTransactionBuilder,
    UTXOManager,
    WalletManager,
    build_parser,
    confirm_mainnet_broadcast,
    positive_fee_rate,
    select_utxo,
)


class FakeHTTPSession:
    """Records requested URLs and returns canned JSON responses."""

    def __init__(self):
        self.requested_urls = []
        self.responses = {}
        self.fail_get = False

    def get(self, url, timeout):
        self.requested_urls.append(url)
        if self.fail_get:
            # fee_estimates catches RequestException/ValueError
            raise ValueError("network unavailable")
        session = self
        fees = session.responses.get("fees")

        class Response:
            def raise_for_status(self):
                return None

            def json(self):
                if "fees/recommended" in url and fees:
                    return fees
                return []

        return Response()


@pytest.fixture
def fake_http():
    return FakeHTTPSession()


@pytest.fixture
def builder():
    wallet = WalletManager(network_name="test")
    wallet.priv_key = ec.PrivateKey(bytes.fromhex("01" * 32))
    wallet.pub_key = wallet.priv_key.get_public_key()
    return OPReturnTransactionBuilder(wallet)


def test_positive_fee_rate_rejects_zero_and_negative_values():
    assert positive_fee_rate("0.5") == 0.5
    with pytest.raises(Exception, match="greater than zero"):
        positive_fee_rate("0")
    with pytest.raises(Exception, match="greater than zero"):
        positive_fee_rate("-1")


def test_parser_can_be_used_without_process_arguments():
    args = build_parser().parse_args(
        ["--network", "main", "--fee-rate", "3.5", "--op-return", "hello"]
    )
    assert args.network == "main"
    assert args.fee_rate == 3.5
    assert args.op_return == ["hello"]


def test_wallet_load_failure_raises_operational_error(tmp_path):
    wallet_file = tmp_path / "invalid.key"
    wallet_file.write_text("not-a-private-key")
    with pytest.raises(BitcoinOpsError, match="Error loading wallet"):
        WalletManager(str(wallet_file)).load_or_generate_key()


def test_utxo_manager_uses_injected_http_session():
    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return [{"txid": "00" * 32, "vout": 0, "value": 1_000}]

    class Session:
        def __init__(self):
            self.requested_url = ""

        def get(self, url, timeout):
            self.requested_url = url
            assert timeout == 10
            return Response()

    http = Session()
    manager = UTXOManager(http=http)
    assert manager.fetch_utxos("tb1qexample")[0]["value"] == 1_000
    assert http.requested_url.endswith("/address/tb1qexample/utxo")


def test_provider_accepts_configurable_api_endpoint():
    provider = BlockchainProvider(api_base="https://example.test/custom/")
    assert provider.api_base == "https://example.test/custom"


def test_select_utxo_defaults_to_largest_value():
    utxos = [{"value": 1_000}, {"value": 5_000}, {"value": 2_000}]
    assert select_utxo(utxos) == {"value": 5_000}
    assert select_utxo(utxos, 0) == {"value": 1_000}


def test_select_utxo_prefers_confirmed_over_larger_unconfirmed():
    utxos = [
        {"value": 9_000, "status": {"confirmed": False}},
        {"value": 5_000, "status": {"confirmed": True}},
    ]
    assert select_utxo(utxos) == {"value": 5_000, "status": {"confirmed": True}}


def test_select_utxo_unconfirmed_only_requires_opt_in():
    utxos = [{"value": 5_000, "status": {"confirmed": False}}]
    with pytest.raises(ValueError, match="--spend-unconfirmed"):
        select_utxo(utxos)
    assert select_utxo(utxos, allow_unconfirmed=True) == utxos[0]


def test_select_utxo_explicit_unconfirmed_index_requires_opt_in():
    utxos = [{"value": 5_000, "status": {"confirmed": False}}]
    with pytest.raises(ValueError, match="unconfirmed"):
        select_utxo(utxos, 0)
    assert select_utxo(utxos, 0, allow_unconfirmed=True) == utxos[0]


def test_select_utxo_treats_missing_status_as_confirmed():
    # Providers without status info (e.g. some RPC paths) stay spendable
    assert select_utxo([{"value": 1_000}]) == {"value": 1_000}


def test_select_utxo_rejects_negative_index():
    with pytest.raises(IndexError, match="between 0 and 0"):
        select_utxo([{"value": 1_000}], -1)


def test_fee_rate_value_accepts_auto_and_numbers():
    from bitcoin_ops.cli import fee_rate_value

    assert fee_rate_value("auto") == "auto"
    assert fee_rate_value("AUTO") == "auto"
    assert fee_rate_value("3.5") == 3.5
    with pytest.raises(Exception, match="greater than zero"):
        fee_rate_value("0")
    with pytest.raises(Exception, match="must be a number"):
        fee_rate_value("abc")


def test_provider_fee_estimates(fake_http):
    fake_http.responses["fees"] = {
        "fastestFee": 5,
        "halfHourFee": 3,
        "hourFee": 2,
        "economyFee": 1,
        "minimumFee": 1,
    }
    provider = BlockchainProvider("test", http=fake_http)
    estimates = provider.fee_estimates()
    assert estimates is not None
    assert estimates["halfHourFee"] == 3
    assert fake_http.requested_urls[-1].endswith("/v1/fees/recommended")


def test_provider_fee_estimates_returns_none_on_bad_payload(fake_http):
    fake_http.responses["fees"] = {"unexpected": True}
    assert BlockchainProvider("test", http=fake_http).fee_estimates() is None


def test_resolve_fee_rate_uses_provider_estimate(fake_http, capsys):
    from bitcoin_ops.cli import resolve_fee_rate

    fake_http.responses["fees"] = {"halfHourFee": 4, "hourFee": 2}
    assert resolve_fee_rate(BlockchainProvider("test", http=fake_http)) == 4.0
    assert "4.0 sat/vB" in capsys.readouterr().out


def test_resolve_fee_rate_falls_back_to_default(fake_http, capsys):
    from bitcoin_ops.cli import DEFAULT_FEE_RATE, resolve_fee_rate

    provider = BlockchainProvider("test", http=fake_http)
    fake_http.fail_get = True
    assert resolve_fee_rate(provider) == DEFAULT_FEE_RATE
    assert "falling back" in capsys.readouterr().out


def test_resolve_fee_rate_prefers_electrum(fake_http, capsys):
    from bitcoin_ops.cli import resolve_fee_rate

    class FakeElectrum:
        def estimate_fee(self, blocks):
            assert blocks == 6
            return 7.5

    assert (
        resolve_fee_rate(BlockchainProvider("test", http=fake_http), FakeElectrum())
        == 7.5
    )
    assert "Electrum" in capsys.readouterr().out


def test_electrum_estimate_fee_converts_btc_kb_to_sat_vb():
    from bitcoin_ops.electrum import ElectrumClient

    client = ElectrumClient("h", 50001)
    with mock.patch.object(client, "call", return_value=0.00012):
        assert client.estimate_fee() == 12.0
    with mock.patch.object(client, "call", return_value=0):
        assert client.estimate_fee() is None


def test_mainnet_broadcast_requires_exact_confirmation(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda _: "no")
    assert not confirm_mainnet_broadcast("main")
    monkeypatch.setattr("builtins.input", lambda _: "yes")
    assert confirm_mainnet_broadcast("main")
    assert confirm_mainnet_broadcast("test")
    assert confirm_mainnet_broadcast("main", assume_yes=True)


@pytest.mark.parametrize(
    ("size", "prefix"),
    [(0, "6a00"), (75, "6a4b"), (76, "6a4c4c"), (256, "6a4d0001")],
)
def test_op_return_uses_minimal_push_encoding(builder, size, prefix):
    assert builder._create_op_return_script(b"a" * size).data.hex().startswith(prefix)


def test_create_transaction_validates_previous_output(builder):
    previous = Transaction(
        vout=[TransactionOutput(value=10_000, script_pubkey=script.Script())]
    )
    with pytest.raises(ValueError, match="does not match"):
        builder.create_transaction("00" * 32, 0, 9_999, [], previous)
    with pytest.raises(IndexError, match="outside"):
        builder.create_transaction("00" * 32, 1, 10_000, [], previous)
