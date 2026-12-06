"""Command-line interface for bitcoin-ops."""

import argparse
import contextlib
import os

import requests
from embit.transaction import Transaction
from requests.exceptions import ConnectionError as RequestsConnectionError
from requests.exceptions import RequestException

from .electrum import ElectrumClient
from .errors import BitcoinOpsError
from .inspect import describe_transaction
from .networks import (
    DEFAULT_RPC_PORTS,
    DISPLAY_NAMES,
    EMBIT_NETWORK,
    FAUCET_URLS,
    is_testnet,
    push_url,
    tx_url,
)
from .providers import BlockchainProvider
from .transactions import OPReturnTransactionBuilder, decode_op_return_script
from .wallet import WalletManager


def positive_fee_rate(value: str) -> float:
    """Parse and validate a positive fee rate."""
    try:
        fee_rate = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("fee rate must be a number") from exc
    if fee_rate <= 0:
        raise argparse.ArgumentTypeError("fee rate must be greater than zero")
    return fee_rate


def fee_rate_value(value: str) -> str | float:
    """Accept 'auto' (network-derived) or a positive sat/vB number."""
    if value.lower() == "auto":
        return "auto"
    return positive_fee_rate(value)


DEFAULT_FEE_RATE = 2.0


def resolve_fee_rate(
    provider: BlockchainProvider, electrum=None, blocks: int = 6
) -> float:
    """Resolve --fee-rate auto into a concrete sat/vB value.

    Prefers an Electrum server estimate when available, then the
    mempool-compatible API, and finally falls back to DEFAULT_FEE_RATE.
    """
    if electrum is not None:
        estimate = electrum.estimate_fee(blocks)
        if estimate:
            print(
                f"✓ Fee rate (auto, Electrum {blocks}-block estimate): {estimate} sat/vB"
            )
            return estimate

    estimates = provider.fee_estimates()
    if estimates:
        rate = float(estimates.get("halfHourFee") or 0) or float(
            estimates.get("hourFee") or 0
        )
        if rate > 0:
            print(f"✓ Fee rate (auto, ~30 min target): {rate} sat/vB")
            return rate

    print(f"⚠️  Fee estimation unavailable, falling back to {DEFAULT_FEE_RATE} sat/vB")
    return DEFAULT_FEE_RATE


# Rough per-input vsize used for coin selection (P2WPKH input + share of overhead)
INPUT_VSIZE_ESTIMATE = 68


def select_utxos_for_amount(
    utxos: list[dict],
    required_for,
    allow_unconfirmed: bool = False,
    max_inputs: int = 20,
) -> list[dict]:
    """Greedily pick UTXOs (largest first) until required_for(n_inputs) is met.

    `required_for` maps the number of selected inputs to the satoshis they must
    cover, since the fee grows with every added input.
    """
    confirmed = [
        u
        for u in utxos
        if allow_unconfirmed or u.get("status", {}).get("confirmed", True)
    ]
    skipped_unconfirmed = 0 if allow_unconfirmed else len(utxos) - len(confirmed)
    if not confirmed and not allow_unconfirmed:
        raise ValueError(
            "only unconfirmed UTXOs available - wait for a confirmation or pass "
            "--spend-unconfirmed (re-spending unconfirmed change triggers RBF rules)"
        )

    ranked = sorted(confirmed, key=lambda u: u["value"], reverse=True)
    selected: list[dict] = []
    total = 0
    for utxo in ranked:
        if selected and total >= required_for(len(selected)):
            break
        selected.append(utxo)
        total += utxo["value"]
        if len(selected) >= max_inputs:
            break

    if total < required_for(len(selected)):
        hint = (
            " (unconfirmed UTXOs were skipped - use --spend-unconfirmed to include them)"
            if skipped_unconfirmed and not allow_unconfirmed
            else ""
        )
        raise ValueError(
            f"insufficient confirmed funds: {total} sats across {len(selected)} "
            f"UTXO(s), need {required_for(len(selected))} sats{hint}"
        )
    return selected


def select_utxo(
    utxos: list[dict], index: int | None = None, allow_unconfirmed: bool = False
) -> dict:
    """Select an explicit UTXO or default to the largest confirmed one.

    Unconfirmed UTXOs are skipped by default: re-spending your own unconfirmed
    change is treated as an RBF replacement by the mempool and needs a higher
    fee. Pass allow_unconfirmed to lift that restriction.
    """
    if not utxos:
        raise ValueError("no UTXOs available")

    def is_confirmed(utxo: dict) -> bool:
        # Assume spendable when the provider gives no status information
        return utxo.get("status", {}).get("confirmed", True)

    if index is not None:
        if index < 0 or index >= len(utxos):
            raise IndexError(f"UTXO index must be between 0 and {len(utxos) - 1}")
        utxo = utxos[index]
        if not allow_unconfirmed and not is_confirmed(utxo):
            raise ValueError(
                f"UTXO {index} is unconfirmed - wait for a confirmation or pass "
                "--spend-unconfirmed (re-spending unconfirmed change triggers RBF rules)"
            )
        return utxo

    confirmed = [utxo for utxo in utxos if is_confirmed(utxo)]
    if confirmed:
        return max(confirmed, key=lambda utxo: utxo["value"])
    if not allow_unconfirmed:
        raise ValueError(
            "only unconfirmed UTXOs available - wait for a confirmation or pass "
            "--spend-unconfirmed (re-spending unconfirmed change triggers RBF rules)"
        )
    return max(utxos, key=lambda utxo: utxo["value"])


def confirm_mainnet_broadcast(network: str, assume_yes: bool = False) -> bool:
    """Require explicit approval before sending a mainnet transaction."""
    if network != "main" or assume_yes:
        return True
    print("\n⚠️  WARNING: This will broadcast to MAINNET (real Bitcoin)!")
    try:
        return input("Type 'yes' to confirm: ").strip().lower() == "yes"
    except EOFError:
        return False


def broadcast_via_electrum(client: ElectrumClient, tx_hex: str) -> str | None:
    """Broadcast a raw transaction through an Electrum server. Returns txid."""
    print(f"\n⌛ Broadcasting via Electrum server {client.host}:{client.port}...")
    try:
        txid = client.broadcast(tx_hex)
    except BitcoinOpsError as exc:
        print(f"\n✗ Electrum broadcast failed: {exc}")
        return None
    print("\n✓ Broadcast successful via Electrum!")
    print(f"  TXID: {txid}")
    return txid


