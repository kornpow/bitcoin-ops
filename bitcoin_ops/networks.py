"""Bitcoin network definitions and helpers, including testnet4.

embit 0.8 does not ship a testnet4 entry, but testnet4 uses identical
key/address encoding to testnet3 (WIF 0xEF, bech32 hrp "tb", same BIP32
version bytes) - only the chain itself differs. We register it here so the
rest of the code can treat it as a first-class network.
"""

from embit.networks import NETWORKS

if "testnet4" not in NETWORKS:
    NETWORKS["testnet4"] = {**NETWORKS["test"], "name": "Testnet4"}

# CLI-facing network names -> embit NETWORKS keys
EMBIT_NETWORK = {
    "test": "test",
    "test4": "testnet4",
    "main": "main",
}

DISPLAY_NAMES = {
    "test": "Testnet",
    "test4": "Testnet4",
    "main": "Mainnet",
}

# Default Bitcoin Core RPC ports
DEFAULT_RPC_PORTS = {
    "test": 18332,
    "test4": 48332,
    "main": 8332,
}

# Explorer (mempool.space) URL bases
EXPLORER_BASES = {
    "test": "https://mempool.space/testnet",
    "test4": "https://mempool.space/testnet4",
    "main": "https://mempool.space",
}

FAUCET_URLS = {
    "test": [
        "https://testnet-faucet.mempool.co/",
        "https://coinfaucet.eu/en/btc-testnet/",
        "https://bitcoinfaucet.uo1.net/",
    ],
    "test4": [
        "https://mempool.space/testnet4/faucet",
    ],
    "main": [],
}


def is_testnet(network: str) -> bool:
    """True for any test network (test, test4), False for main."""
    if network not in EMBIT_NETWORK:
        raise ValueError(f"Unknown network: {network!r}")
    return network != "main"


def tx_url(network: str, txid: str) -> str:
    """Explorer URL for a transaction on the given network."""
    return f"{EXPLORER_BASES[network]}/tx/{txid}"


def push_url(network: str) -> str:
    """Explorer URL for broadcasting a transaction by pasting hex."""
    return f"{EXPLORER_BASES[network]}/tx/push"
