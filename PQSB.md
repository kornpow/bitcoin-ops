# Post-Quantum Bitcoin (PQSB) Guide

bitcoin-ops can create, fund, spend, and inspect **Practical Quantum Safe Bitcoin**
(PQSB) vaults — a hash-based, quantum-resistant locking scheme by
[Espresso Systems](https://github.com/EspressoSystems/PQSB) that works on
Bitcoin **today, with no fork**.

> ⚠️ **PQSB is experimental and unaudited.** Espresso's own warning: *"Do not
> trust it with coins you cannot afford to lose."* Test-limit locks have
> essentially **no** forgery resistance — dust amounts on test networks only.

---

## How PQSB works (30-second version)

- **Locking**: your coins go into a normal P2WSH output whose script holds a
  pool of 79–90 hash commitments (HASH160 of one-time ECDSA "openings"),
  picks them by index at spend time, and ends with an ordinary key +
  `OP_CHECKSIG`.
- **The quantum-safe part**: the spend proves ownership with one-time secrets
  checked only by hash comparisons — no reusable public key is exposed on
  chain before you move the coins.
- **The puzzle**: the signer grinds the transaction **locktime** (~1985–2002
  range) until every position's BIP-143 digest lands where one of the secret
  openings has exactly the required signature length. That grind is the
  "signature"; at 80 bits it's ~2^31.8 tries (≈1 s on an RTX 5090, ≈72 s on an
  M3 GPU, seconds-to-minutes on CPU at lower levels).
- **Relay**: SegWit PQSB spends fit standard P2WSH limits (~1,061 vB), so
  **any node relays them** — mempool.space, your Electrum server, everything
  works. (Espresso's *Legacy* PQSB mode does NOT relay; bitcoin-ops only
  supports the SegWit mode.)

Paper: [`Paper/introspection-pqsb.pdf`](https://github.com/EspressoSystems/PQSB/blob/main/Paper/introspection-pqsb.pdf)

---

## One-time setup

bitcoin-ops does **not** vendor Espresso's code (their repo has no license
file). It imports the stdlib-only `qsb2` package from a clone on disk:

```bash
git clone https://github.com/EspressoSystems/PQSB.git ~/PQSB
```

That's it — no build needed for test-limit locks (pure-Python solver).
For **real security levels** you also want their C/GPU solver:

```bash
cd ~/PQSB/pqai-btc-everything/implementation-app
solver/build.sh        # CPU build; Metal on Apple silicon; CUDA if nvcc present
```

bitcoin-ops finds the clone via `--pqsb-dir PATH`, the `PQSB_DIR` environment
variable, or the default `~/PQSB`.

---

## The full workflow (testnet4 example)

```bash
# 0. Make sure the wallet has coins
uv run bitcoin-ops --network test4 --check-balance
#    No coins? https://mempool.space/testnet4/faucet

# 1. Create a PQSB vault AND fund it with 5,000 sats (one command)
uv run bitcoin-ops --network test4 \
    --pqsb-lock --pqsb-level 80 --pqsb-test-limits \
    --amount 5000 --fee-rate 2 -x \
    --pqsb-lock-file my-vault.json

#    → writes my-vault.json (SECRETS - keep it safe, 0600 perms)
#    → prints the vault's funding address
#    → funds it from your wallet and broadcasts

# 2. (Optional) watch the funding confirm
curl -s https://mempool.space/testnet4/api/tx/<funding-txid> | jq .status

# 3. Spend the vault back to your wallet
uv run bitcoin-ops --network test4 \
    --pqsb-spend my-vault.json -x

#    Still unconfirmed? Add --spend-unconfirmed:
uv run bitcoin-ops --network test4 \
    --pqsb-spend my-vault.json -x --spend-unconfirmed

# 4. Verify the spend on-chain
uv run bitcoin-ops --network test4 --decode <spend-tx-hex>
#    → labels it "PQSB SegWit lock" and shows the witness structure
```

### Deterministic vaults (seed mode)

Pass `--pqsb-seed` and vault secrets derive from a seed file instead of
one-off randomness — the vault file becomes a *cache* of the derivation:

```bash
# First use: creates ~/.bitcoin-ops/pqsb-seed (0600) if missing, derives vault #0
uv run bitcoin-ops --network test4 --pqsb-lock --pqsb-level 80 --pqsb-seed \
    --amount 5000 -x --pqsb-lock-file vaults/my-seed-vault.json

# Next vault: index auto-advances (next unused for this seed)
uv run bitcoin-ops --network test4 --pqsb-lock --pqsb-level 80 --pqsb-seed -x

# Deleted the file? Re-derive vault #k from the seed alone:
uv run bitcoin-ops --network test4 --pqsb-lock --pqsb-level 80 --pqsb-seed \
    --pqsb-vault-index 0
```

