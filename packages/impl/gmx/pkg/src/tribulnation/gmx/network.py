"""The two chains GMX is served on, its units, and a market as it lists it."""

from dataclasses import dataclass
from decimal import Decimal

from typing_extensions import Literal, Mapping
from typed_gmx.api.markets.config import MarketConfig
from typed_gmx.api.markets.list import Market
from typed_gmx.core import Chain

VenueId = Literal['gmx', 'gmx_testnet']
"""GMX on Arbitrum, and on its testnet."""

USD_DECIMALS = 30
"""Decimals of GMX's USD amounts, prices, rates and factors."""
COLLATERAL_DECIMALS = 6
"""Decimals of USDC, on both chains."""


@dataclass(frozen=True, kw_only=True)
class Network:
  """One chain, and the pools served on it."""

  chain: Chain
  exchange_id: str
  """The chain and collateral."""
  name: str
  collateral: str
  """The short token of every pool served: margin, P&L and fees settle in it."""
  collateral_address: str
  weth: str
  """Address of wrapped ETH, which the fee of an order is turned into."""
  rpc_url: str
  """The chain's own public node."""


NETWORKS: Mapping[VenueId, Network] = {
  'gmx': Network(
    chain='arbitrum',
    exchange_id='arbitrum-usdc',
    name='USDC on Arbitrum',
    collateral='USDC',
    collateral_address='0xaf88d065e77c8cC2239327C5EDb3A432268e5831',
    weth='0x82aF49447D8a07e3bd95BD0d56f35241523fBab1',
    rpc_url='https://arb1.arbitrum.io/rpc',
  ),
  'gmx_testnet': Network(
    chain='arbitrum-sepolia',
    exchange_id='arbitrum-sepolia-usdc',
    name='USDC.SG on Arbitrum Sepolia',
    collateral='USDC.SG',
    collateral_address='0x3253a335E7bFfB4790Aa4C25C4250d206E9b9773',
    weth='0x980B62Da83eFf3D4576C647993b0c1D7faf17c73',
    rpc_url='https://sepolia-rollup.arbitrum.io/rpc',
  ),
}
"""The chain of each venue."""


def scaled(amount: int, decimals: int) -> Decimal:
  """A whole number of GMX's as the number it stands for."""
  return Decimal(amount) / 10**decimals


@dataclass(frozen=True, kw_only=True)
class Listing:
  """A market as GMX lists it."""

  market: Market
  config: MarketConfig
  decimals: int
  """Decimals of the index token."""

  @property
  def symbol(self) -> str:
    """GMX's name of the market, `ETH/USD [WETH-USDC]`."""
    return self.market['symbol']

  @property
  def address(self) -> str:
    """The market token's address, which every GMX service names the market by."""
    return self.market['marketTokenAddress']

  @property
  def listed(self) -> bool:
    """Whether the market takes new orders."""
    return self.market['isListed'] and not self.config['isDisabled']

  def price(self, price: int) -> Decimal:
    """USD per token, from a price in the contracts' format: per smallest unit."""
    return scaled(price, USD_DECIMALS - self.decimals)

  def qty(self, amount: int) -> Decimal:
    """Tokens, from an amount in smallest units."""
    return scaled(amount, self.decimals)
