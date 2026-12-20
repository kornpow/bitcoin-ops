# Bitcoin OP_RETURN Transaction Creator

A Python tool for creating and signing Bitcoin transactions with OP_RETURN outputs on testnet (or mainnet). This project uses the `embit` library for Bitcoin operations and is managed with the `uv` package manager.

## Features

- 🔑 **Automatic Key Management**: Generates and (in)-securely stores a Bitcoin private key on first run
- 💰 **Automatic UTXO Discovery**: Fetches available UTXOs from your wallet using mempool.space API
- 📜 **Transaction History**: View all historical OP_RETURN transactions from your wallet
- 📝 **Custom OP_RETURN Data**: Embed any text data into the Bitcoin blockchain
- ⚙️ **Configurable Fee Rates**: Set custom fee rates in sat/vB
- 🔒 **Segwit Support**: Uses P2WPKH (native segwit) addresses for lower fees
- 💸 **Dust Limit Handling**: Automatically handles change outputs below dust limit
- 🧪 **Testnet & Mainnet Support**: Safe testing on testnet (3 & 4) before using mainnet
- 📡 **Multiple Broadcast Methods**: mempool.space API, Electrum server, local Bitcoin Core RPC, or manual
- 🛡️ **Post-Quantum Vaults (PQSB)**: Lock and spend coins with hash-based quantum-resistant signatures ([PQSB.md](PQSB.md))
- 🌱 **Deterministic PQSB vaults**: derive every vault from one seed file — vault JSONs become re-generable caches
- 🔧 **Large OP_RETURN Support**: Bypass 80-byte limit with local node configuration
- 🛑 **Mainnet Broadcast Guard**: Requires explicit confirmation before any mainnet broadcast

## Requirements

- Python 3.13+
- `uv` package manager
- Dependencies: `embit`, `requests`

## Installation

1. **Clone the repository** (or download the files):
   ```bash
   git clone <your-repo-url>
   cd bitcoin-ops
   ```

2. **Install dependencies with uv**:
   ```bash
   uv sync
   ```

## Quick Start

### 1. Generate Wallet and Check Balance

On first run, the script will automatically generate a new Bitcoin private key and save it to `wallet.key`:

```bash
   uv run bitcoin-ops --check-balance
```

This will:
- Generate a new private key (saved to `wallet.key` with restricted permissions)
- Display your testnet address
- Check for available UTXOs and show your balance

**⚠️ IMPORTANT**: The `wallet.key` file contains your private key. Keep it secure and never share it!

### 2. Get Testnet Coins

Visit a Bitcoin testnet faucet and send some coins to your address:
- <https://testnet-faucet.mempool.co/>
- <https://coinfaucet.eu/en/btc-testnet/>
- <https://bitcoinfaucet.uo1.net/>

### 3. Create an OP_RETURN Transaction

Once you have funds, create a transaction with custom data:

```bash
uv run bitcoin-ops --data "Remember Me --- Bitcoin Ops"
```

This will:
- Fetch your available UTXOs
- Create a transaction with an OP_RETURN output containing your data
- Add a change output to return remaining funds to your wallet
- Sign the transaction
- Display the transaction hex for broadcasting

### 4. Broadcast the Transaction

**Option A: Using a Web Service**

Copy the transaction hex and paste it at:
- Testnet: <https://mempool.space/testnet/tx/push>
- Mainnet: <https://mempool.space/tx/push>

**Option B: Using a Local Bitcoin Node**

If you're running a local Bitcoin node, broadcast directly using `bitcoin-cli`:
```bash
bitcoin-cli sendrawtransaction <transaction_hex>
```

For testnet:
```bash
bitcoin-cli -testnet sendrawtransaction <transaction_hex>
```

## Usage Examples

### Check wallet balance
```bash
uv run bitcoin-ops --check-balance
```

### View historical OP_RETURN transactions
```bash
uv run bitcoin-ops --history
```

### Create OP_RETURN with custom data
```bash
uv run bitcoin-ops --data "Hello Bitcoin!"
```

