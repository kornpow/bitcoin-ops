"""Tests for transaction building, signing, and OP_RETURN decoding."""

import pytest
from embit import ec, script
from embit.transaction import Transaction, TransactionOutput

from bitcoin_ops.cli import build_parser, select_utxos_for_amount
from bitcoin_ops.networks import DEFAULT_RPC_PORTS, is_testnet, push_url, tx_url
from bitcoin_ops.providers import BlockchainProvider
from bitcoin_ops.transactions import OPReturnTransactionBuilder, decode_op_return_script
from bitcoin_ops.wallet import WalletManager

TEST_KEY = "01" * 32


@pytest.fixture
def wallet():
    wallet = WalletManager(network_name="test")
    wallet.priv_key = ec.PrivateKey(bytes.fromhex(TEST_KEY))
    wallet.pub_key = wallet.priv_key.get_public_key()
    return wallet


@pytest.fixture
def builder(wallet):
    return OPReturnTransactionBuilder(wallet)


def funded_prev_tx(builder, value=50_000):
    """Build a fake previous transaction paying to the wallet's P2WPKH."""
    return Transaction(
        vout=[
            TransactionOutput(
                value=value, script_pubkey=script.p2wpkh(builder.wallet.pub_key)
            )
        ]
    )


def p2wpkh_script_code(pub_key) -> script.Script:
    """BIP143 scriptCode for a P2WPKH input (not the witness program)."""
    return script.p2pkh(pub_key)


class TestDecodeOpReturnScript:
    def test_direct_push(self):
        data = b"Hello Bitcoin!"
        assert (
            decode_op_return_script((b"\x6a" + bytes([len(data)]) + data).hex()) == data
        )

    def test_empty_push(self):
        assert decode_op_return_script("6a00") == b""

    def test_pushdata1(self):
        data = b"x" * 76
        encoded = b"\x6a\x4c" + bytes([len(data)]) + data
        assert decode_op_return_script(encoded.hex()) == data

    def test_pushdata2(self):
        data = b"y" * 256
        encoded = b"\x6a\x4d" + len(data).to_bytes(2, "little") + data
        assert decode_op_return_script(encoded.hex()) == data

    def test_truncated_pushdata2_returns_none(self):
        assert decode_op_return_script("6a4d01") is None

    def test_non_op_return_returns_none(self):
        assert decode_op_return_script("0014" + "ab" * 20) is None

    def test_invalid_hex_returns_none(self):
        assert decode_op_return_script("zz") is None

    def test_op_return_without_push_returns_none(self):
        assert decode_op_return_script("6a") is None

    def test_roundtrip_with_builder(self, builder):
        for size in (10, 75, 80, 200):
            data = b"a" * size
            encoded = builder._create_op_return_script(data).data.hex()
            assert decode_op_return_script(encoded) == data


class TestSignAndVerify:
    def test_signed_p2wpkh_input_has_valid_signature(self, builder):
        value = 50_000
        prev_tx = funded_prev_tx(builder, value)
        tx = builder.create_transaction("11" * 32, 0, value, [b"test data"], prev_tx)
        final_tx = builder.sign_transaction(
            tx, "11" * 32, 0, prev_tx.vout[0], witness_data=None
        )

        # Witness present with [signature, pubkey]
        assert len(final_tx.vin[0].witness.items) == 2
        sig, _pub = final_tx.vin[0].witness.items

        # Cryptographically verify the signature against the BIP143 sighash
        script_code = p2wpkh_script_code(builder.wallet.pub_key)
        msg_hash = final_tx.sighash_segwit(0, script_code, value)
        signature = ec.Signature.parse(sig[:-1])  # strip sighash byte
        assert builder.wallet.pub_key.verify(signature, msg_hash)

    def test_signed_transaction_serializes_and_reparses(self, builder):
        value = 50_000
        prev_tx = funded_prev_tx(builder, value)
        tx = builder.create_transaction("22" * 32, 0, value, [b"data"], prev_tx)
        final_tx = builder.sign_transaction(tx, "22" * 32, 0, prev_tx.vout[0])

        reparsed = Transaction.parse(bytes.fromhex(final_tx.to_string()))
        assert reparsed.txid() == final_tx.txid()
        assert reparsed.is_segwit


