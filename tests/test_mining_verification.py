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


def test_continuous_verification_keeps_running_after_target(tmp_path, monkeypatch):
    import json
    import sys

    import pytest

    import verify_testnet4_wins as verification

    logs = tmp_path / "logs"
    logs.mkdir()
    raw = bytes.fromhex(FIXTURE.read_text())
    path = candidate_file(logs, raw)
    (logs / "mined-blocks.jsonl").write_text(json.dumps({"hash": path.stem}) + "\n")
    monkeypatch.setattr(verification, "ROOT", tmp_path)
    monkeypatch.setattr(
        verification,
        "public_status",
        lambda _: {"in_best_chain": True, "height": 12345},
    )
    monkeypatch.setattr(
        sys, "argv", ["verify", ADDRESS, "--count", "1", "--continuous"]
    )

    class NextPoll(Exception):
        pass

    def next_poll(_):
        raise NextPoll

    monkeypatch.setattr(verification.time, "sleep", next_poll)
    with pytest.raises(NextPoll):
        verification.main()
    proof = json.loads((logs / "public-wins.json").read_text())
    assert proof["verified_public_wins"] == 1
    assert proof["target"] is None


def test_rate_limit_preserves_report_and_stops_requests(tmp_path, monkeypatch):
    import json
    import sys
    import urllib.error

    import pytest

    import verify_testnet4_wins as verification

    logs = tmp_path / "logs"
    logs.mkdir()
    path = candidate_file(logs, bytes.fromhex(FIXTURE.read_text()))
    (logs / "mined-blocks.jsonl").write_text(json.dumps({"hash": path.stem}) + "\n")
    report = logs / "public-wins.json"
    previous = '{"verified_public_wins": 7, "checked_at": 123}\n'
    report.write_text(previous)
    monkeypatch.setattr(verification, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["verify", ADDRESS, "--continuous"])
    requests = []

    def limited(block_hash):
        requests.append(block_hash)
        from email.message import Message

        raise urllib.error.HTTPError(
            "https://example.test", 429, "limited", Message(), None
        )

    monkeypatch.setattr(verification, "public_status", limited)

    class Cooldown(Exception):
        pass

    def cooldown(seconds):
        assert seconds == 300
        raise Cooldown

    monkeypatch.setattr(verification.time, "sleep", cooldown)
    with pytest.raises(Cooldown):
        verification.main()
    assert len(requests) == 1
    assert report.read_text() == previous
