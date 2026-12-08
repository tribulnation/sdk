from typing_extensions import Literal
from typed_ethereum import Network as Network

CHAIN_IDS: dict[Network, int] = {
  'ethereum': 1,
  'arbitrum': 42161,
  'polygon': 137,
  'bnb-chain': 56,
  'base': 8453,
  'avalanche': 43114,
  'optimism': 10,
  'hyperevm': 999,
}

RPC_ENV_VARS: dict[Network, str] = {
  'ethereum': 'ETHEREUM_RPC_URL',
  'arbitrum': 'ARBITRUM_RPC_URL',
  'polygon': 'POLYGON_RPC_URL',
  'bnb-chain': 'BNB_RPC_URL',
  'base': 'BASE_RPC_URL',
  'avalanche': 'AVALANCHE_RPC_URL',
  'optimism': 'OPTIMISM_RPC_URL',
  'hyperevm': 'HYPEREVM_RPC_URL',
}

POA_NETWORKS: set[Network] = {'bnb-chain', 'avalanche', 'optimism', 'polygon'}
