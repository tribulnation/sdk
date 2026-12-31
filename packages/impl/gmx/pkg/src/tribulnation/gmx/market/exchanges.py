"""The perpetual exchange: discovery and bulk snapshots."""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from typing_extensions import (
  AsyncIterable,
  Collection,
  Mapping,
  Sequence,
  TypedDict,
  overload,
)
from typed_core.validation import validator
from tribulnation.sdk.core import PaginatedResponse
from tribulnation.sdk.market import (
  ExchangeTrade,
  PerpCollateral,
  PerpExchange,
  PerpStats,
  Settings,
  Ticker,
  Trade,
)

from ..network import USD_DECIMALS, Listing, scaled
from . import history
from .account import spendable
from .common import Public
from .markets import GMXPerpMarket

LAST_FILLS = """
query($chain: Int!, $since: Int!) {
  TradeAction(
    distinct_on: [marketAddress]
    order_by: [{marketAddress: asc}, {timestamp: desc}]
    where: {
      chainId: {_eq: $chain}
      eventName: {_eq: "OrderExecuted"}
      orderType: {_in: [2, 3, 4, 5, 6, 7, 8]}
      sizeDeltaUsd: {_gt: "0"}
      timestamp: {_gte: $since}
    }
  ) { marketAddress executionPrice }
}
"""
"""The newest fill of every market. Orders of size 0 only move collateral, and types 0 and
1 are swaps."""


class LastFill(TypedDict):
  """A market's newest fill."""

  marketAddress: str
  executionPrice: int
  """USD with 30 decimals, per smallest unit of the index token."""


class LastFills(TypedDict):
  """The answer to `LAST_FILLS`."""

  TradeAction: list[LastFill]


FILLS = validator(LastFills)
"""Checks the answer to `LAST_FILLS`."""


@dataclass(frozen=True, kw_only=True)
class GMXPerpExchange(Public, PerpExchange):
  """Every perpetual whose pool has USDC as its short token."""

  @property
  def exchange_id(self) -> str:
    """The chain and collateral, `arbitrum-usdc`."""
    return self.shared.network.exchange_id

  async def markets(self) -> Sequence[str]:
    """Every market that takes new orders."""
    return [self.shared.market_id(row.address) for row in await self.selected(None)]

  async def market(self, market_id: str, /) -> GMXPerpMarket:
    """A market by ID, also one that takes no new orders.

    Raises:
      ValueError: The ID is malformed, unknown, or of a pool with another short token.
    """
    pool = await self.shared.pool(self.shared.market_token_of(market_id))
    return GMXPerpMarket(shared=self.shared, market_token=pool.address)

  async def selected(self, markets: Collection[str] | None) -> Sequence[Listing]:
    """The listings of `markets`, or every one that takes new orders when `None`.

    Raises:
      ValueError: An ID is malformed, unknown, or of a pool with another short token.
    """
    if markets is None:
      return [row for row in (await self.shared.markets()).values() if row.listed]
    else:
      return [
        await self.shared.market(self.shared.market_token_of(id)) for id in markets
      ]

  async def last_fills(self) -> Mapping[str, int]:
    """The price of the last fill of the past 24 hours, by address, in GMX's units."""
    client = self.shared.client
    since = datetime.now(timezone.utc) - timedelta(days=1)
    variables = {
      'chain': client.deployment.chain_id,
      'since': int(since.timestamp()),
    }

    async def fetch() -> LastFills:
      """Ask the indexer, in one request."""
      return FILLS.python(await client.indexer.query(LAST_FILLS, variables=variables))

    rows = (await self.shared.call(fetch))['TradeAction']
    return {row['marketAddress']: row['executionPrice'] for row in rows}

  async def volumes(self) -> Mapping[str, Decimal]:
    """The USD traded in the past 24 hours, by address."""
    rows = await self.shared.call(self.shared.client.api.pairs.list)
    return {
      row['pool_id']: Decimal(str(row['target_volume']))
      for row in rows
      if row['product_type'] == 'Perpetual'
    }

  async def tickers(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, Ticker]:
    """The last fill of each market, `None` without one in the past 24 hours, and the USD
    traded in them. There is no bid or ask: nobody quotes, and `depth` is indicative. The
    base volume is left out, since GMX derives it from the last price."""
    if markets is not None and not markets:
      return {}
    rows, last, volumes = await asyncio.gather(
      self.selected(markets),
      self.shared.reads.read('last_fills', self.last_fills, ttl=ttl),
      self.shared.reads.read('volumes', self.volumes, ttl=ttl),
    )
    return {
      self.shared.market_id(row.address): Ticker(
        last=scaled(last[row.address], USD_DECIMALS - row.decimals)
        if row.address in last
        else None,
        quote_volume_24h=volumes.get(row.address),
      )
      for row in rows
    }

  async def perp_stats(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, PerpStats]:
    """Index, mark (GMX has one price for both) and open interest (base units, longs plus
    shorts: both trade against the pool). No funding: longs and shorts pay different
    rates, each with a borrowing rate on top, and the SDK holds one. They are in
    `rules().details`.

    Raises:
      MissingData: GMX left a named market out. Reading every market leaves it out too.
    """
    if markets is not None and not markets:
      return {}
    rows, tickers = await asyncio.gather(
      self.selected(markets), self.shared.tickers(ttl=ttl)
    )
    stats: dict[str, PerpStats] = {}
    for row in rows:
      ticker = tickers.get(row.address)
      if ticker is not None:
        price = scaled(ticker['markPrice'], USD_DECIMALS)
        interest = ticker['longInterestInTokens'] + ticker['shortInterestInTokens']
        stats[self.shared.market_id(row.address)] = PerpStats(
          index=price, mark=price, open_interest=scaled(interest, row.decimals)
        )
      elif markets is not None:
        raise self.shared.missing(row.address, field='index')
    return stats

  async def perp_collateral(
    self, market_id: str | None = None, /, *, ttl: timedelta | None = None
  ) -> PerpCollateral:
    """The wallet's USDC that orders can use: the smaller of its balance and what GMX is
    approved to take. This is what `collateral_id` names.

    The collateral of open positions is not in it: it has left the wallet, and each
    position is liquidated on its own. So the margins and the leverage are always 0, and
    say nothing about the risk of open positions. The mode is `cross`, as this is the pool
    that every market draws on.

    Raises:
      NotImplementedError: A market is named.
    """
    if market_id is not None:
      return await (await self.market(market_id)).perp_collateral(ttl=ttl)
    usdc = await spendable(self.shared, ttl=ttl)
    return PerpCollateral(
      equity=usdc,
      free_collateral=usdc,
      initial_margin=Decimal(0),
      maintenance_margin=Decimal(0),
      leverage=Decimal(0),
      margin_mode='cross',
    )

  @overload
  def trades_history(
    self, market_id: None, /, start: datetime, end: datetime
  ) -> PaginatedResponse[ExchangeTrade]: ...
  @overload
  def trades_history(
    self, market_id: str, /, start: datetime, end: datetime
  ) -> PaginatedResponse[Trade]: ...
  @PaginatedResponse.lift
  async def trades_history(
    self, market_id: str | None, /, start: datetime, end: datetime
  ) -> AsyncIterable[Sequence[Trade]]:
    """The wallet's fills, of one market or every market."""
    market_token = (
      None if market_id is None else (await self.market(market_id)).market_token
    )
    async for page in history.trades_history(
      self.shared, market_token, start=start, end=end
    ):
      yield page