### Automatically broadcast to mempool.space
```bash
uv run bitcoin-ops --data "GM Bitcoin!" --broadcast
```

### Broadcast to local Bitcoin Core node
```bash
# Using separate credentials
uv run bitcoin-ops --data "My message" --rpc-user myuser --rpc-password mypass

# Using full RPC URL
uv run bitcoin-ops --data "My message" --rpc-url http://user:pass@localhost:18332

# Custom host and port
uv run bitcoin-ops --data "My message" --rpc-user myuser --rpc-password mypass --rpc-host 192.168.1.100 --rpc-port 18332
```

### Use a specific UTXO (if you have multiple)
```bash
uv run bitcoin-ops --data "My message" --utxo-index 0
```

### Set custom fee rate (sat/vB)
```bash
uv run bitcoin-ops --data "Important data" --fee-rate 3
```

### Use custom wallet file
```bash
# Specify a custom wallet file location
uv run bitcoin-ops --wallet-file my-wallet.key --data "Hello!"

# Use a wallet in a different directory (supports ~ expansion)
uv run bitcoin-ops --wallet-file ~/.bitcoin-wallets/testnet.key --check-balance

# Use environment variable for wallet location
export BITCOIN_OPS_WALLET=~/wallets/testnet.key
uv run bitcoin-ops --check-balance
```

**Note**: The wallet file path supports:
- Relative paths (e.g., `wallet.key`, `wallets/my-wallet.key`)
- Absolute paths (e.g., `/home/user/wallets/my-wallet.key`)
- Tilde expansion (e.g., `~/my-wallet.key`)
- Environment variable override via `BITCOIN_OPS_WALLET`
- Parent directories are automatically created with secure permissions (0700)

### Use mainnet (⚠️ BE CAREFUL!)
```bash
uv run bitcoin-ops --network main --data "Mainnet data" --fee-rate 5
```

### Use testnet4
```bash
uv run bitcoin-ops --network test4 --check-balance
```

Testnet4 wallets use the same `tb1...` address format; get coins from the built-in faucet: <https://mempool.space/testnet4/faucet>

### Broadcast via your own Electrum server
```bash
# Default port 50001 (mainnet Fulcrum/electrs); testnet3 servers usually use 51001
uv run bitcoin-ops --data "My message" -x --electrum 192.168.1.50:50001

# testnet4 via a public electrs instance
uv run bitcoin-ops --network test4 --data "hello testnet4" -x --electrum electrum.blockstream.info:60001
```

### Inspect without broadcasting
```bash
# Full breakdown of a transaction you're about to send (build + sign, no broadcast)
uv run bitcoin-ops --data "My message" --dry-run

# Decode any raw transaction hex (no wallet required)
uv run bitcoin-ops --decode 020000000001010c4e54...
```

### Automatic fee estimation
```bash
# Derive the fee rate from the network (~30 min confirmation target)
uv run bitcoin-ops --data "My message" --fee-rate auto -x

# With an Electrum server, the estimate comes from your own node
uv run bitcoin-ops --data "My message" --fee-rate auto --electrum 192.168.1.50:50001
```

### Combine multiple UTXOs
```bash
# Automatic selection: picks the fewest, largest confirmed UTXOs that cover the fee
uv run bitcoin-ops --data "My message" -x

# Or pick UTXOs explicitly by index (repeat the flag to combine)
uv run bitcoin-ops --data "My message" --utxo-index 0 --utxo-index 2 -x
```

## Command-Line Options