How it works: the vault's three secret ingredients (the cell permutation, the
>2^200-value offset in each cell, the ordinary key) derive via HMAC-SHA256
from `seed + purpose + vault index` — the same trick as BIP32 addresses.
Cell spacing (>2L apart) is structural, so the paper's security bounds are
unaffected. Vault files carry `derived`, `vault_index`, and a non-secret
`seed_fp` fingerprint so the next-index scan can match files to seeds.

Trade-off is the standard HD one: **the seed protects every vault** — back
it up once (steel plate friendly), and keep it separate from your main
spending phrase since PQSB secrets get published at spend time.

### Spent to someone else?

```bash
uv run bitcoin-ops --network test4 \
    --pqsb-spend my-vault.json --to tb1q... -x
```

### Broadcast through your own infrastructure

```bash
uv run bitcoin-ops --network test4 \
    --pqsb-spend my-vault.json -x --electrum electrum.blockstream.info:60001
```

### Dry run (build + solve + model-check, no broadcast)

```bash
uv run bitcoin-ops --network test4 --pqsb-spend my-vault.json --dry-run
uv run bitcoin-ops --network test4 \
    --pqsb-lock --pqsb-level 80 --pqsb-test-limits --amount 5000 --dry-run
```

---

## All PQSB flags

```
--pqsb-lock               Create a PQSB vault (fund it by adding --amount SATS)
--pqsb-spend LOCKFILE     Spend a funded vault (add --to ADDR to redirect payout)
--pqsb-level N            Classical forgery target in bits (default 80)
--pqsb-test-limits        Fast pure-Python signing, almost NO security (testnet only)
--pqsb-python-solver      Force the pure-Python solver (slow at real levels)
--pqsb-dir PATH           Clone of EspressoSystems/PQSB (default ~/PQSB or $PQSB_DIR)
--pqsb-lock-file PATH     Vault file location (default pqsb-vault-<level>.json)
--amount SATS             Amount to lock (used with --pqsb-lock)
--to ADDR                 Payout address (used with --pqsb-spend)
```

Environment: `PQSB_DIR` — where the PQSB clone lives.

### Storing vault files

The vault file is the wallet — plaintext secrets, one file per payment. Keep
them somewhere durable and back them up like keys; `vaults/` in this repo is
gitignored for that purpose:

```bash
uv run bitcoin-ops --network test4 --pqsb-lock … --pqsb-lock-file vaults/my-vault.json
```

Losing the file loses the coins — there is no seed-phrase recovery.

---

## Security levels (SegWit PQSB, from Espresso's tables)

| level | script | tries to sign | RTX 5090 | MacBook M3 (GPU) |
|---|---|---|---|---|
| 64  | 1,985 B | 2^15.8 | <1 s | <1 s |
| 72  | 1,985 B | 2^23.8 | <1 s | <1 s |
| 80  | 1,985 B | 2^31.8 | <1 s | ~73 s |
| 87  | 2,176 B | 2^37.8 | 59 s | ~77 min |
| 88  | 1,985 B | 2^39.8 | 4 min | ~5.2 h |
| 95  | 2,176 B | 2^45.8 | 4.2 h | ~14 days |

- Signing at real levels **requires the built solver** (GPU or CPU). Without
  it, only `--pqsb-test-limits` locks are signable (pure Python, instant).
- The forgery window is only until the spend's **first confirmation**
  (~10 min). Unspent coins have ~150-bit protection.
- Espresso's paper suggests keeping ≤ ~30,000 BTC per address at 91 bits —
  scale your level to your value.
- Every spend consumes the vault: one lock = one payment. Each new payment
  needs a fresh vault (bitcoin-ops enforces this via the `spent_by` field).

### The signing-time lattice (measured here)

