"""The perpetual exchange: discovery, bulk snapshots and exchange-wide history."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from typing_extensions import (
  AsyncIterable,
  Collection,
  Mapping,
  Sequence,
  overload,
)
from tribulnation.sdk.core import PaginatedResponse
from tribulnation.sdk.market import (
  ExchangeFundingPayment,
  ExchangeTrade,
  FundingPayment,
  PerpCollateral,
  PerpExchange,
  PerpStats,
  Settings,
  Ticker,
  Trade,
)

from . import account, history
from .common import Public, parse_next_funding
from .markets import PhoenixPerpMarket


@dataclass(frozen=True, kw_only=True)
class PhoenixPerpExchange(Public, PerpExchange):
  """Every perpetual, on the wallet's cross-margin account."""

  @property
  def exchange_id(self) -> str:
    """The one exchange, `'perp'`."""
    return 'perp'

  async def market(self, market_id: str, /) -> PhoenixPerpMarket:
    """A market by symbol, case-sensitive, whatever its status.

    Raises:
      ValueError: Phoenix lists no such market.
    """
    row = await self.shared.market(market_id)
    return PhoenixPerpMarket(shared=self.shared, symbol=row['symbol'])

  async def markets(self) -> Sequence[str]:
    """The symbol of every market that takes orders, isolated-only ones included."""
    rows = await self.shared.markets()
    return [
      symbol
      for symbol, row in rows.items()
      if row['marketStatus'] in ('active', 'postOnly')
    ]

  async def tickers(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, Ticker]:
    """24h volumes only: Phoenix publishes no last price, bid or ask in bulk."""
    rows = await self.shared.stats(ttl=ttl)
    return {
      symbol: Ticker(
        base_volume_24h=row['day_volume_base'], quote_volume_24h=row['day_volume_usd']
      )
      for symbol, row in rows.items()
      if markets is None or symbol in markets
    }

  async def perp_stats(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, PerpStats]:
    """Index, mark, funding estimate and open interest in base units, from one read."""
    listed = await self.shared.markets()
    stats = dict[str, PerpStats]()
    for symbol, row in (await self.shared.stats(ttl=ttl)).items():
      if symbol in listed and (markets is None or symbol in markets):
        funding = parse_next_funding(row, listed[symbol])
        stats[symbol] = PerpStats(
          index=row['oracle_price'],
          mark=row['mark_price'],
          funding=funding.rate,
          next_funding_time=funding.time,
          funding_interval=funding.interval,
          open_interest=row['open_interest'],
        )
    return stats

  async def perp_collateral(
    self, market_id: str | None = None, /, *, ttl: timedelta | None = None
  ) -> PerpCollateral:
    """The account's one cross pool, whatever the market."""
    if market_id is not None:
      await self.shared.market(market_id)
    return await account.collateral(self.shared, ttl=ttl)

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
    """The account's fills, of one market or every market, newest first."""
    async for page in history.trades_history(self.shared, market_id, start, end):
      yield page

  @overload
  def funding_payments(
    self, market_id: None, /, start: datetime, end: datetime
  ) -> PaginatedResponse[ExchangeFundingPayment]: ...
  @overload
  def funding_payments(
    self, market_id: str, /, start: datetime, end: datetime
  ) -> PaginatedResponse[FundingPayment]: ...
  @PaginatedResponse.lift
  async def funding_payments(
    self, market_id: str | None, /, start: datetime, end: datetime
  ) -> AsyncIterable[Sequence[FundingPayment]]:
    """The account's hourly funding, of one market or every market, newest first."""
    async for page in history.funding_payments(self.shared, market_id, start, end):
      yield page
