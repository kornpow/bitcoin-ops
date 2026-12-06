"""Ensure a valid header cannot claim an unrelated coinbase payout."""

import hashlib
from pathlib import Path

from embit import ec, networks, script

from verify_testnet4_wins import inspect_candidate

ADDRESS = "tb1q0xcqpzrky6eff2g52qdye53xkk9jxkvraulyla"
FIXTURE = Path(__file__).parent / "fixtures/synthetic_miner_block.hex"


def candidate_file(tmp_path, raw):
    block_hash = hashlib.sha256(hashlib.sha256(raw[:80]).digest()).digest()[::-1].hex()
    path = tmp_path / f"{block_hash}.hex"
    path.write_text(raw.hex())
    return path


def test_owned_coinbase_and_proof(tmp_path):
    raw = bytes.fromhex(FIXTURE.read_text())
    proof = inspect_candidate(candidate_file(tmp_path, raw), ADDRESS)
    assert proof["height"] == 12345
    assert proof["subsidy_sats"] == 5_000_000_000


def test_modified_coinbase_cannot_claim_valid_header(tmp_path):
    raw = bytearray.fromhex(FIXTURE.read_text())
    raw[-5] ^= 1
    assert inspect_candidate(candidate_file(tmp_path, bytes(raw)), ADDRESS) is None


def test_other_wallet_is_not_our_win(tmp_path):
    raw = bytes.fromhex(FIXTURE.read_text())
    other = script.p2wpkh(ec.PrivateKey(bytes([2]) * 32).get_public_key()).address(
        networks.NETWORKS["test"]
    )
    assert inspect_candidate(candidate_file(tmp_path, raw), other) is None
