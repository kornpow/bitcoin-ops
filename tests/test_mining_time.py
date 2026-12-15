"""Relay scheduling must account for clock lag and propagation delay."""

import json

import pytest

import mining_time


@pytest.mark.parametrize("offset", [-0.12, 0.0, 0.12])
def test_packet_arrives_at_network_deadline(offset):
    deadline = 1_800_000_000
    rtt = 0.160
    send_at = mining_time.relay_send_time(deadline, rtt, offset=offset)
    peer_arrival = send_at + rtt / 2 + offset
    assert peer_arrival == pytest.approx(deadline, rel=0, abs=0.000001)


def test_expired_clock_sample_is_ignored(tmp_path, monkeypatch):
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs/ntp-offset.json").write_text(
        json.dumps({"checked_at": 100, "offset": 0.12})
    )
    monkeypatch.setattr(mining_time, "ROOT", tmp_path)
    monkeypatch.setattr(mining_time.time, "time", lambda: 2000)
    assert mining_time.relay_offset() == 0


def test_fresh_clock_sample_is_used(tmp_path, monkeypatch):
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs/ntp-offset.json").write_text(
        json.dumps({"checked_at": 1900, "offset": 0.12})
    )
    monkeypatch.setattr(mining_time, "ROOT", tmp_path)
    monkeypatch.setattr(mining_time.time, "time", lambda: 2000)
    assert mining_time.relay_offset() == 0.12
