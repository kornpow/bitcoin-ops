"""Optional bridge to Espresso Systems' Practical Quantum Safe Bitcoin (PQSB).

PQSB (https://github.com/EspressoSystems/PQSB) locks coins in a P2WSH output
whose script checks hash-based one-time "introspection signatures"; spending
grinds the transaction locktime (~1985-2002) until every position's digest
lands where one of the secret openings fits. SegWit PQSB spends propagate
through normal mempool relay.

Espresso's repository carries no license file, so this bridge does not vendor
their code: it imports the stdlib-only `qsb2` package from a clone on disk.

    git clone https://github.com/EspressoSystems/PQSB.git ~/PQSB

Point bitcoin-ops at it with --pqsb-dir or the PQSB_DIR environment variable
(defaults to ~/PQSB). Spending at real security levels needs their C/GPU
solver (solver/build.sh in the clone); test-limit locks are solvable in pure
Python in seconds.

**PQSB is experimental and unaudited** ("do not trust it with coins you
cannot afford to lose") - test-limit locks have essentially no forgery
resistance and must only hold dust on test networks.
"""

import hashlib
import importlib
import os
import sys

from embit import script as embit_script
from embit.transaction import Transaction

from .errors import BitcoinOpsError
from .networks import is_testnet
from .transactions import OPReturnTransactionBuilder

DEFAULT_PQSB_DIR = "~/PQSB"
IMPL_SUBDIR = os.path.join("pqai-btc-everything", "implementation-app")

# qsb2 network names: 'test' covers testnet3 AND testnet4 (same 'tb' HRP)
QSB2_NETWORK = {"test": "test", "test4": "test", "main": "main"}


def resolve_pqsb_dir(pqsb_dir: str | None = None) -> str:
    base = pqsb_dir or os.getenv("PQSB_DIR") or DEFAULT_PQSB_DIR
    return os.path.abspath(os.path.expanduser(base))


def load_qsb2(pqsb_dir: str | None = None):
    """Import qsb2 modules from a clone of EspressoSystems/PQSB."""
    impl_dir = os.path.join(resolve_pqsb_dir(pqsb_dir), IMPL_SUBDIR)
    if not os.path.isdir(impl_dir):
        raise BitcoinOpsError(
            f"PQSB implementation not found at {impl_dir}\n"
            "  Clone it first:  git clone https://github.com/EspressoSystems/PQSB.git\n"
            "  Then pass --pqsb-dir <path> or set PQSB_DIR"
        )
    if impl_dir not in sys.path:
        sys.path.insert(0, impl_dir)
    try:
        p2wsh_pins = importlib.import_module("qsb2.p2wsh_pins")
        qsb_tx = importlib.import_module("qsb2.tx")
        model = importlib.import_module("qsb2.model")
    except ImportError as exc:
        raise BitcoinOpsError(f"Could not import the qsb2 package: {exc}") from exc
    return p2wsh_pins, qsb_tx, model


def p2wsh_script_pubkey(lock_script: bytes) -> bytes:
    """P2WSH scriptPubKey committing to a PQSB lock script."""
    return b"\x00\x20" + hashlib.sha256(lock_script).digest()


def create_lock(p2wsh_pins, qsb_tx, level: int, test_limits: bool, network: str):
    """Create a fresh PQSB SegWit vault. Returns (lock_json, funding_address)."""
    if test_limits and not is_testnet(network):
        raise BitcoinOpsError(
            "--pqsb-test-limits gives almost no security: not allowed on mainnet"
        )
    try:
        lock = p2wsh_pins.PinLock.level(int(level), test=test_limits)
    except KeyError:
        raise BitcoinOpsError(
            f"Unknown PQSB level {level} (SegWit levels: 64, 72, 80, 87, 88, 95)"
        ) from None
    qsb2_network = QSB2_NETWORK.get(network)
    if qsb2_network is None:
        raise BitcoinOpsError(f"Unknown network for PQSB: {network!r}")
    lock_json = p2wsh_pins.to_json(lock, qsb2_network)
    address = qsb_tx.p2wsh_address(qsb2_network, lock.script)
    return lock_json, address


def build_funding_transaction(
    builder: OPReturnTransactionBuilder,
    lock_script: bytes,
    inputs: list[dict],
    amount: int,
) -> Transaction:
    """Fund a PQSB vault: pay `amount` sats to its P2WSH, change to the wallet."""
    dest = embit_script.Script(p2wsh_script_pubkey(lock_script))
    return builder.create_payment_transaction_multi(inputs, dest, amount)


def build_spend_transaction(
    p2wsh_pins,
    qsb_tx,
    model,
    lock_json: dict,
    outpoint: str,
    amount: int,
    to: str,
    fee: int,
    python_solver: bool = False,
) -> tuple[str, int]:
    """Solve the PQSB puzzle and build the signed spend.

    Returns (raw tx hex, vsize). The spend is checked against Espresso's
    script model before it is returned.
    """
    try:
        lock = p2wsh_pins.from_json(lock_json)
    except (KeyError, ValueError) as exc:
        raise BitcoinOpsError(f"Invalid PQSB lock file: {exc}") from exc

    txid, _, vout = outpoint.rpartition(":")
    if not txid or not vout.isdigit():
        raise BitcoinOpsError(f"Invalid outpoint {outpoint!r} (expected TXID:VOUT)")
    if not lock_json.get("network"):
        raise BitcoinOpsError("PQSB lock file has no network recorded")

    out = amount - fee
    if out < 330:
        raise BitcoinOpsError(
            f"fee of {fee} sats leaves too little to pay out from {amount} sats"
        )

    tx = qsb_tx.Tx(2, 0)
    tx.inputs.append(qsb_tx.Input(txid, int(vout)))
    tx.outputs.append((out, qsb_tx.script_of_address(to, lock_json["network"])))

    if python_solver:
        sol, tries = lock.search(tx, amount)
        print(f"  ✓ Puzzle solved in pure Python after {tries:,} tries")
    else:
        qsb_solver = importlib.import_module("qsb2.solver")

        path = qsb_solver.default_solver()
        if not path:
            raise BitcoinOpsError(
                "No PQSB solver found. Build it in the clone (solver/build.sh), "
                "or pass --pqsb-python-solver (test-limit locks only)"
            )
        sol, tries, secs = qsb_solver.search(lock, tx, amount, path, log=print)
        print(
            f"  ✓ Puzzle solved by {os.path.basename(path)}: {tries:,} tries in {secs:,.0f} s"
        )

    tx.inputs[0].witness = lock.witness(tx, amount, sol)

    good, why, _ = model.run(
        lock.script, tx.inputs[0].witness[:-1], tx, 0, amount, legacy=False
    )
    if not good:
        raise BitcoinOpsError(f"PQSB model check refused the spend: {why}")

    return tx.serialize().hex(), tx.vsize()


def lock_spent(lock_json: dict) -> str | None:
    """The txid that already spends this lock, if any."""
    return lock_json.get("spent_by")