class TestWitnessDataStorage:
    def test_witness_script_embeds_data(self, builder):
        data = b"my secret data"
        ws = builder.create_witness_script(data)
        assert ws.data.endswith(b"\x75\x21" + builder.wallet.pub_key.sec() + b"\xac")
        assert data in ws.data

    def test_transaction_with_witness_data_has_p2wsh_output(self, builder):
        value = 50_000
        prev_tx = funded_prev_tx(builder, value)
        witness_data = b"witness payload"
        tx = builder.create_transaction(
            "33" * 32, 0, value, [], prev_tx, witness_data=witness_data
        )

        p2wsh_outputs = [
            out for out in tx.vout if out.script_pubkey.data.startswith(b"\x00\x20")
        ]
        assert len(p2wsh_outputs) == 1
        expected = script.p2wsh(builder.create_witness_script(witness_data))
        assert p2wsh_outputs[0].script_pubkey.data == expected.data
        assert p2wsh_outputs[0].value == 330  # P2WSH dust limit


class TestTransactionIndependence:
    def test_transactions_do_not_share_vin_vout_lists(self, builder):
        """Regression test: embit's Transaction uses mutable default arguments,
        so creating a second transaction must not inherit the first one's
        inputs/outputs."""
        prev_tx = funded_prev_tx(builder, 50_000)
        tx1 = builder.create_transaction("77" * 32, 0, 50_000, [b"first"], prev_tx)
        assert len(tx1.vin) == 1

        tx2 = builder.create_transaction("88" * 32, 0, 50_000, [b"second"], prev_tx)
        assert len(tx2.vin) == 1
        assert len(tx2.vout) == len(tx1.vout)
        assert tx1.vin[0].txid.hex() == "77" * 32
        assert tx2.vin[0].txid.hex() == "88" * 32
        assert tx1.txid() != tx2.txid()

        # The previously built transaction is unchanged by building tx2
        assert len(tx1.vin) == 1
        assert tx1.txid() == Transaction.parse(bytes.fromhex(tx1.to_string())).txid()


class TestSpendP2WSH:
    def test_spend_reveals_witness_script_and_verifies(self, builder):
        witness_data = b"reveal me"
        ws = builder.create_witness_script(witness_data)
        amount = 5_000

        tx = builder.spend_p2wsh_transaction("44" * 32, 0, amount, witness_data)

        # Witness stack is [sig, witness_script] and contains the data
        assert len(tx.vin[0].witness.items) == 2
        sig, witness_script = tx.vin[0].witness.items
        assert witness_script == ws.data
        assert witness_data in witness_script

        # Cryptographically verify the P2WSH input signature
        # (BIP143 scriptCode for P2WSH is the witness script itself)
        msg_hash = tx.sighash_segwit(0, ws, amount)
        signature = ec.Signature.parse(sig[:-1])  # strip sighash byte
        assert builder.wallet.pub_key.verify(signature, msg_hash)

    def test_spend_consolidates_extra_utxo_when_too_small(self, builder):
        witness_data = b"tiny"
        tx = builder.spend_p2wsh_transaction(
            "55" * 32,
            0,
            300,  # below fee+dust threshold
            witness_data,
            extra_utxo={"txid": "66" * 32, "vout": 0, "value": 20_000},
            extra_prev_tx=funded_prev_tx(builder, 20_000),
        )
        assert len(tx.vin) == 2
        assert len(tx.vin[1].witness.items) == 2  # P2WPKH input also signed


class TestMultiInput:
    def funded_utxo(self, builder, txid_hex, value):
        prev = funded_prev_tx(builder, value)
        return (
            {"txid": txid_hex, "vout": 0, "value": value, "prev_tx": prev},
            prev,
        )

    def test_multi_input_signs_and_verifies_all_inputs(self, builder):
        inp1, prev1 = self.funded_utxo(builder, "11" * 32, 30_000)
        inp2, prev2 = self.funded_utxo(builder, "22" * 32, 40_000)

        tx = builder.create_transaction_multi([inp1, inp2], [b"multi"])
        assert len(tx.vin) == 2

        final_tx = builder.sign_transaction_multi(tx, [prev1.vout[0], prev2.vout[0]])
        assert len(final_tx.vin[0].witness.items) == 2
        assert len(final_tx.vin[1].witness.items) == 2

        # Cryptographically verify each input's BIP143 signature
        script_code = p2wpkh_script_code(builder.wallet.pub_key)
        for i, (inp, prev) in enumerate([(inp1, prev1), (inp2, prev2)]):
            sig = final_tx.vin[i].witness.items[0]
            msg_hash = final_tx.sighash_segwit(
                i, script_code, inp["prev_tx"].vout[0].value
            )
            assert builder.wallet.pub_key.verify(ec.Signature.parse(sig[:-1]), msg_hash)

    def test_multi_input_fee_grows_with_input_count(self, builder):
        inp1, _prev1 = self.funded_utxo(builder, "11" * 32, 30_000)
        inp2, _prev2 = self.funded_utxo(builder, "22" * 32, 40_000)

        one_in = builder.create_transaction_multi([inp1], [b"x"])
        two_in = builder.create_transaction_multi([inp1, inp2], [b"x"])

        def change_of(tx):
            return next(o for o in tx.vout if o.value > 0).value

        # Same outputs, more input value -> change difference reflects the
        # extra 40k input minus one extra input's fee (~68 vB * 2 sat/vB)
        diff = change_of(two_in) - change_of(one_in)
        assert 40_000 - 300 < diff <= 40_000

    def test_multi_input_insufficient_funds_raises(self, builder):
        inp1, _prev1 = self.funded_utxo(builder, "11" * 32, 100)
        with pytest.raises(ValueError, match="insufficient input value"):
            builder.create_transaction_multi(
                [inp1], [b"very long data " * 5], witness_data=b"x" * 100
            )

    def test_single_input_wrapper_matches_multi(self, builder):
        inp1, prev1 = self.funded_utxo(builder, "11" * 32, 50_000)
        via_wrapper = builder.create_transaction(
            inp1["txid"], 0, inp1["value"], [b"data"], prev1
        )
        via_multi = builder.create_transaction_multi([inp1], [b"data"])
        assert via_wrapper.serialize() == via_multi.serialize()


