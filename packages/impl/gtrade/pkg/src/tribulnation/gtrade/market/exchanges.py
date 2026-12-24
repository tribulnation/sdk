"""The perpetual exchange: discovery, bulk snapshots and exchange-wide history."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
import asyncio

from typing_extensions import (
  AsyncIterable,
  Collection,
  Mapping,
  Sequence,
  overload,
)
from typed_gtrade.trading.schemas import Market
from tribulnation.sdk.core import MissingData, PaginatedResponse
from tribulnation.sdk.market import (
  ExchangeTrade,
  PerpCollateral,
  PerpExchange,
  PerpStats,
  Settings,
  Ticker,
  Trade,
)

from ..core import CHAIN_ID, EXCHANGE_ID
from . import history
from .account import TOKEN_SCALE, spendable
from .common import Public, is_fill, listed, market_id, symbol_of
from .markets import GTradePerpMarket


@dataclass(frozen=True, kw_only=True)
class GTradePerpExchange(Public, PerpExchange):
  """Every USD-quoted perpetual margined in USDC on Arbitrum."""

  @property
  def exchange_id(self) -> str:
    """The chain and collateral, `arbitrum-usdc`."""
    return EXCHANGE_ID

  async def markets(self) -> Sequence[str]:
    """Every market that takes new positions."""
    return [market_id(row['symbol']) for row in await self.selected(None)]

  async def market(self, market_id: str, /) -> GTradePerpMarket:
    """A market by ID, delisted ones included.

    Raises:
      ValueError: The ID is malformed, unknown, or of a market not quoted in USD.
    """
    row = await self.shared.market(symbol_of(market_id))
    return GTradePerpMarket(shared=self.shared, symbol=row['symbol'])

  async def selected(self, markets: Collection[str] | None) -> Sequence[Market]:
    """The market rows of `markets`, or every listed one when `None`.

    Raises:
      ValueError: An ID is malformed, unknown, or of a market not quoted in USD.
    """
    if markets is None:
      return [row for row in (await self.shared.markets()).values() if listed(row)]
    else:
      return [await self.shared.market(symbol_of(id)) for id in markets]

  async def last_fills(self) -> Mapping[str, Decimal]:
    """The price of the last USDC fill of the past 24 hours, by symbol."""
    rows = await self.shared.call(
      lambda: self.shared.client.backend_global.trading_history.trades(
        '24h', chain_id=CHAIN_ID
      )
    )
    # The venue lists the newest first, but some neighbours are a second out of order.
    oldest_first = sorted(reversed(rows), key=lambda row: row['date'])
    return {row['pair']: row['price'] for row in oldest_first if is_fill(row)}

  async def tickers(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, Ticker]:
    """The last fill of each market, `None` without one in the past 24 hours. There is no
    bid or ask, since the order book is virtual (`depth`), and no USDC volume."""
    if markets is not None and not markets:
      return {}
    rows, last = await asyncio.gather(
      self.selected(markets),
      self.shared.reads.read('last_fills', self.last_fills, ttl=ttl),
    )
    return {
      market_id(row['symbol']): Ticker(last=last.get(row['symbol'])) for row in rows
    }

  async def perp_stats(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, PerpStats]:
    """Index, mark and open interest (base units, longs plus shorts, in USDC trades; the
    venue counts its oldest ones in USDC, and those are left out). No funding: longs and
    shorts pay different rates, and the SDK holds one.

    The venue leaves out some prices for a while. Reading every market leaves those
    markets out; naming one raises.

    Raises:
      MissingData: A named market has no index price now.
    """
    if markets is not None and not markets:
      return {}
    rows, prices, collateral = await asyncio.gather(
      self.selected(markets),
      self.shared.prices(ttl=ttl),
      self.shared.collateral(ttl=ttl),
    )
    stats: dict[str, PerpStats] = {}
    for row in rows:
      id = market_id(row['symbol'])
      price = prices.get(row['symbol'])
      if price is not None and price['index'] is not None:
        interest = collateral['pairOis'][row['pairIndex']]['token']
        stats[id] = PerpStats(
          index=price['index'],
          mark=price['mark'],
          open_interest=(interest['oiLongToken'] + interest['oiShortToken'])
          / TOKEN_SCALE,
        )
      elif markets is not None:
        raise MissingData(
          f'gTrade has no index price for {id}', market_id=id, field='index'
        )
    return stats

  async def perp_collateral(
    self, market_id: str | None = None, /, *, ttl: timedelta | None = None
  ) -> PerpCollateral:
    """The wallet's USDC that new trades can use: the smaller of its balance and what the
    venue's contract may spend. This is what `collateral_id` names.

    The collateral of open trades is not in it: it has left the wallet, and each trade is
    liquidated on its own. So the margins and the leverage are always 0, and say nothing
    about the risk of open trades. The mode is `cross`, as this is the pool that every
    market draws on.

    Raises:
      NotImplementedError: A market is named: the venue does not say what a trade's
        maintenance margin is.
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
    """The trader's USDC fills, of one market or every market."""
    symbol = None if market_id is None else symbol_of(market_id)
    async for page in history.trades_history(self.shared, symbol, start, end):
      yield page
