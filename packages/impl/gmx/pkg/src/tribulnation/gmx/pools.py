"""The markets of the exchange, from GMX's API or from the chain."""

import asyncio

from typing_extensions import Sequence
from typed_gmx import GMX
from typed_gmx.api.markets.config import MarketConfig
from typed_gmx.api.markets.list import Market
from typed_gmx.api.tokens.list import Token

from .network import INDEX_NAMES, POOL_NAMES, Listing, Network, Pool

EVERY = 1000
"""How many markets to ask the contract for: more than there are."""


def listings_of(
  network: Network,
  rows: Sequence[Market],
  configs: Sequence[MarketConfig],
  tokens: Sequence[Token],
) -> dict[str, Listing]:
  """The markets by symbol, from what the API says of every pool and token."""
  config = {row['marketTokenAddress']: row for row in configs}
  decimals = {token['address']: token['decimals'] for token in tokens}
  return {
    row['symbol']: Listing(
      symbol=row['symbol'],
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
  """The markets by symbol, from the chain, with the names and decimals of the oracle."""
  rows, answer = await asyncio.gather(
    client.contracts.reader.get_markets(start=0, end=EVERY), client.oracle.tokens()
  )
  tokens = {token['address']: token for token in answer['tokens']}
  pools: dict[str, Pool] = {}
  for row in rows:
    index, long = tokens.get(row['indexToken']), tokens.get(row['longToken'])
    collateral = row['shortToken'] == network.collateral_address
    if collateral and index is not None and long is not None:
      name = INDEX_NAMES.get(index['symbol'], index['symbol'])
      backing = POOL_NAMES.get(long['symbol'], long['symbol'])
      symbol = f'{name}/USD [{backing}-{network.collateral}]'
      pools[symbol] = Pool(
        symbol=symbol,
        address=row['marketToken'],
        index_token=row['indexToken'],
        long_token=row['longToken'],
        short_token=row['shortToken'],
        decimals=index['decimals'],
      )
  return pools
