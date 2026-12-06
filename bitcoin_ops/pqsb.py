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

import contextlib
import hashlib
import hmac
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
DEFAULT_SEED_FILE = "~/.bitcoin-ops/pqsb-seed"

# qsb2 network names: 'test' covers testnet3 AND testnet4 (same 'tb' HRP)
QSB2_NETWORK = {"test": "test", "test4": "test", "main": "main"}


# --------------------------------------------------------------------------
# Deterministic vault derivation
#
# The scalars of a PQSB vault are three separable random draws: a secret cell
# permutation, a secret offset inside each cell (>2^200 values), and the
# ordinary key. All three derive from one seed via HMAC-SHA256, so a vault
# file becomes a *cache*: lose it and vault #k regenerates from seed + index,
# exactly like an address from a BIP32 mnemonic.
# --------------------------------------------------------------------------

PURPOSE = "bitcoin-ops/pqsb-vaults/v1"


def _hmac(seed: bytes, label: str) -> bytes:
    return hmac.new(seed, label.encode(), hashlib.sha256).digest()


def seed_fingerprint(seed: bytes) -> str:
    """Short non-secret ID of a seed, to match vault files to seeds."""
    return _hmac(seed, "fingerprint").hex()[:16]


def _draw(seed: bytes, label: str, mod: int) -> int:
    """Uniform int in [0, mod) — HMAC in counter mode, rejection-sampled."""
    if mod <= 1:
        return 0
    nbytes = (mod - 1).bit_length() // 8 + 1
    mask = (1 << (8 * nbytes)) - 1
    limit = (mask + 1) // mod * mod
    counter = 0
    while True:
        value = int.from_bytes(_hmac(seed, f"{label}/{counter}"), "big") & mask
        if value < limit:
            return value % mod
        counter += 1


def _permutation(seed: bytes, label: str, n: int) -> list:
    """Deterministic Fisher-Yates over range(n)."""
    perm = list(range(n))
    for i in range(n - 1, 0, -1):
        j = _draw(seed, f"{label}/{i}", i + 1)
        perm[i], perm[j] = perm[j], perm[i]
    return perm


def load_or_create_seed(path: str | None) -> tuple[bytes, bool]:
    """Read the seed file, generating one (0600) if missing. Returns (seed, created)."""
    path = os.path.abspath(os.path.expanduser(path or DEFAULT_SEED_FILE))
    if os.path.exists(path):
        with open(path) as f:
            text = f.read().strip()
        if not text:
            raise BitcoinOpsError(f"PQSB seed file {path} is empty")
        try:
            seed = bytes.fromhex(text)
        except ValueError:
            seed = text.encode()
        return seed, False

    seed = os.urandom(32)
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(seed.hex() + "\n")
    with contextlib.suppress(OSError):
        os.chmod(os.path.dirname(path), 0o700)
    return seed, True


def derive_vault(
    p2wsh_pins, seed: bytes, vault_index: int, level: int, test_limits: bool
):
    """Derive the PinLock of vault `vault_index` from `seed` (HMAC tree)."""
    try:
        limits, n, k = p2wsh_pins.LEVELS[int(level)]
    except KeyError:
        raise BitcoinOpsError(
            f"Unknown PQSB level {level} (SegWit levels: "
            f"{', '.join(map(str, sorted(p2wsh_pins.LEVELS)))})"
        ) from None
    if test_limits:
        limits = (59,) * len(limits)

    label = f"{PURPOSE}/{vault_index}"
    L = p2wsh_pins.pr.bounds(max(limits))[1]
    N = p2wsh_pins.ecc.N
    lo, hi = L + 1, (N - 1) // 2 - L
    width = (hi - lo + 1) // n
    spread = width - 2 * L - 1
    if spread < 1 << 200:
        raise BitcoinOpsError("the cells are too narrow for this level and entry count")

    perm = _permutation(seed, f"{label}/perm", n)
    scalars = [
        lo + c * width + _draw(seed, f"{label}/s/{i}", spread)
        for i, c in enumerate(perm)
    ]
    key = 1 + _draw(seed, f"{label}/key", N - 1)
    return p2wsh_pins.PinLock(scalars, key, limits, k)


def create_deterministic_lock(
    p2wsh_pins, qsb_tx, seed, vault_index, level, test_limits, network
):
    """Derive vault `vault_index` and serialize it. Returns (lock_json, address)."""
    if test_limits and not is_testnet(network):
        raise BitcoinOpsError(
            "--pqsb-test-limits gives almost no security: not allowed on mainnet"
        )
    lock = derive_vault(p2wsh_pins, seed, vault_index, level, test_limits)
    qsb2_network = QSB2_NETWORK.get(network)
    if qsb2_network is None:
        raise BitcoinOpsError(f"Unknown network for PQSB: {network!r}")
    lock_json = p2wsh_pins.to_json(lock, qsb2_network)
    lock_json.update(
        {
            "derived": True,
            "purpose": PURPOSE,
            "vault_index": vault_index,
            "level": level,
            "test_limits": test_limits,
            "seed_fp": seed_fingerprint(seed),
        }
    )
    address = qsb_tx.p2wsh_address(qsb2_network, lock.script)
    return lock_json, address


def scan_seed_vaults(
    p2wsh_pins,
    qsb_tx,
    seed,
    network: str,
    level: int,
    test_limits: bool,
    limit: int,
    fetch_address,
) -> list[dict]:
    """Derive vault indices 0..limit-1 from `seed` and look each one up on-chain.

    fetch_address(address) -> dict with chain/mempool stats (mempool-style
    /address payload) or raises. Returns per-index results.
    """
    qsb2_network = QSB2_NETWORK.get(network)
    if qsb2_network is None:
        raise BitcoinOpsError(f"Unknown network for PQSB: {network!r}")
    results = []
    for index in range(limit):
        lock = derive_vault(p2wsh_pins, seed, index, level, test_limits)
        address = qsb_tx.p2wsh_address(qsb2_network, lock.script)
        try:
            stats = fetch_address(address)
        except Exception as exc:
            raise BitcoinOpsError(
                f"Address lookup failed for vault {index} ({address}): {exc}"
            ) from exc
        results.append({"index": index, "address": address, "stats": stats})
    return results


def next_vault_index(seed, lock_dir: str) -> int:
    """Highest existing vault index for this seed (by fingerprint) + 1."""
    fp = seed_fingerprint(seed)
    import glob
    import json

    highest = -1
    for path in glob.glob(os.path.join(lock_dir, "pqsb-vault-seed-*.json")):
        try:
            with open(path) as f:
                data = json.load(f)
        except (OSError, ValueError):
            continue
        if data.get("seed_fp") == fp and isinstance(data.get("vault_index"), int):
            highest = max(highest, data["vault_index"])
    return highest + 1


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
