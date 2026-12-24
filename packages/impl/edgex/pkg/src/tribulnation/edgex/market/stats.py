"""Tickers, perpetual stats, index price and predicted funding."""

import asyncio
from datetime import timedelta
from decimal import Decimal

from typing_extensions import Collection, Mapping
from typed_edgex.meta.metadata import Contract
from typed_edgex.quote.ticker import ContractTicker
from typed_edgex.schemas import StreamTicker
from tribulnation.sdk.core import ApiError, MissingData, NetworkError
from tribulnation.sdk.market import NextFunding, PerpStats, Ticker

from ..core import Shared
from .common import SNAPSHOT_TIMEOUT


def selected(
  markets: Collection[str] | None, contracts: Mapping[str, Contract]
) -> list[str]:
  """The contracts among `markets`, or every displayed one."""
  if markets is None:
    return [name for name, c in contracts.items() if c['enableDisplay']]
  else:
    wanted = set(markets)
    return [name for name in contracts if name in wanted]


def price_or_none(value: Decimal | None) -> Decimal | None:
  """A ticker price, or `None` where edgeX sends `0` or nothing."""
  return value or None


def parse_ticker(row: StreamTicker) -> Ticker:
  """Last, best bid and ask, and 24h volumes in base units and USDC; edgeX sends no
  best-level sizes."""
  return Ticker(
    last=price_or_none(row['lastPrice']),
    bid=price_or_none(row.get('bestBidPrice')),
    ask=price_or_none(row.get('bestAskPrice')),
    base_volume_24h=row['size'],
    quote_volume_24h=row['value'],
  )


def funding_interval(contract: Contract) -> timedelta:
  """The time between the contract's funding settlements."""
  return timedelta(minutes=contract['fundingRateIntervalMin'])


def parse_stats(row: ContractTicker, contract: Contract) -> PerpStats:
  """Index, mark, the funding forecast and its time, and base-unit open interest."""
  return PerpStats(
    index=row['indexPrice'],
    mark=row['markPrice'],
    funding=row['fundingRate'],
    next_funding_time=row['nextFundingTime'],
    funding_interval=funding_interval(contract),
    open_interest=row['openInterest'],
  )


async def ticker_snapshot(shared: Shared) -> Mapping[str, StreamTicker]:
  """The first message of the ticker stream, by contract id.

  Raises:
    ApiError: It is an update, which has no bid or ask, or the stream ended without one.
    NetworkError: edgeX sent none in time.
  """
  async with shared.ticker_lock, shared.client.streams.tickers() as stream:
    try:
      message = await asyncio.wait_for(anext(aiter(stream)), SNAPSHOT_TIMEOUT)
    except StopAsyncIteration:
      raise ApiError('edgeX ticker stream ended before its snapshot')
    except asyncio.TimeoutError as exc:
      raise NetworkError('edgeX ticker stream sent no snapshot') from exc
    if message['dataType'] != 'Snapshot':
      raise ApiError('edgeX ticker stream did not start with a snapshot')
    return {row['contractId']: row for row in message['data']}


async def tickers(
  shared: Shared, markets: Collection[str] | None, *, ttl: timedelta | None
) -> Mapping[str, Ticker]:
  """Tickers of `markets`, from one snapshot shared for `ttl`."""
  if markets is not None and not markets:
    return {}
  contracts = await shared.load_contracts()
  rows = await shared.reads.read(
    ('ticker_snapshot',),
    lambda: shared.call(lambda: ticker_snapshot(shared)),
    ttl=ttl,
  )
  return {
    name: parse_ticker(row)
    for name in selected(markets, contracts)
    if (row := rows.get(contracts[name]['contractId'])) is not None
  }


async def perp_stats(
  shared: Shared, markets: Collection[str] | None, *, ttl: timedelta | None
) -> Mapping[str, PerpStats]:
  """Pricing and funding of `markets`, from one request shared for `ttl`."""
  if markets is not None and not markets:
    return {}
  contracts = await shared.load_contracts()
  rows = await shared.rest_tickers(ttl=ttl)
  return {
    name: parse_stats(row, contracts[name])
    for name in selected(markets, contracts)
    if (row := rows.get(contracts[name]['contractId'])) is not None
  }


async def index(shared: Shared, market: str) -> Decimal:
  """The contract's index price, from its own request.

  Raises:
    MissingData: edgeX has no ticker for the contract.
  """
  contract = await shared.contract(market)
  rows = await shared.call(lambda: shared.client.quote.ticker(contract['contractId']))
  if not rows:
    raise MissingData(
      f'edgeX has no ticker for {market}', market_id=market, field='index'
    )
  return rows[0]['indexPrice']


async def rest_ticker(
  shared: Shared, contract: Contract, *, ttl: timedelta | None, field: str
) -> ContractTicker:
  """The contract's ticker, from the request every contract shares for `ttl`.

  Raises:
    MissingData: edgeX has none for the contract; `field` is what it was read for.
  """
  row = (await shared.rest_tickers(ttl=ttl)).get(contract['contractId'])
  if row is None:
    name = contract['contractName']
    raise MissingData(f'edgeX has no ticker for {name}', market_id=name, field=field)
  return row


async def next_funding(
  shared: Shared, market: str, *, ttl: timedelta | None
) -> NextFunding:
  """The forecast of the next funding rate, from every contract's tickers.

  Raises:
    MissingData: edgeX has no ticker for the contract.
  """
  contract = await shared.contract(market)
  row = await rest_ticker(shared, contract, ttl=ttl, field='next_funding')
  return NextFunding(
    rate=row['fundingRate'],
    time=row['nextFundingTime'],
    interval=funding_interval(contract),
  )
