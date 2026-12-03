"""Human-readable transaction inspection."""

from embit.networks import NETWORKS
from embit.transaction import Transaction, TransactionOutput

from .networks import is_testnet
from .transactions import decode_op_return_script


def describe_script(script_pubkey, network: str = "test") -> str:
    """One-line description of a scriptPubKey (type, address or payload)."""
    data = script_pubkey.data
    # embit's script_type() returns None for OP_RETURN; detect it directly
    if data[:1] == b"\x6a":
        payload = decode_op_return_script(data.hex())
        if payload is None:
            return f"OP_RETURN (unparseable) {data.hex()}"
        try:
            text = payload.decode("utf-8")
            rendered = f'"{text}"'
        except UnicodeDecodeError:
            rendered = payload.hex()
        return f"OP_RETURN {rendered} ({len(payload)} bytes)"

    script_type = script_pubkey.script_type() or "unknown"
    try:
        network_info = NETWORKS["testnet4" if network == "test4" else network]
        address = script_pubkey.address(network=network_info)
    except (KeyError, ValueError):
        address = None
    if address:
        return f"{script_type} {address}"
    return f"{script_type} {data.hex()}"


def describe_transaction(
    tx: Transaction,
    network: str = "test",
    prev_outputs: list[TransactionOutput] | None = None,
) -> list[str]:
    """Return human-readable lines describing a transaction.

    When prev_outputs (one per input) are supplied, the fee is included.
    """
    lines = [
        f"TXID:     {tx.txid().hex()}",
        f"Version:  {tx.version}    Locktime: {tx.locktime}",
        f"Network:  {'testnet' if is_testnet(network) else 'mainnet'}"
        + (" (testnet4)" if network == "test4" else ""),
        f"Inputs:   {len(tx.vin)}",
    ]
    for i, vin in enumerate(tx.vin):
        lines.append(f"  [{i}] {vin.txid.hex()}:{vin.vout}")
        if prev_outputs and i < len(prev_outputs):
            lines.append(
                f"      value: {prev_outputs[i].value} sats, "
                f"script: {describe_script(prev_outputs[i].script_pubkey, network)}"
            )

    lines.append(f"Outputs:  {len(tx.vout)}")
    total_out = 0
    for i, out in enumerate(tx.vout):
        total_out += out.value
        lines.append(
            f"  [{i}] {out.value} sats -> {describe_script(out.script_pubkey, network)}"
        )

    if prev_outputs:
        total_in = sum(out.value for out in prev_outputs)
        lines.append(
            f"Fee:      {total_in - total_out} sats (in {total_in} / out {total_out})"
        )

    return lines