```
Options:
  --wallet-file PATH           Path to wallet key file (default: wallet.key, supports ~ expansion)
  --network {test,test4,main}  Bitcoin network: testnet3, testnet4, or mainnet (default: test)
  --data TEXT                  Data to include in OP_RETURN output
  --fee-rate RATE              Fee rate in sat/vB (default: 2.0; 'auto' derives it from the network)
  --check-balance              Check wallet balance and available UTXOs
  --history                    Show all historical OP_RETURN transactions
  --utxo-index INT             Index of UTXO to spend (repeatable to combine several; default: automatic)
  --spend-unconfirmed          Allow spending unconfirmed UTXOs (may trigger RBF replacement rules)
  --dry-run                    Build and sign but do NOT broadcast; print a full transaction breakdown
  --decode HEX                 Decode raw transaction hex and show its contents (no wallet needed)
  --allow-large-opreturn       Allow OP_RETURN data >80 bytes (may not relay)
  --broadcast                  Automatically broadcast to mempool.space
  --electrum HOST[:PORT]       Broadcast via an Electrum server (default port 50001)
  --rpc-url RPC_URL            Bitcoin Core RPC URL (http://user:pass@host:port)
  --rpc-user RPC_USER          Bitcoin Core RPC username
  --rpc-password RPC_PASSWORD  Bitcoin Core RPC password
  --rpc-host RPC_HOST          Bitcoin Core RPC host (default: localhost)
  --rpc-port RPC_PORT          Bitcoin Core RPC port (8332 mainnet, 18332 testnet3, 48332 testnet4)
  --rpc-only                   Use ONLY RPC (scantxoutset, no external API)
  -h, --help                   Show help message
```

**Environment Variables:**
- `BITCOIN_OPS_WALLET`: Path to wallet file (overrides `--wallet-file`)
- `BITCOIN_OPS_API_URL`: Base URL for a mempool-compatible API (overrides the network default)

## Provider Configuration

By default, `bitcoin-ops` uses mempool.space for address and transaction data. Use `--api-url` or `BITCOIN_OPS_API_URL` to select another mempool-compatible endpoint. Bitcoin Core RPC remains available through `--rpc-url` or the RPC credential flags.

The Python provider API lives in `bitcoin_ops.providers.BlockchainProvider`; `UTXOManager` remains as a compatibility alias.

## Broadcasting Options

The tool supports three ways to broadcast your transaction:

### 1. mempool.space API (easiest)
```bash
uv run bitcoin-ops --data "My message" --broadcast
```
- No setup required
- Works immediately
- Limited to 80-byte OP_RETURN for standard relay

