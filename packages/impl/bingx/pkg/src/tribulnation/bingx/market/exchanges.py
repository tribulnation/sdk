"""The spot exchange: discovery, tickers, balances and exchange-wide history."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from typing_extensions import AsyncIterable, Collection, Mapping, Sequence, overload
from typed_bingx.spot.market.ticker import SpotTicker
from tribulnation.sdk.core import PaginatedResponse
from tribulnation.sdk.market import (
  Balance,
  ExchangeTrade,
  Settings,
  SpotExchange,
  Ticker,
  Trade,
)

from . import history
from .common import Public, parse_balance
from .markets import BingXSpotMarket


def parse_ticker(row: SpotTicker) -> Ticker:
  """A ticker. BingX leaves out the side of an empty book."""
  return Ticker(
    last=row['lastPrice'],
    bid=row.get('bidPrice'),
    ask=row.get('askPrice'),
    bid_qty=row.get('bidQty'),
    ask_qty=row.get('askQty'),
    base_volume_24h=row['volume'],
    quote_volume_24h=row['quoteVolume'],
  )


@dataclass(frozen=True, kw_only=True)
class BingXSpotExchange(Public, SpotExchange):
  """Every spot pair, backed by the spot account."""

  @property
  def exchange_id(self) -> str:
    """The spot exchange."""
    return 'spot'

  async def markets(self) -> Sequence[str]:
    """Every pair that is online, by symbol, those closed to API trading included (see
    `rules().api`)."""
    rows = await self.shared.symbols()
    return [symbol for symbol, row in rows.items() if row['status'] == 1]

  async def market(self, market_id: str, /) -> BingXSpotMarket:
    """A pair by symbol.

    Raises:
      ValueError: BingX has no such pair online.
    """
    if market_id not in await self.markets():
      raise ValueError(f'Unknown BingX spot market: {market_id!r}')
    return BingXSpotMarket(shared=self.shared, symbol=market_id)

  async def tickers(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, Ticker]:
    """Last price, best bid and ask, and 24h volumes, from one request for every pair."""
    wanted = set(await self.markets())
    if markets is not None:
      wanted &= set(markets)
    if not wanted:
      return {}
    rows = await self.shared.tickers(ttl=ttl)
    return {
      symbol: parse_ticker(row) for symbol, row in rows.items() if symbol in wanted
    }

  async def balance(self, asset: str, /, *, ttl: timedelta | None = None) -> Balance:
    """The spot account's balance, from one read of every asset."""
    return parse_balance(await self.shared.balances(ttl=ttl), asset)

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
    """The account's fills of the last 7 days, of one market or every market, oldest
    first.

    Raises:
      ValueError: `start` is more than 7 days ago, by over a minute.
    """
    async for page in history.trades_history(self.shared, market_id, start, end):
      yield page
