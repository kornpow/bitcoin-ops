"""Bitcoin transaction operations toolkit."""

from .cli import (
    build_parser,
    confirm_mainnet_broadcast,
    main,
    positive_fee_rate,
    select_utxo,
)
from .electrum import ElectrumClient
from .errors import BitcoinOpsError
from .inspect import describe_transaction
from .networks import NETWORKS, is_testnet, push_url, tx_url
from .providers import BlockchainProvider, UTXOManager
from .transactions import OPReturnTransactionBuilder, decode_op_return_script
from .wallet import WalletManager

__all__ = [
    "NETWORKS",
    "BitcoinOpsError",
    "BlockchainProvider",
    "ElectrumClient",
    "OPReturnTransactionBuilder",
    "UTXOManager",
    "WalletManager",
    "build_parser",
    "confirm_mainnet_broadcast",
    "decode_op_return_script",
    "describe_transaction",
    "is_testnet",
    "main",
    "positive_fee_rate",
    "push_url",
    "select_utxo",
    "tx_url",
]
