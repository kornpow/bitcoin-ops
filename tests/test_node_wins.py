import json

import pytest

import verify_node_wins as audit


def setup_audit(tmp_path, monkeypatch, changed=False):
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "mined-blocks.jsonl").write_text('{"hash":"ours"}\n')
    (logs / "ours.hex").touch()
    monkeypatch.setattr(audit, "ROOT", tmp_path)
    monkeypatch.setattr(
        audit, "inspect_candidate", lambda *_: {"height": 10, "hash": "ours"}
    )

    def rpc(method, *args):
        return {
            "getblockchaininfo": {
                "chain": "testnet4",
                "initialblockdownload": False,
                "bestblockhash": "tip",
                "blocks": 12,
                "chainwork": "ff",
            },
            "getblockhash": "ours",
            "getblockheader": {"confirmations": 3},
            "getbestblockhash": "changed" if changed else "tip",
        }[method]

    monkeypatch.setattr(audit, "rpc", rpc)


def test_counts_active_chain_with_tip_provenance(tmp_path, monkeypatch):
    setup_audit(tmp_path, monkeypatch)
    report = audit.audit("wallet")
    assert report["active_chain_wins"] == 1
    assert report["tip_hash"] == "tip"
    assert report["blocks"][0]["confirmations"] == 3
    json.dumps(report)


def test_rejects_inconsistent_snapshot(tmp_path, monkeypatch):
    setup_audit(tmp_path, monkeypatch, changed=True)
    with pytest.raises(RuntimeError, match="Chain changed"):
        audit.audit("wallet")


def test_does_not_count_losing_fork(tmp_path, monkeypatch):
    setup_audit(tmp_path, monkeypatch)
    original = audit.rpc
    monkeypatch.setattr(
        audit,
        "rpc",
        lambda method, *args: (
            "competitor" if method == "getblockhash" else original(method, *args)
        ),
    )
    assert audit.audit("wallet")["active_chain_wins"] == 0


def test_shorter_reorg_skips_future_height(tmp_path, monkeypatch):
    setup_audit(tmp_path, monkeypatch)
    monkeypatch.setattr(audit, "inspect_candidate", lambda *_: {"height": 13})
    assert audit.audit("wallet")["active_chain_wins"] == 0
