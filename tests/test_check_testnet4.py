import pytest

import check_testnet4 as check


@pytest.mark.parametrize(
    "matches,missing,other,status",
    [
        (6, 2, 0, "corroborated"),
        (7, 0, 0, "inconclusive"),
        (0, 0, 0, "inconclusive"),
        (11, 5, 0, "inconclusive"),
        (15, 0, 1, "conflict"),
    ],
)
def test_evidence(matches, missing, other, status):
    result = check.summarize(
        "tip", ["tip"] * matches + [None] * missing + ["fork"] * other
    )
    assert result["status"] == status
    assert result["inconclusive"] == missing
    assert result["other_hashes"].get("fork", 0) == other


def test_changed_tip(monkeypatch):
    monkeypatch.setattr(
        check, "audit", lambda _: dict(tip_height=10, tip_hash="tip", blocks=[])
    )
    monkeypatch.setattr(check, "sample_peers", lambda: [])
    monkeypatch.setattr(check, "rpc", lambda *_: "different")
    with pytest.raises(RuntimeError, match="Tip changed"):
        check.check("wallet")