def broadcast_tx(
    http, utxo_mgr, tx_hex: str, network: str, electrum: str | None = None
) -> str | None:
    """Broadcast raw tx hex via Electrum (if configured) or the mempool API."""
    if electrum:
        txid = broadcast_via_electrum(ElectrumClient.parse_url(electrum), tx_hex)
        if txid:
            print(f"  View: {tx_url(network, txid)}")
        return txid

    print("\n⌛ Broadcasting via mempool.space API...")
    try:
        response = http.post(utxo_mgr.broadcast_url, data=tx_hex, timeout=10)
        if response.status_code == 200:
            txid = response.text.strip()
            print(f"\n✓ Broadcast successful!\n  TXID: {txid}")
            print(f"  View: {tx_url(network, txid)}")
            return txid
        print(f"\n✗ Broadcast failed! Status {response.status_code}: {response.text}")
    except RequestException as e:
        print(f"\n✗ Network error during broadcast: {e}")
    return None


def write_pqsb_lock_file(path: str, lock_json: dict) -> None:
    """Persist a PQSB vault file (contains secrets) with tight permissions."""
    import json
    import stat

    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(lock_json, f, indent=1)
    with contextlib.suppress(OSError):
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)


def handle_pqsb_scan(args, utxo_mgr, http) -> None:
    """--pqsb-scan: derive the seed's vaults and check each on-chain."""
    import json as _json

    from .pqsb import (
        load_or_create_seed,
        load_qsb2,
        scan_seed_vaults,
        seed_fingerprint,
    )

    try:
        p2wsh_pins, qsb_tx, _model = load_qsb2(args.pqsb_dir)
        seed, created = load_or_create_seed(args.pqsb_seed)
    except BitcoinOpsError as exc:
        print(f"✗ {exc}")
        return
    if created:
        print("✓ (a fresh seed was just generated — its vaults are all empty)")

    print("\n🔎 Scanning seed-derived PQSB vaults")
    print(f"  Seed fingerprint: {seed_fingerprint(seed)}")
    print(
        f"  Level: {args.pqsb_level}"
        + (" (test limits)" if args.pqsb_test_limits else "")
        + f" · indices 0…{args.pqsb_scan_limit - 1}"
    )

    def fetch_address(address: str) -> dict:
        return utxo_mgr.fetch_address_stats(address)

    try:
        results = scan_seed_vaults(
            p2wsh_pins,
            qsb_tx,
            seed,
            args.network,
            args.pqsb_level,
            args.pqsb_test_limits,
            args.pqsb_scan_limit,
            fetch_address,
        )
    except BitcoinOpsError as exc:
        print(f"✗ {exc}")
        return

    funded = spent = empty = 0
    total_unspent = 0
    print("\n  idx  address (short)                    txs  unspent      state")
    print("  " + "-" * 74)
    for res in results:
        index, address, stats = res["index"], res["address"], res["stats"]
        short = f"{address[:14]}…{address[-8:]}"
        if not stats:
            print(f"  {index:>3}  {short:<34}  ?    ?            lookup failed")
            continue
        chain, mem = stats["chain_stats"], stats["mempool_stats"]
        txs = chain["tx_count"] + mem["tx_count"]
        unspent = (
            chain["funded_txo_sum"]
            - chain["spent_txo_sum"]
            + mem["funded_txo_sum"]
            - mem["spent_txo_sum"]
        )
        total_unspent += unspent
        if txs == 0:
            state = "· empty"
            empty += 1
            print(f"  {index:>3}  {short:<34}  {txs:>3}  {unspent:>8}     {state}")
        else:
            vault_file = os.path.join(
                os.getcwd(), "vaults", f"pqsb-vault-seed-{index}.json"
            )
            spent_by = None
            if os.path.exists(vault_file):
                try:
                    with open(vault_file) as f:
                        spent_by = _json.load(f).get("spent_by")
                except (OSError, ValueError):
                    pass
            if unspent > 0:
                funded += 1
                state = "🔒 FUNDED — spendable"
                print(f"  {index:>3}  {short:<34}  {txs:>3}  {unspent:>8}     {state}")
            else:
                spent += 1
                note = f" (vault file: spent {spent_by[:12]}…)" if spent_by else ""
                state = f"✓ spent{note}"
                print(f"  {index:>3}  {short:<34}  {txs:>3}  {unspent:>8}     {state}")

    print("  " + "-" * 74)
    print(
        f"  {funded} funded · {spent} spent · {empty} empty · "
        f"total unspent: {total_unspent} sats"
    )
    if funded == 0 and spent == 0:
        print("  (no vault activity found in this range)")