Signature (DER) lengths are quantized to whole bytes, and each byte of
"shortness" budget across the positions moves the work by **8 bits** — so the
achievable rungs are far apart. Measured on a MacBook M3 with `search_metal`
at **~115M tries/s** (Espresso's M3 benchmark: 51.2M/s):

| layout (limits, n/h/k) | tries | measured time |
|---|---|---|
| `(56, 8×59)`, 79/9/4 | 2^31.8 | **19–91 s** (3 real vaults: 19 s, 29 s, 91 s) |
| `(55, 7×59)`, 88/8/6 — level 87 | 2^37.8 | ~34.5 min |
| `(55, 8×59)`, 79/9/4 — level 88 | 2^39.8 | ~2.2 h |
| `(55, 58, 6×59)`, 88/8/6 — level 95 | 2^45.8 | ~2.5 days |

**There is no layout between ~30 s and ~34.5 min** — custom limit tuples
always land on the same rungs, because the work moves in whole 8-bit steps.
Pick a rung, not a number in between.

---

## Live results (this repo, testnet4)

Three real level-80 vaults, all solved on one MacBook's GPU with `search_metal`:

| vault | funding tx | spend tx | grind |
|---|---|---|---|
| #1 | `59cab11148a1…c466b4ab` | `4267e25e8d82…f64ea774c6` | 3.33 B tries / 29 s |
| #2 | `b31341919c8d…2c981e8` | `6d185c17dea2…58cffa` | 2.54 B tries / 19 s |
| #3 | `efa51dd3e274…2bf2d403` | `0a495aa069ce…1d00ee2` | 10.88 B tries / 91 s |

Plus one **test-limit** demo vault (pure-Python solver, 85 tries — no security,
mechanics only): funding `c6a06c1cf8b9…b53915a`, spend
`c341c87b2c99…a234ed1`, spent while the funding was still unconfirmed.

One **level-87 vault remains locked** with its funding at
`6735768ce0de…1f372c` (5,000 sats) — waiting on a deliberate ~35-minute GPU
grind. Reminder of the trust model: the vault JSON file *is* the wallet —
lose it and the coins are unrecoverable.

---

## How bitcoin-ops detects PQSB transactions

`--decode`, `--dry-run`, and the history view recognize PQSB on-chain:

- **Lock script fingerprint**: ≥20 leading 20-byte commitment pushes,
  `OP_ROLL`/`OP_PICK` pool management, ≥4 `OP_CHECKSIGVERIFY` separated by
  `OP_CODESEPARATOR`, ending in a pubkey push + `OP_CHECKSIG`.
- **Spend witness**: ≥10 items, DER signature first, the ~2 KB lock script
  last, with (T, A, opening, B, index) groups between.
- **Locktime**: values in 500,000,000 … 1,073,741,823 are flagged as
  *"in PQSB grind window"* (~1985–2002 timestamps).

Validated against Espresso's real mainnet spend
`aa73b4816285c47069c989753a756c0afe24924a7140fd4456d8c1459e3bc8b7`
(block 978,456, level 80): 90 commitments, 10 positions, 52 witness items.

---

## Proven end-to-end (testnet4, this repo)

| step | txid |
|---|---|
| vault funding (5,000 sats) | `c6a06c1cf8b966fff7848539073ea67c4d24068be01fd5584b8d2aac1b53915a` |
| PQSB spend (puzzle solved in 85 tries, spent while funding was unconfirmed) | `c341c87b2c9942e5cba99d457aa24258fe8902a0ae5149f1d44be7c22a234ed1` |

The spend was accepted by mempool.space — confirming SegWit PQSB spends
propagate under standard relay rules.

---

## Troubleshooting

**"PQSB implementation not found"** — clone the repo (see setup) and pass
`--pqsb-dir` or set `PQSB_DIR`.

**"No PQSB solver found"** — you're spending a real-level lock. Build the
solver in the clone (`solver/build.sh`) or use `--pqsb-test-limits` locks
with `--pqsb-python-solver`.

**"No confirmed funding UTXO found"** — the funding transaction hasn't
confirmed yet. Wait, or add `--spend-unconfirmed`.

**"This lock already has a spend"** — a PQSB vault is single-use. Delete the
vault file and create a fresh one with `--pqsb-lock`.

**"fee of N sats leaves too little to pay out"** — the lock amount must cover
the fee (~2,122 sats at 2 sat/vB for a 1,061 vB spend) plus the 330-sat dust
payout. Lock at least ~2,500 sats.

**"more than 201 operations"** (from qsb2, when creating a vault) — the
limits/positions/pins combination pushes the script past Bitcoin's 201-op
limit. Stick to Espresso's level table or the layouts in the lattice above.

## A vault left locked

A funded, unspent vault is deliberately "locked away": the coins sit in the
P2WSH output, spendable only by solving the puzzle with the secrets in the
vault file. Practical notes:

- The file is the wallet. Back it up like a key (it holds plaintext secrets).
- The spend grind time depends only on the level, not on how long the coins
  sat locked. A vault from months ago costs the same ~34.5 min (level 87) to
  open today.
- Coins at rest (unspent) keep ~150-bit protection regardless of level — the
  level only guards the ~10-minute spend window.