### 2. Local Bitcoin Core RPC
```bash
uv run bitcoin-ops --data "My message" --rpc-user myuser --rpc-password mypass
```
- Requires Bitcoin Core running locally
- Can handle larger OP_RETURN with custom `-datacarriersize`
- More privacy (doesn't expose transaction to third party)
- Full control over relay policy

### 3. Manual broadcast
Copy the transaction hex from the output and paste it at:
- Testnet: https://mempool.space/testnet/tx/push
- Mainnet: https://mempool.space/tx/push

**Tip:** Use the `--broadcast` flag to automatically broadcast to mempool.space API instead of manual copy/paste.

### Bitcoin Core RPC Setup

Bitcoin Core supports two authentication methods for RPC:

#### Option 1: Cookie Authentication (Default - Easiest)

If you're running Bitcoin Core with default settings, it uses cookie-based authentication. The cookie file contains auto-generated credentials.

**For Testnet:**
```bash
# Extract the cookie password once (Linux/macOS)
COOKIE_PASS=$(cut -d: -f2 ~/.bitcoin/testnet3/.cookie)

# Or on macOS with alternative path
COOKIE_PASS=$(cut -d: -f2 ~/Library/Application\ Support/Bitcoin/testnet3/.cookie)

# Now use it for your transactions
uv run bitcoin-ops --data "Your message" --rpc-user "__cookie__" --rpc-password "$COOKIE_PASS"
```

**Cookie file locations:**
- **Linux**: `~/.bitcoin/testnet3/.cookie` (testnet) or `~/.bitcoin/.cookie` (mainnet)
- **macOS**: `~/Library/Application Support/Bitcoin/testnet3/.cookie` (testnet) or `~/Library/Application Support/Bitcoin/.cookie` (mainnet)
- **Windows**: `%APPDATA%\Bitcoin\testnet3\.cookie` (testnet) or `%APPDATA%\Bitcoin\.cookie` (mainnet)

The cookie file format is `__cookie__:long_random_hex_string`. The username is always `__cookie__` and the password is the part after the colon.

**Note**: The cookie file is only present while Bitcoin Core is running and changes on each restart.

#### Option 2: Username/Password Authentication

For a persistent setup, add credentials to your `bitcoin.conf`:

```conf
server=1
rpcuser=yourusername
rpcpassword=yourpassword
rpcallowip=127.0.0.1

# Optional: increase OP_RETURN limit (default is 80)
datacarriersize=1000
```

**Config file locations:**
- **Linux**: `~/.bitcoin/bitcoin.conf`
- **macOS**: `~/Library/Application Support/Bitcoin/bitcoin.conf`
- **Windows**: `%APPDATA%\Bitcoin\bitcoin.conf`

Then restart Bitcoin Core and use:
```bash
uv run bitcoin-ops --data "Your data" --rpc-user yourusername --rpc-password yourpassword
```

### Bitcoin Core Mempool Policy Configuration

These configuration options control how your Bitcoin Core node handles OP_RETURN transactions and mempool relay policies:

#### Non-Standard Transaction Policy Options

```conf
# Enable or disable relaying of OP_RETURN transactions (default: 1)
datacarrier=1

# Maximum size of OP_RETURN data in bytes (default: 80)
# Increase this to relay/accept larger OP_RETURN transactions
datacarriersize=1000

# Allow relaying bare multisig outputs (default: 1)
# Bare multisig = multisig not wrapped in P2SH/P2WSH
# This is necessary to have multiple op-returns in a single txn
permitbaremultisig=1

# Allow relaying non-standard transactions (default: 0 on mainnet, 1 on testnet)
# Includes large OP_RETURN, unusual script types, etc.
# Only affects relay, not mining policy
acceptnonstdtxn=1
```

**Key Points:**
- **Standard relay limit**: By default, most testnet nodes relay OP_RETURN up to 80 bytes
- **Local node benefits**: With a local node, you can increase `datacarriersize` to handle larger data
- **Network propagation**: Transactions >80 bytes may not propagate well across the network
- **Mining**: Even with custom settings, miners still control what gets into blocks

#### General Mempool Options

```conf
# Maximum mempool size in MB (default: 300)
maxmempool=500

# Minimum relay transaction fee in BTC/kB (default: 0.00001)
minrelaytxfee=0.00001

# Enable full Replace-By-Fee (default: 0)
mempoolfullrbf=1

# Reject transactions with high fees (spam protection, default: 0)
blockmaxweight=3996000
```

#### Complete Example Configuration

Here's a recommended `bitcoin.conf` for OP_RETURN development:

```conf
# Basic RPC setup
server=1
rpcuser=yourusername
rpcpassword=yourpassword
rpcallowip=127.0.0.1

# Non-standard transaction policy
datacarrier=1
datacarriersize=1000
permitbaremultisig=1
acceptnonstdtxn=1

# Mempool settings
maxmempool=500
minrelaytxfee=0.00001

# For testnet
testnet=1
```

**After changing `bitcoin.conf`:**
1. Save the file
2. Restart Bitcoin Core completely
3. Verify settings: `bitcoin-cli getmempoolinfo`

#### Runtime Commands

You can also check current mempool policy at runtime:

```bash
# Check mempool information
bitcoin-cli getmempoolinfo

# Check network info (includes relay fees)
bitcoin-cli getnetworkinfo

# Test if a transaction would be accepted (without actually broadcasting)
bitcoin-cli testmempoolaccept '["<hex_transaction>"]'
```

## How It Works

### Key Generation and Storage

1. **First Run**: When you run the script for the first time, it:
   - Generates a secure 256-bit random private key using `os.urandom(32)`
   - Converts the key to WIF (Wallet Import Format) for storage
   - Saves the WIF to `wallet.key` with restricted file permissions (0600)
   - Derives the public key and P2WPKH address

2. **Subsequent Runs**: The script loads the existing private key from `wallet.key`

### Transaction Creation

1. **UTXO Discovery**: Fetches available UTXOs from mempool.space API
2. **Transaction Building**:
   - Creates a transaction with one input (selected UTXO)
   - Adds OP_RETURN output with your custom data (value = 0)
   - Calculates fee based on estimated transaction size and fee rate
   - Adds change output if remaining amount is above dust limit (546 sats)
3. **Signing**: Uses PSBT (Partially Signed Bitcoin Transaction) to sign the transaction
4. **Output**: Provides the final transaction hex for broadcasting

### Fee Calculation

The script estimates transaction size based on:
- Base overhead: ~10 bytes
- P2WPKH input: ~68 vbytes
- OP_RETURN output: ~10 + data length bytes
- Change output: ~31 vbytes (P2WPKH)

Fee = estimated_vsize × fee_rate (sat/vB)

## File Structure

```
bitcoin-ops/
├── main.py           # Main script with all functionality
├── wallet.key        # Your private key (generated on first run, DO NOT COMMIT!)
├── pyproject.toml    # UV project configuration
├── uv.lock           # Locked dependencies
├── SECURITY.md       # Vulnerability reporting and operational security policy
└── README.md         # This file
```

## Security Notes

⚠️ **IMPORTANT SECURITY CONSIDERATIONS**:

1. **Private Key Storage**: The `wallet.key` file contains your private key in WIF format. Anyone with access to this file can spend your funds.

2. **File Permissions**: The script automatically sets restrictive permissions (0600) on `wallet.key` to prevent unauthorized access.

3. **Version Control**: Never commit `wallet.key` to git! The `.gitignore` file should include:
   ```
   wallet.key
   *.key
   ```

4. **Testnet vs Mainnet**: Always test on testnet first. Mainnet transactions involve real money!

5. **Backup**: Keep a secure backup of your `wallet.key` file if it contains funds you care about.

See [SECURITY.md](SECURITY.md) for vulnerability reporting and additional operational guidance.

For post-quantum vaults (PQSB), see [PQSB.md](PQSB.md).

## Troubleshooting

### "No UTXOs found"
- Make sure you've sent testnet coins to your address
- Wait for at least one confirmation
- Check the address on a block explorer: `https://mempool.space/testnet/address/YOUR_ADDRESS`

### "Error fetching UTXOs"
- Check your internet connection
- The mempool.space API might be temporarily unavailable
- Try again in a few moments

### "Change amount is below dust limit"
- Your UTXO is too small to cover the fee and leave change
- Get more testnet coins or use a larger UTXO
- The entire UTXO will be used as fee (except the OP_RETURN output)

### "OP_RETURN data is >80 bytes"
- While Bitcoin allows larger OP_RETURN data, the standard limit is 80 bytes
- Some nodes might not relay transactions with larger OP_RETURN outputs
- Consider using shorter data or splitting across multiple transactions

## Technical Details

### Libraries Used

- **embit**: Bitcoin library for Python providing transaction building, signing, and key management
- **requests**: HTTP library for API calls to mempool.space

### Address Type

The script uses **P2WPKH (Pay to Witness Public Key Hash)**, also known as native segwit:
- Addresses start with `tb1` (testnet) or `bc1` (mainnet)
- Lower transaction fees compared to legacy addresses
- Better privacy and efficiency

### Transaction Structure

Example transaction structure:
```
Version: 2
Inputs: 1
  - Previous TXID: <utxo_txid>
  - Output Index: <vout>
  - Witness: <signature> <pubkey>
Outputs: 2
  - OP_RETURN: <your_data> (value: 0)
  - Change: <your_address> (value: input - fee)
Locktime: 0
```

## Contributing

Contributions are welcome! Please feel free to submit issues or pull requests.

Install and run the Rust-based Git hooks with:

```bash
uv run prek install
uv run prek run --all-files
```

## License

This project is open source. See LICENSE file for details.

## Disclaimer

This software is provided "as is" without warranty of any kind. Use at your own risk. The authors are not responsible for any loss of funds. Always test with small amounts first, especially on mainnet.

## Continuous testnet4 mining with rbitcoin

Run a synced `rbitcoin-node` with RPC and a local Esplora endpoint:

```bash
~/bin/rbitcoin-node --network testnet4 --rpc \
  --electrum-listen 127.0.0.1:50001 --esplora-listen 127.0.0.1:3002 \
  --inhibit-suspend
```

On macOS, build the CPU grinder and the Metal GPU grinder:

```bash
cc -O3 -o miner_grind miner_grind.c
clang++ -O3 -fobjc-arc -framework Foundation -framework Metal \
  miner_metal.mm -o miner_metal
```

Start the continuous miner using your **testnet4** receiving address:

```bash
caffeinate -is uv run python -u gpu_testnet4.py YOUR_TESTNET4_ADDRESS \
  --datadir ./datadir --poll 10
```

The GPU runner uses only local RPC, verifies proof of work with Python, and
checks the accepted block against the active chain. Accepted block records and
raw blocks are saved under `logs/`. The `.metal` source must remain beside its
executable because the host compiles the kernel at startup.

This includes mempool transactions selected by the local node's SegWit
`getblocktemplate`, preserving dependency order and claiming the subsidy plus
transaction fees to your receiving address. The coinbase includes a zero-value
OP_RETURN message, `bitcoin-ops | rbitcoin | Apple Metal | testnet4`, followed
by the SegWit witness commitment. The runner computes the transaction
Merkle root and witness commitment, checks block limits, and validates the assembled
transaction set through the node's proposal mode before grinding. While waiting,
it refreshes the template every 60 seconds (`--refresh`), freezing the final
candidate at least 45 seconds before relay.

It mines minimum-difficulty blocks using the 20-minute exception. It waits when the required timestamp is too far in the future,
refreshes stale work, and skips difficulty adjustment blocks. A preceding
minimum-difficulty block does not by itself permit another one at minimum
difficulty. Finding a difficulty-1 block takes about 4.3 billion hashes on
average; results and timing are probabilistic. Coinbase rewards become spendable
after 100 confirmations, and can disappear if the block is reorganized out.

For lower-latency propagation, run the prepared-block relay in another terminal
alongside the GPU miner (it currently uses this repository's `datadir/`):

```bash
uv run python -u relay_testnet4.py
```

It maintains persistent connections to up to 64 testnet4 peers from the node's
active connections and address book, prioritizing measured peers and using the
discovered-peer catalog as a fallback. Each socket has one I/O owner, answers
idle pings, measures latency with periodic keepalives, and reconnects with bounded
backoff. The peer set refreshes every five minutes. At the prepared block's valid
timestamp it relays using those existing connections and Bitcoin P2P framing.
Observed block inventory/header announcements and the first local send's start
and completion are recorded in `logs/relay-events.jsonl`, with wall and monotonic
timestamps. A bounded background queue keeps disk writes off the sending threads.
These observations are receipt times at this machine, not proof of remote arrival
or acceptance; peer announcements are unvalidated until checked by the node.
Use `relay_testnet4.py --peers 200` to increase the connection target; the allowed
range is 1–256. Actual established connections depend on peer availability.
Read-only NTP sampling corrects relay
scheduling for the Mac's clock offset and measured peer latency; it does not
change system time. Blocks larger than 1 KB use a sparse timing sweep with eight, four, or two
copies per peer depending on their size, keeping retry traffic bounded.
Local acceptance can still be an equal-work side branch: verify mined hashes
against the public chain before counting them as wins. The records in
`logs/mined-blocks.jsonl` capture local acceptance at submission time.

On macOS, `caffeinate -is` keeps the machine awake while the miner runs;
its system-sleep assertion applies while connected to AC power.

Run these services alongside the miner and relay in separate terminals.

```bash
uv run python -u peer_fork_choice.py
uv run python -u verify_node_wins.py YOUR_TESTNET4_ADDRESS --continuous
uv run python -u refresh_relay_peers.py
```

For an equal-work fork up to 32 blocks deep, the tie-breaker checks up to
16 IPv4 network groups. It requires at least eight attempts and 55% agreement (9 of 16)
on the same alternative in two rounds 90 seconds apart. Missing replies
count against the threshold. It checks local block availability and rechecks
the tip before requesting a preference through rbitcoin. Peer sampling is
a heuristic and does not guarantee that the selected branch will survive.

Refresh and measure a bounded, diverse set of public relay peers with:

```bash
uv run python discover_testnet4_peers.py
uv run python probe_testnet4_peers.py
```

The relay prioritizes the fastest synced peers from `logs/relay-peer-quality.json`
for up to 24 hours, alongside the node's active connections and address book.

To pre-mine linked descendants during the timestamp wait, use
`gpu_testnet4.py YOUR_TESTNET4_ADDRESS --stack-depth 6`. The stack includes up
to six blocks, stops before retarget heights, and excludes transactions already
included in earlier stack blocks. Its unpublished descendants and metadata are
saved in `logs/stacks/`. A cached descendant is reused only if its parent,
timestamp, and transaction list still match fresh node work; otherwise the miner
rebuilds it to keep including mempool transactions. Each block still has to pass
node validation and its own timestamp gate before submission. Valid parents are
sent promptly; the miner does not withhold them waiting for future-dated children.
Stack preparation stops before the relay window and when the chain tip changes.

### Node-based mining operations

`verify_node_wins.py ADDRESS --continuous` writes `logs/node-wins.json` from
the fully validating testnet4 node. It verifies owned coinbase artifacts, checks
each height against the active chain, and requires the tip to remain unchanged
throughout the audit. Reports include tip hash, chainwork, and confirmations;
they are snapshots and can change after a reorg. The older `public-wins.json`
is historical explorer output and is no longer the live accounting source.

The explorer-based `follow_testnet4.py` service is disabled. The node chooses
its chain by consensus work; no external API calls `preciousblock` on its behalf.
`refresh_relay_peers.py` renews P2P address discovery and quality probes every
six hours. The relay retains working sockets across target-list refreshes.

### Local mining dashboard

Run the verifier above with the same payout address, then start the dashboard.

```bash
uv run python mining_dashboard.py YOUR_TESTNET4_ADDRESS
```

Open [Mining desk](http://127.0.0.1:8765/) on this Mac. Keep it on loopback.
The page reads local RPC and logs every 30 seconds while open. Process checks
use the miner and relay PIDs in `logs/gpu-miner.pid` and `logs/relay.pid`.
Missing PID files mean unverified status. A running process can still be idle.
Node peers exclude the separate relay connections. The fork indicator counts
known valid forks and header branches at or above local height.

Owned blocks disappear while syncing, after a tip change until the verifier
catches up, or when the audit is over 150 seconds old. The table counts active
local blocks, including provisional ones. Mature means at least 100 confirmations.
It does not establish that the reward remains unspent.

Select **Check peers now** or run the same one-shot check in a terminal.

```bash
uv run python check_testnet4.py YOUR_TESTNET4_ADDRESS
```

This audits local receipts again and requests headers for the local height and
latest owned height from up to 16 distinct IPv4 /16 groups. It never changes
chain selection. A corroborated height requires at least eight attempts,
75% matching across all attempts and no conflicting children of the same
parent. An earlier fork, timeout or missing header can all yield an unknown
result. Any conflicting child is flagged. The CLI exits nonzero for conflict,
insufficient evidence or a failed check. Retry if the local tip changed.
The page expires the sample on refresh after 90 seconds or a tip change.

Agreement only covers the sampled heights. Peers could be ahead, share an
operator or later reorganize. If evidence conflicts, inspect the node's
`getchaintips` and compare `getblockheader` chainwork for known branches.
Recheck after the node syncs before treating a new reward as retained.