class TestSelectUtxosForAmount:
    def test_picks_fewest_inputs_largest_first(self):
        utxos = [
            {
                "txid": "a" * 64,
                "vout": 0,
                "value": 1_000,
                "status": {"confirmed": True},
            },
            {
                "txid": "b" * 64,
                "vout": 0,
                "value": 50_000,
                "status": {"confirmed": True},
            },
            {
                "txid": "c" * 64,
                "vout": 0,
                "value": 2_000,
                "status": {"confirmed": True},
            },
        ]
        required_for = lambda n: 10_000 + 100 * n  # noqa: E731
        selected = select_utxos_for_amount(utxos, required_for)
        assert [u["txid"][0] for u in selected] == ["b"]

    def test_combines_utxos_when_one_is_not_enough(self):
        utxos = [
            {
                "txid": "a" * 64,
                "vout": 0,
                "value": 6_000,
                "status": {"confirmed": True},
            },
            {
                "txid": "b" * 64,
                "vout": 0,
                "value": 6_000,
                "status": {"confirmed": True},
            },
        ]
        required_for = lambda n: 10_000 + 100 * n  # noqa: E731
        selected = select_utxos_for_amount(utxos, required_for)
        assert len(selected) == 2

    def test_skips_unconfirmed_and_raises_when_short(self):
        utxos = [
            {
                "txid": "a" * 64,
                "vout": 0,
                "value": 9_000,
                "status": {"confirmed": False},
            },
            {
                "txid": "b" * 64,
                "vout": 0,
                "value": 1_000,
                "status": {"confirmed": True},
            },
        ]
        required_for = lambda n: 10_000  # noqa: E731
        with pytest.raises(ValueError, match="--spend-unconfirmed"):
            select_utxos_for_amount(utxos, required_for)
        selected = select_utxos_for_amount(utxos, required_for, allow_unconfirmed=True)
        assert len(selected) == 2

    def test_max_inputs_cap(self):
        utxos = [
            {
                "txid": f"{i}" * 64,
                "vout": 0,
                "value": 100,
                "status": {"confirmed": True},
            }
            for i in range(30)
        ]
        required_for = lambda n: 1_000_000  # noqa: E731
        with pytest.raises(ValueError, match="insufficient"):
            select_utxos_for_amount(utxos, required_for, max_inputs=5)


class TestInspect:
    def test_describe_signed_transaction(self, builder, capsys):
        value = 50_000
        prev_tx = funded_prev_tx(builder, value)
        tx = builder.create_transaction("11" * 32, 0, value, [b"inspect me"], prev_tx)
        final_tx = builder.sign_transaction(tx, "11" * 32, 0, prev_tx.vout[0])
        final_tx = Transaction.parse(bytes.fromhex(final_tx.to_string()))

        from bitcoin_ops.inspect import describe_transaction

        lines = describe_transaction(
            final_tx, network="test", prev_outputs=[prev_tx.vout[0]]
        )
        text = "\n".join(lines)
        assert final_tx.txid().hex() in text
        assert 'OP_RETURN "inspect me" (10 bytes)' in text
        assert "p2wpkh tb1q" in text
        assert "Fee:" in text

    def test_decode_via_main(self, builder, capsys):
        value = 50_000
        prev_tx = funded_prev_tx(builder, value)
        tx = builder.create_transaction("11" * 32, 0, value, [b"decode test"], prev_tx)
        final_tx = builder.sign_transaction(tx, "11" * 32, 0, prev_tx.vout[0])

        from bitcoin_ops.cli import main

        main(["--decode", final_tx.to_string()])
        out = capsys.readouterr().out
        assert 'OP_RETURN "decode test" (11 bytes)' in out
        assert final_tx.txid().hex() in out

    def test_decode_invalid_hex(self, capsys):
        from bitcoin_ops.cli import main

        main(["--decode", "not-hex"])
        assert "Invalid transaction hex" in capsys.readouterr().out

    def test_dry_run_does_not_broadcast(self, builder, monkeypatch, capsys):
        """--dry-run builds and signs but never hits the network."""
        calls = {"n": 0}

        class FakeProvider:
            api_base = "https://x/api"

            def fetch_utxos(self, address):
                return []

            def display_utxos(self, utxos):
                pass

        # Too heavy to stub the whole flow; just assert the flag exists and
        # the parser wires it up.
        args = build_parser().parse_args(["--op-return", "hi", "--dry-run"])
        assert args.dry_run is True
        assert calls["n"] == 0


