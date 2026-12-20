import pytest

import peer_fork_choice as fork


@pytest.mark.parametrize(
    "support,work,changed,switch",
    [
        (12, "ff", False, True),
        (11, "ff", False, True),
        (9, "ff", False, True),
        (8, "ff", False, False),
        (16, "fe", False, False),
        (16, "ff", True, False),
    ],
)
def test_tie(monkeypatch, support, work, changed, switch):
    raw = bytes(81)
    block = fork.sha256d(raw[:80])[::-1].hex()
    calls = []
    info = dict(
        chain="testnet4",
        initialblockdownload=False,
        blocks=10,
        headers=10,
        chainwork="ff",
        bestblockhash="local",
    )

    def rpc(method, *args):
        calls.append(method)
        if method == "getblockchaininfo" and changed and calls.count(method) == 3:
            return dict(info, bestblockhash="new")
        return dict(
            getblockchaininfo=info,
            getchaintips=[
                dict(status="valid-headers", height=10, branchlen=1, hash=block)
            ],
            getblockheader=dict(
                height=10, hash=block, chainwork=work, previousblockhash="00" * 32
            ),
            getblock=raw.hex(),
            getblockhash="00" * 32,
            preciousblock=None,
            getbestblockhash=block,
        )[method]

    monkeypatch.setattr(fork, "rpc", rpc)
    monkeypatch.setattr(fork, "sample_peers", lambda: list(range(16)))
    monkeypatch.setattr(
        fork, "active_child", lambda i, *_: block if i < support else None
    )
    first = fork.poll()
    assert "preciousblock" not in calls
    fork.poll(first)
    assert ("preciousblock" in calls) == switch