def handle_pqsb(args, wallet_mgr, utxo_mgr, http, fee_rate) -> None:
    """Handle --pqsb-lock and --pqsb-spend modes."""
    from .pqsb import (
        build_funding_transaction,
        build_spend_transaction,
        create_lock,
        load_qsb2,
        resolve_pqsb_dir,
    )

    try:
        p2wsh_pins, qsb_tx, model = load_qsb2(args.pqsb_dir)
    except BitcoinOpsError as exc:
        print(f"✗ {exc}")
        return
    print(f"✓ PQSB implementation loaded from {resolve_pqsb_dir(args.pqsb_dir)}")

    # ---------------- lock mode ----------------
    if args.pqsb_lock:
        if args.pqsb_seed is not None:  # bare flag → "" → default seed path
            from .pqsb import (
                create_deterministic_lock,
                load_or_create_seed,
                next_vault_index,
                seed_fingerprint,
            )

            try:
                seed, created = load_or_create_seed(args.pqsb_seed)
            except BitcoinOpsError as exc:
                print(f"✗ {exc}")
                return
            if created:
                from .pqsb import DEFAULT_SEED_FILE as _seed_default

                seed_display = os.path.abspath(
                    os.path.expanduser(args.pqsb_seed or _seed_default)
                )
                print(f"✓ New PQSB seed generated: {seed_display}")
                print(
                    "⚠️  BACK IT UP — every vault derived from it is recoverable only from it!"
                )

            default_dir = os.path.join(os.getcwd(), "vaults")
            lock_path = args.pqsb_lock_file or os.path.join(
                default_dir,
                f"pqsb-vault-seed-{args.pqsb_vault_index if args.pqsb_vault_index is not None else 0}.json",
            )
            lock_path = os.path.abspath(os.path.expanduser(lock_path))
            lock_dir = os.path.dirname(lock_path)

            try:
                vault_index = (
                    args.pqsb_vault_index
                    if args.pqsb_vault_index is not None
                    else next_vault_index(seed, lock_dir)
                )
                lock_json, address = create_deterministic_lock(
                    p2wsh_pins,
                    qsb_tx,
                    seed,
                    vault_index,
                    args.pqsb_level,
                    args.pqsb_test_limits,
                    args.network,
                )
            except BitcoinOpsError as exc:
                print(f"✗ {exc}")
                return
            lock_path = (
                os.path.join(lock_dir, f"pqsb-vault-seed-{vault_index}.json")
                if not args.pqsb_lock_file
                else lock_path
            )

            # Recovery-aware write: an existing file for THIS vault (same script)
            # is the same vault — refresh it (e.g. spent_by) instead of refusing
            lock_script = bytes.fromhex(lock_json["script"])
            if os.path.exists(lock_path):
                import json as _json

                try:
                    with open(lock_path) as f:
                        existing = _json.load(f)
                except (OSError, ValueError):
                    existing = None
                if existing and existing.get("script") != lock_json["script"]:
                    print(
                        f"✗ {lock_path} exists and is a DIFFERENT vault "
                        "(one file a lock, and a lock is funded once)"
                    )
                    return
                if existing and existing.get("spent_by"):
                    print(
                        f"✓ Vault {vault_index} re-derived from seed "
                        f"(already spent: {existing['spent_by']})"
                    )
            else:
                print(
                    f"✓ Vault {vault_index} derived from seed "
                    f"(fingerprint {seed_fingerprint(seed)})"
                )
        else:
            try:
                lock_json, address = create_lock(
                    p2wsh_pins,
                    qsb_tx,
                    args.pqsb_level,
                    args.pqsb_test_limits,
                    args.network,
                )
            except BitcoinOpsError as exc:
                print(f"✗ {exc}")
                return
            lock_path = args.pqsb_lock_file or f"pqsb-vault-{args.pqsb_level}.json"
            lock_path = os.path.abspath(os.path.expanduser(lock_path))
            lock_script = bytes.fromhex(lock_json["script"])
            if os.path.exists(lock_path):
                print(
                    f"✗ {lock_path} exists: one file a lock, and a lock is funded once"
                )
                return

        write_pqsb_lock_file(lock_path, lock_json)
        print(f"\n🔒 PQSB vault created: {lock_path} (contains secrets - keep it safe)")
        print(
            f"  Level: {args.pqsb_level} bits"
            + (
                " (TEST LIMITS: almost no security - testnet dust only!)"
                if args.pqsb_test_limits
                else ""
            )
        )
        print(
            f"  Lock script: {len(lock_script)} bytes, {len(lock_json['scalars'])} commitments, "
            f"{lock_json['pins']} pinned positions"
        )
        print(f"  Funding address: {address}")
        if not args.amount:
            print(f"\n  Fund it with: --amount <sats> (or send manually to {address})")

        if not args.amount:
            return

        # Fund the vault from the wallet with a normal P2WPKH -> P2WSH payment
        print(f"\n⌛ Funding vault with {args.amount} sats...")
        try:
            utxos = utxo_mgr.fetch_utxos(wallet_mgr.address)
        except Exception as e:
            print(f"✗ Error fetching UTXOs: {e}")
            return

        def required_for(n_inputs: int) -> int:
            vsize = 10 + 68 * n_inputs + (9 + 34) + 31
            return args.amount + max(1, int(fee_rate * vsize))

        try:
            selected = select_utxos_for_amount(
                utxos, required_for, args.spend_unconfirmed
            )
            tx_inputs = []
            for u in selected:
                prev_tx = utxo_mgr.fetch_transaction(u["txid"])
                if not prev_tx:
                    print(f"✗ Failed to fetch previous transaction {u['txid']}")
                    return
                tx_inputs.append(
                    {
                        "txid": u["txid"],
                        "vout": u["vout"],
                        "value": u["value"],
                        "prev_tx": prev_tx,
                    }
                )
            builder = OPReturnTransactionBuilder(wallet_mgr, fee_rate=fee_rate)
            tx = build_funding_transaction(builder, lock_script, tx_inputs, args.amount)
            final_tx = builder.sign_transaction_multi(
                tx, [inp["prev_tx"].vout[inp["vout"]] for inp in tx_inputs]
            )
        except (ValueError, IndexError, BitcoinOpsError) as e:
            print(f"✗ {e}")
            return

        if args.dry_run:
            print("\n🔍 Dry run - funding transaction was NOT broadcast:")
            for line in describe_transaction(
                final_tx,
                network=args.network,
                prev_outputs=[inp["prev_tx"].vout[inp["vout"]] for inp in tx_inputs],
            ):
                print(f"  {line}")
            return

        if not confirm_mainnet_broadcast(args.network, args.yes):
            print("Broadcast cancelled")
            return
        txid = broadcast_tx(
            http, utxo_mgr, final_tx.to_string(), args.network, args.electrum
        )
        if txid:
            print("\n📝 Once the funding confirms, spend the vault with:")
            print(f"  bitcoin-ops --pqsb-spend {lock_path} --to <address> [-x]")
        return

    # ---------------- spend mode ----------------
    lock_file = os.path.abspath(os.path.expanduser(args.pqsb_spend))
    if not os.path.exists(lock_file):
        print(f"✗ PQSB lock file not found: {lock_file}")
        return
    import json

    with open(lock_file) as f:
        lock_json = json.load(f)
    if lock_json.get("spent_by"):
        print(
            f"✗ This lock already has a spend ({lock_json['spent_by']}). "
            "A second would reveal more openings."
        )
        return

    network = lock_json.get("network", "test")
    if is_testnet(args.network) and network == "main":
        print("✗ Lock file is for mainnet but --network is a test network")
        return
    lock_script = bytes.fromhex(lock_json["script"])
    lock_address = qsb_tx.p2wsh_address(network, lock_script)
    print(f"\n🔓 Spending PQSB vault {lock_file}")
    print(f"  Lock address: {lock_address}")

    # Discover the funding UTXO
    print("\n⌛ Looking for the vault's funding UTXO...")
    funding_utxos = utxo_mgr.fetch_utxos(lock_address)
    if args.spend_unconfirmed:
        candidates = funding_utxos
    else:
        candidates = [u for u in funding_utxos if u.get("status", {}).get("confirmed")]
    if not candidates:
        hint = (
            "pass --spend-unconfirmed to spend before confirmation"
            if funding_utxos
            else "funding transaction not seen yet"
        )
        print(f"✗ No confirmed funding UTXO found for the vault ({hint})")
        return
    funding = max(candidates, key=lambda u: u["value"])
    outpoint = f"{funding['txid']}:{funding['vout']}"
    amount = funding["value"]
    print(f"  Found: {outpoint} ({amount} sats)")

    dest = args.to or wallet_mgr.address
    dest_script = qsb_tx.script_of_address(dest, network)

    # Fee from the vault's worst-case vsize at the selected rate
    try:
        lock = p2wsh_pins.from_json(lock_json)
        vsize_max = lock.spend_vsize(dest_script)
    except Exception as e:
        print(f"✗ Cannot size the spend: {e}")
        return
    fee = max(1, int(fee_rate * vsize_max))
    print(f"  Spend vsize ≤ {vsize_max:,} vB, fee {fee} sats at {fee_rate} sat/vB")
    if amount - fee < 330:
        print(f"✗ Funding of {amount} sats too small for fee {fee} + payout dust")
        return

    python_solver = args.pqsb_python_solver or args.pqsb_test_limits
    try:
        tx_hex, vsize = build_spend_transaction(
            p2wsh_pins,
            qsb_tx,
            model,
            lock_json,
            outpoint,
            amount,
            dest,
            fee,
            python_solver=python_solver,
        )
    except BitcoinOpsError as exc:
        print(f"✗ {exc}")
        return
    except SystemExit as exc:  # qsb2 uses SystemExit for user errors
        print(f"✗ PQSB error: {exc}")
        return

    print(f"\n✓ PQSB spend built: {vsize:,} vB (model-checked against the lock script)")
    txid = None
    if args.dry_run:
        spend_tx = qsb_tx.parse_tx(bytes.fromhex(tx_hex))
        print("\n🔍 Dry run - spend was NOT broadcast:")
        for line in describe_transaction(spend_tx, network=args.network):
            print(f"  {line}")
    else:
        if not confirm_mainnet_broadcast(args.network, args.yes):
            print("Broadcast cancelled")
            return
        txid = broadcast_tx(http, utxo_mgr, tx_hex, args.network, args.electrum)

    if txid:
        lock_json["spent_by"] = txid
        write_pqsb_lock_file(lock_file, lock_json)
        print(f"  Recorded in {lock_file}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Create Bitcoin transactions on testnet: OP_RETURN or witness data storage",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Check wallet balance
  bitcoin-ops -b

  # Store data via OP_RETURN (immediately readable, ≤80 bytes)
  bitcoin-ops --op-return "Hello Bitcoin!" -x

  # Store a file via OP_RETURN
  bitcoin-ops --op-return --file poem.txt -x

  # Store large data (up to 10KB) via P2WSH witness script
  bitcoin-ops --witness "my data here" -x
  bitcoin-ops --witness --file data.bin -x

  # Reveal witness data on-chain by spending the P2WSH output
  bitcoin-ops --spend TXID:VOUT --witness --file data.bin -x

  # Custom fee rate
  bitcoin-ops --op-return "hi" --fee-rate 5 -x

  # Use environment variable for wallet location
  export BITCOIN_OPS_WALLET=~/wallets/testnet.key
  bitcoin-ops -b

Environment Variables:
  BITCOIN_OPS_WALLET    Path to wallet file (overrides --wallet-file)
  BITCOIN_OPS_API_URL   Base URL for a mempool-compatible API
        """,
    )

    parser.add_argument(
        "--wallet-file",
        default="wallet.key",
        help="Path to wallet key file (default: wallet.key, supports ~ expansion)",
    )
    parser.add_argument(
        "--network",
        default="test",
        choices=["test", "test4", "main"],
        help="Bitcoin network: test (testnet3), test4 (testnet4), or main (default: test)",
    )

    # --- Data mode flags ---
    parser.add_argument(
        "--op-return",
        dest="op_return",
        type=str,
        nargs="?",  # 0 or 1 value: --op-return "text" OR --op-return (uses --file)
        const="",  # present with no value → use --file
        action="append",
        metavar="TEXT",
        help="Store data via OP_RETURN output (≤80 bytes; use multiple times for multiple outputs). "
        "Alias: --data",
    )
    parser.add_argument(
        "--data",  # legacy alias, same dest
        dest="op_return",
        type=str,
        action="append",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--witness",
        dest="witness_text",
        type=str,
        nargs="?",
        const="",  # present with no value → use --file
        metavar="TEXT",
        help="Store arbitrary data (up to 10KB) via P2WSH witness script. "
        "Pass text inline or use --file. Aliases: --witness-data",
    )
    parser.add_argument(
        "--witness-data",  # legacy alias
        dest="witness_text",
        type=str,
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--file",
        dest="file",
        type=str,
        metavar="PATH",
        help="File to read data from. Used with --op-return or --witness.",
    )
    parser.add_argument(
        "--witness-file",  # legacy alias
        dest="file",
        type=str,
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--spend",
        dest="spend_p2wsh",
        type=str,
        metavar="TXID:VOUT",
        help="Spend a P2WSH witness-data output, revealing its data on-chain. "
        "Requires --witness or --file to reconstruct the witness script. "
        "Alias: --spend-p2wsh",
    )
    parser.add_argument(
        "--spend-p2wsh",  # legacy alias
        dest="spend_p2wsh",
        type=str,
        help=argparse.SUPPRESS,
    )

    # --- Common flags ---
    parser.add_argument(
        "--fee-rate",
        type=fee_rate_value,
        default=2.0,
        help="Fee rate in sat/vB (default: 2.0; 'auto' derives it from the network, "
        "supports fractional rates like 0.5)",
    )
    parser.add_argument(
        "-b",
        "--balance",
        dest="check_balance",
        action="store_true",
        help="Check wallet balance and available UTXOs. Alias: --check-balance",
    )
    parser.add_argument(
        "--check-balance",  # legacy alias
        dest="check_balance",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--history",
        action="store_true",
        help="Show all historical OP_RETURN transactions from this wallet",
    )
    parser.add_argument(
        "--utxo",
        dest="utxo_index",
        type=int,
        metavar="N",
        action="append",
        help="Index of UTXO to spend (repeatable to combine several). "
        "Defaults to automatic selection. Alias: --utxo-index",
    )
    parser.add_argument(
        "--utxo-index",  # legacy alias
        dest="utxo_index",
        type=int,
        action="append",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--spend-unconfirmed",
        action="store_true",
        help="Allow spending unconfirmed UTXOs. Re-spending your own unconfirmed "
        "change triggers RBF replacement rules and needs a higher fee",
    )
    parser.add_argument(
        "--large",
        dest="allow_large_opreturn",
        action="store_true",
        help="Allow OP_RETURN data >80 bytes (may not relay on standard nodes). "
        "Alias: --allow-large-opreturn",
    )
    parser.add_argument(
        "--allow-large-opreturn",  # legacy alias
        dest="allow_large_opreturn",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "-x",
        "--broadcast",
        dest="broadcast",
        action="store_true",
        help="Automatically broadcast transaction to mempool.space",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Build and sign the transaction but do NOT broadcast; print a full breakdown",
    )
    parser.add_argument(
        "--decode",
        metavar="HEX",
        help="Decode raw transaction hex and show its contents (no wallet needed)",
    )
    parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="Confirm mainnet broadcast non-interactively (use with extreme care)",
    )

    parser.add_argument(
        "--api-url",
        help="Base URL for a mempool-compatible API (or BITCOIN_OPS_API_URL)",
    )

    # --- RPC flags (unchanged) ---
    parser.add_argument(
        "--rpc-url",
        type=str,
        help="Bitcoin Core RPC URL (e.g., http://user:pass@localhost:8332)",
    )
    parser.add_argument("--rpc-user", type=str, help="Bitcoin Core RPC username")
    parser.add_argument("--rpc-password", type=str, help="Bitcoin Core RPC password")
    parser.add_argument(
        "--rpc-host",
        type=str,
        default="localhost",
        help="Bitcoin Core RPC host (default: localhost)",
    )
    parser.add_argument(
        "--rpc-port",
        type=int,
        help="Bitcoin Core RPC port (default: 8332 mainnet, 18332 testnet3, 48332 testnet4)",
    )
    parser.add_argument(
        "--rpc-only",
        action="store_true",
        help="Use ONLY local Bitcoin Core RPC (scantxoutset for UTXO discovery, slower but no external API)",
    )
    parser.add_argument(
        "--electrum",
        type=str,
        metavar="HOST[:PORT]",
        help="Broadcast via an Electrum server (e.g. 192.168.1.50:50001; default port 50001). "
        "Broadcasts through your own node - no third-party API needed",
    )

    # --- PQSB (post-quantum) flags ---
    parser.add_argument(
        "--pqsb-lock",
        action="store_true",
        help="Create a PQSB vault (Practical Quantum Safe Bitcoin, EspressoSystems/PQSB) "
        "and optionally fund it with --amount. Experimental and unaudited!",
    )
    parser.add_argument(
        "--pqsb-spend",
        metavar="LOCKFILE",
        help="Spend a funded PQSB vault created by --pqsb-lock",
    )
    parser.add_argument(
        "--pqsb-level",
        type=int,
        default=80,
        help="PQSB classical forgery target in bits (SegWit levels: 64, 72, 80, 87, 88, 95; default 80)",
    )
    parser.add_argument(
        "--pqsb-test-limits",
        action="store_true",
        help="Use PQSB test limits (fast pure-Python signing, almost NO security; testnet only)",
    )
    parser.add_argument(
        "--pqsb-python-solver",
        action="store_true",
        help="Force the pure-Python PQSB puzzle solver (slow at real levels; test limits only)",
    )
    parser.add_argument(
        "--pqsb-dir",
        metavar="PATH",
        help="Clone of EspressoSystems/PQSB (default: ~/PQSB, or PQSB_DIR)",
    )
    parser.add_argument(
        "--amount",
        type=int,
        metavar="SATS",
        help="Amount in satoshis (PQSB lock funding)",
    )
    parser.add_argument(
        "--to",
        metavar="ADDR",
        help="Destination address (PQSB spend payout)",
    )
    parser.add_argument(
        "--pqsb-lock-file",
        metavar="PATH",
        help="Where to write the PQSB vault file (default: pqsb-vault-<level>.json)",
    )
    parser.add_argument(
        "--pqsb-seed",
        type=str,
        nargs="?",
        const="",  # present with no value → default path
        metavar="PATH",
        help="Enable deterministic vaults: derive the vault's secrets from this seed "
        "file (created with 0600 perms if missing; default ~/.bitcoin-ops/pqsb-seed). "
        "The vault file then regenerates from seed + index if lost",
    )
    parser.add_argument(
        "--pqsb-vault-index",
        type=int,
        help="Vault index for deterministic derivation (default: next unused for this seed)",
    )
    parser.add_argument(
        "--pqsb-scan",
        action="store_true",
        help="Scan the seed's vault addresses on-chain (with --pqsb-scan-limit N, default 20) "
        "and report which are funded, spent, or empty",
    )
    parser.add_argument(
        "--pqsb-scan-limit",
        type=int,
        default=20,
        help=argparse.SUPPRESS,
    )

    return parser


def main(argv: list[str] | None = None):
    args = build_parser().parse_args(argv)

    # --decode is standalone: parse and display, no wallet or network needed
    if args.decode:
        try:
            decoded_tx = Transaction.parse(bytes.fromhex(args.decode))
        except ValueError as exc:
            print(f"✗ Invalid transaction hex: {exc}")
            return
        print("=" * 80)
        for line in describe_transaction(decoded_tx, network=args.network):
            print(line)
        print("=" * 80)
        return

    http = requests.Session()

    # Resolve wallet file path - support environment variable and expand paths
    wallet_file = os.getenv("BITCOIN_OPS_WALLET", args.wallet_file)
    wallet_file = os.path.expanduser(wallet_file)  # Expand ~ to home directory
    wallet_file = os.path.abspath(wallet_file)  # Convert to absolute path

    # Create parent directory if it doesn't exist
    wallet_dir = os.path.dirname(wallet_file)
    if wallet_dir and not os.path.exists(wallet_dir):
        try:
            os.makedirs(wallet_dir, mode=0o700)
            print(f"✓ Created wallet directory: {wallet_dir}")
        except OSError as e:
            print(f"✗ Error creating wallet directory: {e}")
            return

    # Initialize wallet
    print("=" * 80)
    print("Bitcoin OP_RETURN Transaction Creator")
    print("=" * 80)

    wallet_mgr = WalletManager(wallet_file, EMBIT_NETWORK[args.network])
    try:
        _, _, address = wallet_mgr.load_or_generate_key()
    except BitcoinOpsError as exc:
        print(f"✗ {exc}")
        return

    print(f"\n{DISPLAY_NAMES[args.network]} Address: {address}")
    print("=" * 80)

    # Build RPC URL if credentials provided
    rpc_url = None
    use_rpc = False
    rpc_only = args.rpc_only
    if args.rpc_url:
        rpc_url = args.rpc_url
        use_rpc = True
    elif args.rpc_user and args.rpc_password:
        # Default ports
        port = args.rpc_port or DEFAULT_RPC_PORTS[args.network]
        rpc_url = f"http://{args.rpc_user}:{args.rpc_password}@{args.rpc_host}:{port}"
        use_rpc = True

    # Initialize UTXO manager
    api_base = os.getenv("BITCOIN_OPS_API_URL", args.api_url)
    utxo_mgr = BlockchainProvider(
        args.network,
        rpc_url=rpc_url,
        use_rpc=use_rpc,
        rpc_only=rpc_only,
        http=http,
        api_base=api_base,
    )

    # Resolve auto fee rate once, before any transaction building
    fee_rate: float = args.fee_rate  # type: ignore[assignment]
    if fee_rate == "auto":
        electrum_client = (
            ElectrumClient.parse_url(args.electrum) if args.electrum else None
        )
        fee_rate = resolve_fee_rate(utxo_mgr, electrum_client)

    # If using RPC, check that txindex is enabled
    if use_rpc and not rpc_only:
        print("\n⌛ Checking Bitcoin Core configuration...")
        if not utxo_mgr.check_txindex_enabled():
            utxo_mgr._print_txindex_warning()
            return
        print("  ✓ txindex is enabled")

    # PQSB modes (post-quantum vault lock/spend)
    if args.pqsb_lock or args.pqsb_spend:
        handle_pqsb(args, wallet_mgr, utxo_mgr, http, fee_rate)
        return

    if args.pqsb_scan:
        handle_pqsb_scan(args, utxo_mgr, http)
        return

    # Check if history mode
    if args.history:
        print("\n⌛ Fetching transaction history...")

        try:
            # Fetch all transactions for this address
            api_base = utxo_mgr.api_base

            # Get address transactions
            txs_url = f"{api_base}/address/{address}/txs"
            response = http.get(txs_url, timeout=10)
            response.raise_for_status()
            transactions = response.json()

            # Filter for transactions with OP_RETURN outputs
            op_return_txs = []
            for tx in transactions:
                for vout in tx.get("vout", []):
                    if vout.get("scriptpubkey_type") == "op_return":
                        op_return_txs.append(
                            {
                                "txid": tx["txid"],
                                "status": tx.get("status", {}),
                                "vout": vout,
                                "fee": tx.get("fee", 0),
                                "size": tx.get("size", 0),
                            }
                        )
                        break  # Only count each tx once

            if not op_return_txs:
                print("\n📝 No OP_RETURN transactions found for this address")
                return

            print(f"\n📜 Found {len(op_return_txs)} OP_RETURN transaction(s):")
            print("=" * 80)

            for i, tx in enumerate(op_return_txs):
                confirmed = tx["status"].get("confirmed", False)
                block_height = tx["status"].get("block_height", "N/A")

                print(f"\n[{i + 1}] TXID: {tx['txid']}")
                print(f"    Status: {'✓ Confirmed' if confirmed else '⌛ Unconfirmed'}")
                if confirmed:
                    print(f"    Block: {block_height}")
                print(f"    Fee: {tx['fee']} sats")
                print(f"    Size: {tx['size']} bytes")

                # Decode OP_RETURN data
                script_hex = tx["vout"]["scriptpubkey"]
                try:
                    data = decode_op_return_script(script_hex)
                    if data is not None:
                        # Try to decode as UTF-8
                        try:
                            decoded = data.decode("utf-8")
                            print(f'    Data: "{decoded}"')
                        except UnicodeDecodeError:
                            print(f"    Data (hex): {data.hex()}")

                        print(f"    Data length: {len(data)} bytes")
                    else:
                        print("    Data: (unrecognized script format)")
                except Exception as e:
                    print(f"    Data: (could not decode: {e})")

                # Link to view on mempool.space
                print(f"    View: {tx_url(args.network, tx['txid'])}")

            print("\n" + "=" * 80)
            print(f"Total OP_RETURN transactions: {len(op_return_txs)}")

        except RequestException as e:
            print(f"\n✗ Error fetching transaction history: {e}")

        return

    # Fetch UTXOs
    print("\n⌛ Fetching UTXOs...")
    utxos = utxo_mgr.fetch_utxos(address)
    utxo_mgr.display_utxos(utxos)

    if not utxos:
        print("\n⚠️  No funds available!")
        faucets = FAUCET_URLS[args.network]
        if faucets:
            print(f"\n📝 To get {DISPLAY_NAMES[args.network]} coins, visit a faucet:")
            for faucet in faucets:
                print(f"   • {faucet}")
        print(f"\n   Send coins to: {address}")
        return

    # If just checking balance, exit here
    if args.check_balance:
        total = sum(u["value"] for u in utxos)
        print(f"\n💰 Total balance: {total} sats ({total / 100_000_000:.8f} BTC)")
        return

    # Handle witness data: --witness "text" or --witness --file path or --witness-data (legacy)
    witness_data = None
    if args.witness_text and args.witness_text != "":
        witness_data = args.witness_text.encode("utf-8")
    elif args.file and not args.op_return:
        # --file without --op-return → witness mode
        try:
            with open(os.path.expanduser(args.file), "rb") as f:
                witness_data = f.read()
        except Exception as e:
            print(f"✗ Error reading file: {e}")
            return
    elif args.witness_text == "" and args.file:
        # --witness --file path
        try:
            with open(os.path.expanduser(args.file), "rb") as f:
                witness_data = f.read()
        except Exception as e:
            print(f"✗ Error reading file: {e}")
            return

    # Validate witness data size
    if witness_data is not None:
        if len(witness_data) > 10240:
            print(
                f"✗ ERROR: Witness data too large ({len(witness_data)} bytes, max 10KB)"
            )
            return
        print(
            f"\n✓ Witness data loaded: {len(witness_data)} bytes (stored in witness, not OP_RETURN)"
        )

    # Resolve --op-return --file path (OP_RETURN from file)
    op_return_list = list(args.op_return) if args.op_return else []
    if args.file and args.op_return is not None:
        # Replace any empty sentinel ("") entries with file content
        file_text = None
        for i, val in enumerate(op_return_list):
            if val == "":
                if file_text is None:
                    try:
                        with open(os.path.expanduser(args.file)) as f:
                            file_text = f.read()
                    except Exception as e:
                        print(f"✗ Error reading file: {e}")
                        return
                op_return_list[i] = file_text

    # Need data to create transaction
    if not op_return_list and not witness_data and not args.spend_p2wsh:
        print(
            "\n⚠️  Use --op-return for OP_RETURN, --witness for witness storage, or -b to view balance"
        )
        return

    # Handle --spend: spend an existing P2WSH witness-data output
    if args.spend_p2wsh:
        if witness_data is None:
            print(
                "✗ ERROR: --spend requires --witness or --file to reconstruct the witness script"
            )
            return

        try:
            parts = args.spend_p2wsh.split(":")
            if len(parts) != 2:
                raise ValueError("expected TXID:VOUT")
            p2wsh_txid = parts[0]
            p2wsh_vout = int(parts[1])
        except ValueError as e:
            print(f"✗ ERROR: Invalid --spend value ({e}). Expected format: TXID:VOUT")
            return

        # Fetch the P2WSH output amount from the API
        print(f"\n⌛ Fetching P2WSH output {p2wsh_txid[:16]}...:{p2wsh_vout}...")
        prev_tx = utxo_mgr.fetch_transaction(p2wsh_txid)
        if not prev_tx:
            print("✗ Failed to fetch P2WSH transaction")
            return
        if p2wsh_vout < 0 or p2wsh_vout >= len(prev_tx.vout):
            print(
                f"✗ ERROR: Output index {p2wsh_vout} is outside the previous transaction "
                f"(has {len(prev_tx.vout)} output(s))"
            )
            return
        p2wsh_amount = prev_tx.vout[p2wsh_vout].value
        print(f"  Amount: {p2wsh_amount} sats")

        # If P2WSH output alone can't cover fee + dust change, consolidate with
        # the first available P2WPKH UTXO to ensure a valid change output
        extra_utxo = None
        extra_prev_tx = None
        if p2wsh_amount < 800:  # rough threshold: fee ~270 + dust 546
            if utxos:
                # Prefer a confirmed UTXO for consolidation (RBF-safe)
                extra_utxo = next(
                    (u for u in utxos if u.get("status", {}).get("confirmed", True)),
                    utxos[0],
                )
                print(
                    f"\n  P2WSH output ({p2wsh_amount} sats) too small for fee+change alone."
                )
                print(
                    f"  Consolidating with UTXO {extra_utxo['txid'][:16]}...:{extra_utxo['vout']} ({extra_utxo['value']} sats)"
                )
                extra_prev_tx = utxo_mgr.fetch_transaction(extra_utxo["txid"])
                if not extra_prev_tx:
                    print("✗ Failed to fetch consolidation UTXO transaction")
                    return
            else:
                print(
                    "⚠️  P2WSH output too small for fee+change and no P2WPKH UTXOs available to consolidate."
                )

        print("\n⌛ Building P2WSH spending transaction...")
        builder = OPReturnTransactionBuilder(wallet_mgr, fee_rate=fee_rate)
        final_tx = builder.spend_p2wsh_transaction(
            p2wsh_txid,
            p2wsh_vout,
            p2wsh_amount,
            witness_data,
            extra_utxo=extra_utxo,
            extra_prev_tx=extra_prev_tx,
        )

        print("\n" + "=" * 80)
        print("✓ P2WSH spending transaction created!")
        print("  The full witness script (with embedded data) is in the witness field.")
        print("=" * 80)
        tx_hex = final_tx.to_string()
        print(f"\nTransaction Hex:\n{tx_hex}")
        print("\n" + "=" * 80)

        if args.broadcast:
            if not confirm_mainnet_broadcast(args.network, args.yes):
                print("Broadcast cancelled")
                return
            if args.electrum:
                txid = broadcast_via_electrum(
                    ElectrumClient.parse_url(args.electrum), tx_hex
                )
                if txid:
                    print(f"  View: {tx_url(args.network, txid)}")
            else:
                broadcast_url = utxo_mgr.broadcast_url
                print("\n⌛ Broadcasting to mempool.space...")
                try:
                    response = http.post(broadcast_url, data=tx_hex, timeout=10)
                    if response.status_code == 200:
                        txid = response.text.strip()
                        print("\n✓ Broadcast successful!")
                        print(f"  TXID: {txid}")
                        print(f"  View: {tx_url(args.network, txid)}")
                    else:
                        print(
                            f"\n✗ Broadcast failed! Status {response.status_code}: {response.text}"
                        )
                except RequestException as e:
                    print(f"\n✗ Network error during broadcast: {e}")
        else:
            print(
                f"\n📡 To broadcast: run with -x, or paste hex at {push_url(args.network)}"
            )
        return

    # Select UTXO(s)
    op_return_overhead = sum(10 + len(d.encode("utf-8")) for d in op_return_list)
    p2wsh_reserve = (43 + 330) if witness_data is not None else 0

    def required_for(n_inputs: int) -> int:
        vsize = (
            10
            + INPUT_VSIZE_ESTIMATE * n_inputs
            + op_return_overhead
            + p2wsh_reserve
            + 31
        )
        return max(1, int(fee_rate * vsize))

    try:
        if args.utxo_index:
            selected_utxos = [
                select_utxo(utxos, i, args.spend_unconfirmed) for i in args.utxo_index
            ]
        else:
            selected_utxos = select_utxos_for_amount(
                utxos, required_for, args.spend_unconfirmed
            )
    except IndexError as e:
        print(f"✗ Invalid UTXO index: {e}")
        return
    except ValueError as e:
        print(f"✗ {e}")
        return

    if len(selected_utxos) == 1:
        print(
            f"\n✓ Using UTXO: {selected_utxos[0]['txid']}:{selected_utxos[0]['vout']}"
        )
        print(f"  Amount: {selected_utxos[0]['value']} sats")
    else:
        print(f"\n✓ Using {len(selected_utxos)} UTXOs:")
        for u in selected_utxos:
            print(f"  • {u['txid']}:{u['vout']} ({u['value']} sats)")

    # Fetch previous transactions (one per unique txid)
    print("\n⌛ Fetching previous transaction(s)...")
    prev_txs: dict[str, Transaction] = {}
    for txid in {u["txid"] for u in selected_utxos}:
        prev_tx = utxo_mgr.fetch_transaction(txid)
        if not prev_tx:
            print(f"✗ Failed to fetch previous transaction {txid}")
            return
        prev_txs[txid] = prev_tx

    # Build and sign transaction
    print("\n⌛ Building transaction...")
    builder = OPReturnTransactionBuilder(wallet_mgr, fee_rate=fee_rate)

    # Convert all data strings to bytes
    op_return_data_list = (
        [d.encode("utf-8") for d in op_return_list] if op_return_list else []
    )

    # Display all OP_RETURN data
    if op_return_data_list:
        print(
            f"✓ Creating transaction with {len(op_return_data_list)} OP_RETURN output(s):"
        )
        total_data_size = 0
        for i, data in enumerate(op_return_data_list):
            print(f'  [{i + 1}] Data: "{op_return_list[i]}"')
            print(f"      Bytes: {data.hex()}")
            print(f"      Length: {len(data)} bytes")
            total_data_size += len(data)

        print(f"\n  Total OP_RETURN data size: {total_data_size} bytes")
    else:
        print("✓ Creating transaction without OP_RETURN data")

    if witness_data:
        print(f"✓ Witness data included: {len(witness_data)} bytes")

    # Warn about multiple OP_RETURN outputs
    if len(op_return_data_list) > 1:
        print(
            f"\n⚠️  WARNING: Transaction has {len(op_return_data_list)} OP_RETURN outputs"
        )
        print(
            "  Bitcoin Core's default policy rejects multiple OP_RETURN outputs (multi-op-return)"
        )
        print("  This is a STANDARDNESS rule, not a consensus rule.")
        print("\n  This transaction will NOT propagate on the standard network!")
        print("\n  To broadcast, you need a custom Bitcoin Core node with:")
        print("    -datacarriersize=<size>  (for total data size)")
        print("    -permitbaremultisig=1    (allows multiple OP_RETURN)")
        print("\n  Note: Most explorers and nodes will reject this transaction.")

    # Check size limits for each OP_RETURN
    max_data_size = 0
    if op_return_data_list:
        max_data_size = max(len(d) for d in op_return_data_list)
        if max_data_size > 80 and not args.allow_large_opreturn:
            print(
                f"\n✗ ERROR: One or more OP_RETURN outputs exceed 80 bytes (largest: {max_data_size} bytes)"
            )
            print(
                "\n  Bitcoin Core's default policy (-datacarriersize=80) rejects OP_RETURN >80 bytes"
            )
            print(
                "  Most nodes and services (including mempool.space) won't relay these transactions"
            )
            print("\n  Solutions:")
            print("    1. Shorten your messages to ≤80 bytes each")
            print("    2. Use --large flag (transaction may not broadcast)")
            print("    3. Broadcast to a node with higher -datacarriersize setting")
            return

        if max_data_size > 80:
            print(
                f"⚠️  WARNING: One or more OP_RETURN outputs exceed 80 bytes (largest: {max_data_size} bytes)"
            )
            print("  This transaction likely won't relay on standard nodes!")
            print(
                f"  You'll need to broadcast to a custom node with -datacarriersize={max_data_size} or higher"
            )

        if max_data_size > 10000:
            print(f"\n✗ ERROR: OP_RETURN data is too large ({max_data_size} bytes)")
            print("  Maximum reasonable size is around 10KB")
            return

    tx_inputs: list[dict] = [
        {
            "txid": u["txid"],
            "vout": u["vout"],
            "value": u["value"],
            "prev_tx": prev_txs[u["txid"]],
        }
        for u in selected_utxos
    ]
    tx = builder.create_transaction_multi(
        tx_inputs, op_return_data_list, witness_data=witness_data
    )

    print("⌛ Signing transaction...")
    final_tx = builder.sign_transaction_multi(
        tx,
        [inp["prev_tx"].vout[inp["vout"]] for inp in tx_inputs],
    )

    print("\n" + "=" * 80)
    print("✓ Transaction created successfully!")
    print("=" * 80)

    # Dry run: show the full breakdown instead of broadcasting
    if args.dry_run:
        print("\n🔍 Dry run - transaction was NOT broadcast:")
        for line in describe_transaction(
            final_tx,
            network=args.network,
            prev_outputs=[inp["prev_tx"].vout[inp["vout"]] for inp in tx_inputs],
        ):
            print(f"  {line}")
        print("\n  Re-run without --dry-run (add -x) to broadcast.")
        return

    tx_hex = final_tx.to_string()
    print(f"\nTransaction Hex:\n{tx_hex}")
    print("\n" + "=" * 80)

    # Broadcast if requested
    if args.broadcast or args.electrum or args.rpc_url or args.rpc_user:
        if not confirm_mainnet_broadcast(args.network, args.yes):
            print("Broadcast cancelled")
            return
        # Determine broadcast method
        use_rpc = args.rpc_url or args.rpc_user

        if args.electrum and not use_rpc:
            txid = broadcast_via_electrum(
                ElectrumClient.parse_url(args.electrum), tx_hex
            )
            if txid:
                print("\n  View on mempool.space:")
                print(f"  {tx_url(args.network, txid)}")
        elif use_rpc:
            # Broadcast to local Bitcoin Core node via RPC
            print("\n⌛ Broadcasting transaction to Bitcoin Core RPC...")

            # Build RPC URL
            port: int = args.rpc_port or DEFAULT_RPC_PORTS[args.network]
            if args.rpc_url:
                rpc_url = args.rpc_url
            else:
                # Construct from components
                if not args.rpc_user or not args.rpc_password:
                    print("✗ ERROR: RPC user and password required")
                    print(
                        "  Use --rpc-user and --rpc-password, or provide full --rpc-url"
                    )
                    return

                rpc_url = (
                    f"http://{args.rpc_user}:{args.rpc_password}@{args.rpc_host}:{port}"
                )

            try:
                # Make RPC call to sendrawtransaction
                rpc_payload = {
                    "jsonrpc": "1.0",
                    "id": "bitcoin-ops",
                    "method": "sendrawtransaction",
                    "params": [tx_hex],
                }

                response = http.post(rpc_url, json=rpc_payload, timeout=10)

                if response.status_code == 200:
                    result = response.json()

                    if result.get("error"):
                        print(f"\n✗ RPC error: {result['error']}")

                        # Provide helpful error messages
                        error_msg = str(result["error"])
                        if "bad-txns-inputs-missingorspent" in error_msg:
                            print("  This usually means the UTXO was already spent")
                        elif "min relay fee" in error_msg:
                            print("  Transaction fee is too low, increase --fee-rate")
                        elif (
                            "scriptpubkey" in error_msg
                            or "mandatory-script-verify-flag" in error_msg
                        ):
                            print(
                                "  Script validation failed - check OP_RETURN data size"
                            )
                    else:
                        txid = result.get("result", "")
                        print("\n✓ Transaction broadcast successful via RPC!")
                        print(f"  TXID: {txid}")
                        print("\n  View on mempool.space:")
                        print(f"  {tx_url(args.network, txid)}")
                else:
                    print("\n✗ RPC request failed!")
                    print(f"  Status code: {response.status_code}")
                    print(f"  Response: {response.text}")

            except RequestsConnectionError:
                print("\n✗ Connection error: Could not connect to Bitcoin Core RPC")
                print(
                    f"  URL: {rpc_url.replace(args.rpc_password if args.rpc_password else '', '****') if args.rpc_password else rpc_url}"
                )
                print("\n  Make sure:")
                print("    1. Bitcoin Core is running")
                print("    2. RPC server is enabled (server=1 in bitcoin.conf)")
                print("    3. Credentials are correct")
                print(f"    4. RPC port is correct ({port})")

            except RequestException as e:
                print(f"\n✗ Network error during RPC broadcast: {e}")

        else:
            # Broadcast to mempool.space
            print("\n⌛ Broadcasting transaction to mempool.space...")

            broadcast_url = utxo_mgr.broadcast_url

            try:
                response = http.post(broadcast_url, data=tx_hex, timeout=10)

                if response.status_code == 200:
                    txid = response.text.strip()
                    print("\n✓ Transaction broadcast successful!")
                    print(f"  TXID: {txid}")

                    print("\n  View on mempool.space:")
                    print(f"  {tx_url(args.network, txid)}")
                else:
                    print("\n✗ Broadcast failed!")
                    print(f"  Status code: {response.status_code}")
                    print(f"  Response: {response.text}")

                    # Try to parse error message
                    try:
                        error_msg = response.text
                        if "scriptpubkey" in error_msg.lower():
                            print(
                                "\n  This error usually means the OP_RETURN data is too large (>80 bytes)"
                            )
                            print(f"  Largest OP_RETURN is {max_data_size} bytes")
                    except Exception:
                        pass

            except RequestException as e:
                print(f"\n✗ Network error during broadcast: {e}")
    else:
        # Show manual broadcast instructions
        if is_testnet(args.network):
            print("\n📡 Broadcast options:")
            print("   • Run with -x to use mempool.space")
            print("   • Run with --electrum HOST[:PORT] to use an Electrum server")
            print("   • Run with --rpc-user/--rpc-password to use local Bitcoin Core")
            print(f"   • Or manually paste hex at: {push_url(args.network)}")
        else:
            print("\n⚠️  MAINNET TRANSACTION - Verify carefully before broadcasting!")
            print("\n📡 Broadcast options:")
            print("   • Run with -x to use mempool.space")
            print("   • Run with --electrum HOST[:PORT] to use an Electrum server")
            print("   • Run with --rpc-user/--rpc-password to use local Bitcoin Core")
            print(f"   • Or manually paste hex at: {push_url(args.network)}")


if __name__ == "__main__":
    main()
