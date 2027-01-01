"""The markets of the exchange, from GMX's API or from the chain."""

import asyncio

from typing_extensions import Sequence
from typed_gmx import GMX
from typed_gmx.api.markets.config import MarketConfig
from typed_gmx.api.markets.list import Market
from typed_gmx.api.tokens.list import Token

from .network import Listing, Network, Pool

EVERY = 1000
"""How many markets to ask the contract for: more than there are."""


def listings_of(
  network: Network,
  rows: Sequence[Market],
  configs: Sequence[MarketConfig],
  tokens: Sequence[Token],
) -> dict[str, Listing]:
  """The markets by address, from what the API says of every pool and token."""
  config = {row['marketTokenAddress']: row for row in configs}
  decimals = {token['address']: token['decimals'] for token in tokens}
  return {
    row['marketTokenAddress']: Listing(
      address=row['marketTokenAddress'],
      index_token=row['indexTokenAddress'],
      long_token=row['longTokenAddress'],
      short_token=row['shortTokenAddress'],
      decimals=decimals[row['indexTokenAddress']],
      market=row,
      config=config[row['marketTokenAddress']],
    )
    for row in rows
    if not row['isSpotOnly']
    and row['shortTokenAddress'] == network.collateral_address
    and row['marketTokenAddress'] in config
    and row['indexTokenAddress'] in decimals
  }


async def read_pools(client: GMX, network: Network) -> dict[str, Pool]:
  """The markets by address, from the chain, with the decimals of the oracle."""
  rows, answer = await asyncio.gather(
    client.contracts.reader.get_markets(start=0, end=EVERY), client.oracle.tokens()
  )
  decimals = {token['address']: token['decimals'] for token in answer['tokens']}
  return {
    row['marketToken']: Pool(
      address=row['marketToken'],
      index_token=row['indexToken'],
      long_token=row['longToken'],
      short_token=row['shortToken'],
      decimals=decimals[row['indexToken']],
    )
    for row in rows
    if row['shortToken'] == network.collateral_address and row['indexToken'] in decimals
  }
