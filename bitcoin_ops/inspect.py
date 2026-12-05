"""Human-readable transaction inspection."""

from embit.networks import NETWORKS
from embit.transaction import Transaction, TransactionOutput

from .networks import is_testnet
from .transactions import decode_op_return_script

# Espresso Systems' Practical Quantum Safe Bitcoin (PQSB): the spend grind
# varies the locktime over a ~1985-2002 window (see EspressoSystems/PQSB).
PQSB_LOCKTIME_START = 500_000_000
PQSB_LOCKTIME_COUNT = 1 << 29


def is_pqsb_lock_script(data: bytes) -> bool:
    """Heuristic fingerprint of a SegWit PQSB lock script (P2WSH witness script).

    The layout (EspressoSystems/PQSB, qsb2/p2wsh_pins.py): a leading pool of
    20-byte HASH160 commitments, OP_ROLL/OP_PICK pool management, per-position
    OP_CHECKSIGVERIFY chains separated by OP_CODESEPARATOR, ending in a
    compressed pubkey push and OP_CHECKSIG.
    """
    if len(data) < 200:
        return False
    commitments = 0
    i = 0
    while i + 21 <= len(data) and data[i] == 20:  # push(20) <20 bytes>
        commitments += 1
        i += 21
    return (
        commitments >= 20
        and data.count(b"\xad") >= 4  # OP_CHECKSIGVERIFY
        and data.count(b"\x7b") >= 2  # OP_CODESEPARATOR
        and data.count(b"\x7a") + data.count(b"\x79") >= 4  # OP_ROLL + OP_PICK
        and data[-1] == 0xAC  # OP_CHECKSIG
    )


def is_pqsb_locktime(locktime: int) -> bool:
    """True when a locktime sits in PQSB's grind window (~1985-2002)."""
    return PQSB_LOCKTIME_START <= locktime < PQSB_LOCKTIME_START + PQSB_LOCKTIME_COUNT


def pqsb_lock_summary(script: bytes) -> str:
    """Short description of a PQSB lock script's shape."""
    commitments = 0
    i = 0
    while i + 21 <= len(script) and script[i] == 20:
        commitments += 1
        i += 21
    positions = script.count(b"\x7b") - 1  # OP_CODESEPARATORs, one per digest gap
    return (
        f"PQSB SegWit lock (~{commitments} commitments, ~{positions} positions, "
        f"{len(script)} bytes)"
    )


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
    if script_type == "p2wsh" and is_pqsb_lock_script(script_pubkey.data):
        # A P2WSH output may commit to a PQSB lock; the script itself is only
        # visible in the spending witness, so this stays a "commits to" hint.
        return f"{script_type} (commits to a PQSB SegWit lock?)"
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
        f"Version:  {tx.version}    Locktime: {tx.locktime}"
        + ("  (in PQSB grind window)" if is_pqsb_locktime(tx.locktime) else ""),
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
        if vin.witness and len(vin.witness.items) >= 10:
            last = vin.witness.items[-1]
            if isinstance(last, (bytes, bytearray)) and is_pqsb_lock_script(last):
                lines.append(f"      witness: {pqsb_lock_summary(last)}")
                lines.append(
                    f"      witness items: {len(vin.witness.items)} (PQSB SegWit spend)"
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