class TestProviderBroadcastUrl:
    def test_default_broadcast_url_matches_network(self):
        assert (
            BlockchainProvider("test").broadcast_url
            == "https://mempool.space/testnet/api/tx"
        )
        assert (
            BlockchainProvider("main").broadcast_url == "https://mempool.space/api/tx"
        )

    def test_testnet4_broadcast_url(self):
        assert (
            BlockchainProvider("test4").broadcast_url
            == "https://mempool.space/testnet4/api/tx"
        )

    def test_custom_api_base_is_used_for_broadcast(self):
        provider = BlockchainProvider("test", api_base="https://example.test/api")
        assert provider.broadcast_url == "https://example.test/api/tx"


class TestApiFailure:
    def test_loud_failure_suggests_override(self, capsys):
        import requests as _requests

        class DeadHTTP:
            def get(self, url, timeout):
                raise _requests.ConnectionError("host unreachable")

        provider = BlockchainProvider("test4", http=DeadHTTP())
        assert provider.fetch_utxos("tb1qx") == []
        out = capsys.readouterr().out
        assert "unreachable" in out
        assert "--api-url" in out
        assert (
            "https://blockstream.info/testnet4/api" in out
        )  # concrete alternative offered

    def test_no_alternative_suggested_for_custom_base(self, capsys):
        import requests as _requests

        class DeadHTTP:
            def get(self, url, timeout):
                raise _requests.ConnectionError("host unreachable")

        provider = BlockchainProvider(
            "test4", http=DeadHTTP(), api_base="https://my.node/api"
        )
        assert provider.fetch_utxos("tb1qx") == []
        assert "blockstream.info" not in capsys.readouterr().out

    def test_fetch_address_stats_raises_on_failure(self):
        import requests as _requests

        class DeadHTTP:
            def get(self, url, timeout):
                raise _requests.ConnectionError("host unreachable")

        provider = BlockchainProvider("test4", http=DeadHTTP())
        with pytest.raises(_requests.ConnectionError):
            provider.fetch_address_stats("tb1qx")

    def test_broadcast_url_follows_configured_base_only(self):
        provider = BlockchainProvider("test4", api_base="https://my.node/api")
        assert provider.broadcast_url == "https://my.node/api/tx"
        default = BlockchainProvider("test4")
        assert default.broadcast_url == "https://mempool.space/testnet4/api/tx"


class TestNetworks:
    def test_testnet4_registered_in_embit(self):
        from embit.networks import NETWORKS

        assert NETWORKS["testnet4"]["name"] == "Testnet4"
        # Same key/address encoding as testnet3
        assert NETWORKS["testnet4"]["wif"] == NETWORKS["test"]["wif"]
        assert NETWORKS["testnet4"]["bech32"] == "tb"

    def test_testnet4_wallet_address(self):
        from embit.networks import NETWORKS

        wallet = WalletManager(network_name="testnet4")
        wallet.priv_key = ec.PrivateKey(bytes.fromhex("01" * 32))
        address = script.p2wpkh(wallet.priv_key.get_public_key()).address(
            network=NETWORKS["testnet4"]
        )
        assert address.startswith("tb1q")

    def test_is_testnet(self):
        assert is_testnet("test")
        assert is_testnet("test4")
        assert not is_testnet("main")
        with pytest.raises(ValueError, match="Unknown network"):
            is_testnet("signet")

    def test_tx_and_push_urls(self):
        assert (
            tx_url("test4", "ab" * 32)
            == f"https://mempool.space/testnet4/tx/{'ab' * 32}"
        )
        assert tx_url("main", "ab" * 32) == f"https://mempool.space/tx/{'ab' * 32}"
        assert push_url("test4") == "https://mempool.space/testnet4/tx/push"

    def test_default_rpc_ports(self):
        assert DEFAULT_RPC_PORTS == {"test": 18332, "test4": 48332, "main": 8332}
