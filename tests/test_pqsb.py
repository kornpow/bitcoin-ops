"""Tests for deterministic PQSB vault derivation.

Requires a clone of EspressoSystems/PQSB (~/PQSB, or $PQSB_DIR) — the qsb2
package is imported from disk, never vendored.
"""

import json
import os

import pytest

from bitcoin_ops.errors import BitcoinOpsError

QSB2_DIR = os.path.join(
    os.path.expanduser(os.getenv("PQSB_DIR", "~/PQSB")),
    "pqai-btc-everything",
    "implementation-app",
)

pytestmark = pytest.mark.skipif(
    not os.path.isdir(QSB2_DIR), reason="EspressoSystems/PQSB clone not found"
)


@pytest.fixture(scope="module")
def qsb():
    from bitcoin_ops.pqsb import load_qsb2

    return load_qsb2(None)


@pytest.fixture
def seed():
    return bytes(range(32))


class TestDeterministicDerivation:
    def test_same_seed_same_vault(self, qsb, seed):
        from bitcoin_ops.pqsb import derive_vault

        a = derive_vault(qsb[0], seed, 0, 80, test_limits=False)
        b = derive_vault(qsb[0], seed, 0, 80, test_limits=False)
        assert a.s == b.s
        assert a.key == b.key
        assert a.script == b.script

    def test_different_index_different_vault(self, qsb, seed):
        from bitcoin_ops.pqsb import derive_vault

        a = derive_vault(qsb[0], seed, 0, 80, test_limits=False)
        b = derive_vault(qsb[0], seed, 1, 80, test_limits=False)
        assert a.s != b.s and a.key != b.key

    def test_different_seed_different_vault(self, qsb, seed):
        from bitcoin_ops.pqsb import derive_vault

        a = derive_vault(qsb[0], seed, 0, 80, test_limits=False)
        b = derive_vault(qsb[0], bytes(32), 0, 80, test_limits=False)
        assert a.s != b.s

    def test_derived_lock_passes_setup_checks(self, qsb, seed):
        """PinLock's constructor runs check_setup: window spacing, low-s, distinct commitments."""
        from bitcoin_ops.pqsb import derive_vault

        lock = derive_vault(qsb[0], seed, 7, 80, test_limits=False)  # constructed OK
        assert len(lock.s) == 79 and lock.k == 4

    def test_unknown_level_raises(self, qsb, seed):
        from bitcoin_ops.pqsb import derive_vault

        with pytest.raises(BitcoinOpsError, match="Unknown PQSB level"):
            derive_vault(qsb[0], seed, 0, 99, test_limits=False)


class TestDeterministicLockJson:
    def test_roundtrip_with_metadata(self, qsb, seed):
        from bitcoin_ops.pqsb import create_deterministic_lock, derive_vault

        p2wsh_pins, qsb_tx, _ = qsb
        lock_json, address = create_deterministic_lock(
            p2wsh_pins, qsb_tx, seed, 3, 80, False, "test4"
        )
        assert lock_json["derived"] is True
        assert lock_json["vault_index"] == 3
        assert address.startswith("tb1q")

        # from_json reconstructs the identical lock
        lock = p2wsh_pins.from_json(lock_json)
        assert lock.s == derive_vault(p2wsh_pins, seed, 3, 80, False).s

    def test_test_limits_rejected_on_mainnet(self, qsb, seed):
        from bitcoin_ops.pqsb import create_deterministic_lock

        with pytest.raises(BitcoinOpsError, match="not allowed on mainnet"):
            create_deterministic_lock(qsb[0], qsb[1], seed, 0, 80, True, "main")


