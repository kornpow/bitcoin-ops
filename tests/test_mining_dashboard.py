import json

import pytest

import mining_dashboard as desk


@pytest.mark.parametrize(
    "age,tip,address,visible",
    [
        (0, "tip", "wallet", True),
        (151, "tip", "wallet", False),
        (0, "fork", "wallet", False),
        (0, "tip", "other", False),
    ],
)
def test_display_requires_current_wallet_report(
    monkeypatch, tmp_path, age, tip, address, visible
):
    monkeypatch.setattr(desk, "LOG", tmp_path)
    monkeypatch.setattr(desk.time, "time", lambda: 500)
    info = dict(
        chain="testnet4",
        bestblockhash="tip",
        blocks=10,
        headers=10,
        initialblockdownload=False,
    )
    monkeypatch.setattr(
        desk,
        "rpc",
        lambda method: {
            "getblockchaininfo": info,
            "getchaintips": [dict(status="valid-fork", height=10)],
            "getbestblockhash": "tip",
            "getpeerinfo": [],
        }[method],
    )
    (tmp_path / "node-wins.json").write_text(
        json.dumps(
            dict(tip_hash=tip, checked_at=500 - age, blocks=[dict(address=address)])
        )
    )
    data = desk.snapshot("wallet")
    assert bool(data["blocks"]) == visible
    assert data["forks"] == 1
