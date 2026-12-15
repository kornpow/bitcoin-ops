"""Public API preference must never select a lower-work branch."""

import hashlib
from pathlib import Path

import pytest

import follow_testnet4 as follow


@pytest.mark.parametrize("branch_work,selected", [(1, False), (2, True), (3, True)])
def test_chainwork_preference_guard(tmp_path, monkeypatch, branch_work, selected):
    raw = bytes.fromhex(
        (Path(__file__).parent / "fixtures/synthetic_miner_block.hex").read_text()
    )
    block_hash = hashlib.sha256(hashlib.sha256(raw[:80]).digest()).digest()[::-1].hex()
    parent = raw[4:36][::-1].hex()
    tip = {"height": 12345, "id": block_hash, "previousblockhash": parent}
    (tmp_path / "logs").mkdir()
    monkeypatch.setattr(follow, "ROOT", tmp_path)
    calls = []

    def rpc(method, *params, stdin=None):
        calls.append((method, params))
        if method == "getblockhash":
            return parent if params[0] == 12344 else "local-tip"
        if method == "getblockheader":
            return {"chainwork": f"{branch_work:02x}"}
        if method == "getblockchaininfo":
            return {"chainwork": "02"}
        return None

    def api(path, raw=False):
        if raw:
            return bytes.fromhex(
                (
                    Path(__file__).parent / "fixtures/synthetic_miner_block.hex"
                ).read_text()
            )
        return {"height": 12344, "id": parent}

    monkeypatch.setattr(follow, "rpc", rpc)
    monkeypatch.setattr(follow, "api", api)
    follow.align({"blocks": 12345}, tip)
    assert any(method == "preciousblock" for method, _ in calls) is selected


@pytest.mark.parametrize(
    "selections,expected",
    [
        (["ours", "ours", "other"], True),
        (["ours", "other", "other"], False),
        (["ours"], False),
    ],
)
def test_peer_majority_preserves_mined_branch(
    tmp_path, monkeypatch, selections, expected
):
    block_hash = "a" * 64
    other = "b" * 64
    monkeypatch.setattr(
        follow,
        "observations",
        lambda _: {
            "checked_at": follow.time.time(),
            "observations": {
                f"192.0.2.{i}:48333": block_hash if selection == "ours" else other
                for i, selection in enumerate(selections)
            },
        },
    )
    assert follow.peer_supported(block_hash) is expected


def test_repeated_single_peer_is_not_a_majority(tmp_path, monkeypatch):
    block_hash = "a" * 64
    monkeypatch.setattr(
        follow,
        "observations",
        lambda _: {
            "checked_at": follow.time.time(),
            "observations": {"192.0.2.1:48333": block_hash},
        },
    )
    assert not follow.peer_supported(block_hash)


def test_largest_supported_branch_survives_split_votes(tmp_path, monkeypatch):
    block_hash = "a" * 64
    selections = (
        [block_hash] * 15
        + ["b" * 64] * 7
        + ["c" * 64] * 4
        + ["d" * 64] * 3
        + ["e" * 64]
    )
    monkeypatch.setattr(
        follow,
        "observations",
        lambda _: {
            "checked_at": follow.time.time(),
            "observations": {str(i): selected for i, selected in enumerate(selections)},
        },
    )
    assert follow.peer_supported(block_hash)


@pytest.mark.parametrize(
    "supported,expected", [({"shared"}, None), ({"local"}, "local")]
)
def test_shared_ancestor_support_does_not_protect_losing_child(
    tmp_path, monkeypatch, supported, expected
):
    (tmp_path / "logs").mkdir()
    for block_hash in ("shared", "local"):
        (tmp_path / "logs" / f"{block_hash}.hex").touch()
    monkeypatch.setattr(follow, "ROOT", tmp_path)
    monkeypatch.setattr(
        follow, "peer_supported", lambda block_hash: block_hash in supported
    )
    monkeypatch.setattr(follow, "rpc", lambda *args: {"previousblockhash": "shared"})
    monkeypatch.setattr(follow, "api", lambda *args: {"id": "shared"})
    assert (
        follow.supported_owned_ancestor(
            {"bestblockhash": "local"}, {"id": "public", "previousblockhash": "shared"}
        )
        == expected
    )


def test_rate_limit_cools_down_before_next_poll(monkeypatch):
    import urllib.error

    monkeypatch.setattr(
        follow, "rpc", lambda *_: {"chain": "testnet4", "initialblockdownload": False}
    )
    requests = []

    def limited(path):
        requests.append(path)
        from email.message import Message

        raise urllib.error.HTTPError(
            "https://example.test", 429, "limited", Message(), None
        )

    monkeypatch.setattr(follow, "api", limited)
    delays = []

    def cooldown(seconds):
        delays.append(seconds)
        if len(delays) == 2:
            raise KeyboardInterrupt

    monkeypatch.setattr(follow.time, "sleep", cooldown)
    with pytest.raises(KeyboardInterrupt):
        follow.main()
    assert requests == ["/blocks", "/blocks"]
    assert delays == [300, 600]


@pytest.mark.parametrize("age", [91, -1])
def test_stale_or_future_peer_votes_do_not_protect_branch(monkeypatch, age):
    block_hash = "a" * 64
    monkeypatch.setattr(
        follow,
        "observations",
        lambda _: {
            "checked_at": follow.time.time() - age,
            "observations": {str(i): block_hash for i in range(16)},
        },
    )
    assert not follow.peer_supported(block_hash)


@pytest.mark.parametrize("supporters,expected", [(5, False), (6, True)])
def test_missing_parent_responses_do_not_inflate_support(
    monkeypatch, supporters, expected
):
    block_hash = "a" * 64
    monkeypatch.setattr(
        follow,
        "observations",
        lambda _: {
            "checked_at": follow.time.time(),
            "attempted": 16,
            "observations": {str(i): block_hash for i in range(supporters)},
        },
    )
    assert follow.peer_supported(block_hash) is expected