class TestSeedFile:
    def test_creates_seed_with_tight_perms(self, tmp_path):
        from bitcoin_ops.pqsb import load_or_create_seed, seed_fingerprint

        path = str(tmp_path / "sub" / "seed")
        seed, created = load_or_create_seed(path)
        assert created
        assert os.stat(path).st_mode & 0o777 == 0o600
        again, created2 = load_or_create_seed(path)
        assert not created2 and again == seed
        assert seed_fingerprint(seed)

    def test_empty_seed_file_raises(self, tmp_path):
        from bitcoin_ops.pqsb import load_or_create_seed

        path = tmp_path / "seed"
        path.write_text("")
        with pytest.raises(BitcoinOpsError, match="empty"):
            load_or_create_seed(str(path))

    def test_nonhex_seed_file_used_as_bytes(self, tmp_path):
        from bitcoin_ops.pqsb import load_or_create_seed, seed_fingerprint

        path = tmp_path / "seed"
        path.write_text("not hex but a passphrase\n")
        seed, _ = load_or_create_seed(str(path))
        assert seed == b"not hex but a passphrase"
        assert seed_fingerprint(seed)


class TestNextVaultIndex:
    def test_scans_matching_fingerprint_only(self, qsb, seed, tmp_path):
        from bitcoin_ops.pqsb import (
            create_deterministic_lock,
            next_vault_index,
        )

        p2wsh_pins, qsb_tx, _ = qsb
        for idx in (0, 5):
            lock_json, _ = create_deterministic_lock(
                p2wsh_pins, qsb_tx, seed, idx, 80, False, "test"
            )
            (tmp_path / f"pqsb-vault-seed-{idx}.json").write_text(json.dumps(lock_json))
        # another seed's vault must not count
        other, _ = create_deterministic_lock(
            p2wsh_pins, qsb_tx, bytes(32), 9, 80, False, "test"
        )
        (tmp_path / "pqsb-vault-seed-9.json").write_text(json.dumps(other))

        assert next_vault_index(seed, str(tmp_path)) == 6
        assert next_vault_index(bytes(32), str(tmp_path)) == 10


class TestScanFailFast:
    def test_scan_fails_fast_on_first_lookup_failure(self, qsb, seed):
        from bitcoin_ops.pqsb import scan_seed_vaults

        p2wsh_pins, qsb_tx, _ = qsb

        def dead_fetch(address):
            raise ConnectionError("API down")

        with pytest.raises(BitcoinOpsError, match="Address lookup failed"):
            scan_seed_vaults(
                p2wsh_pins, qsb_tx, seed, "test4", 80, False, 20, dead_fetch
            )

    def test_scan_collects_address_stats(self, qsb, seed):
        from bitcoin_ops.pqsb import scan_seed_vaults

        p2wsh_pins, qsb_tx, _ = qsb
        seen = []

        def fake_fetch(address):
            seen.append(address)
            return {
                "chain_stats": {
                    "tx_count": 1,
                    "funded_txo_sum": 5000,
                    "spent_txo_sum": 5000,
                },
                "mempool_stats": {
                    "tx_count": 0,
                    "funded_txo_sum": 0,
                    "spent_txo_sum": 0,
                },
            }

        results = scan_seed_vaults(
            p2wsh_pins, qsb_tx, seed, "test4", 80, False, 3, fake_fetch
        )
        assert len(results) == 3
        assert len(seen) == 3
        assert all(r["stats"]["chain_stats"]["tx_count"] == 1 for r in results)
        assert len({r["address"] for r in results}) == 3  # distinct addresses


class TestDeterministicSpendOffline:
    def test_derived_vault_spend_solves_and_passes_model(self, qsb, seed):
        """Full offline loop: derive vault -> fund-style tx -> python solve -> model check."""
        from bitcoin_ops.pqsb import derive_vault

        p2wsh_pins, qsb_tx, model = qsb
        lock = derive_vault(p2wsh_pins, seed, 0, 80, test_limits=True)

        tx = qsb_tx.Tx(2, 0)
        tx.inputs.append(qsb_tx.Input("aa" * 32, 0))
        tx.outputs.append(
            (
                4670,
                qsb_tx.script_of_address(
                    qsb_tx.p2wsh_address("test", lock.script), "test"
                ),
            )
        )
        sol, tries = lock.search(tx, 5000)
        assert tries > 0
        tx.inputs[0].witness = lock.witness(tx, 5000, sol)
        good, why, _ = model.run(
            lock.script, tx.inputs[0].witness[:-1], tx, 0, 5000, legacy=False
        )
        assert good, why
