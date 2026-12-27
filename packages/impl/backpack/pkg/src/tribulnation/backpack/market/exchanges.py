"""The spot and perpetual exchanges: discovery, bulk snapshots, balances and exchange-wide
history."""

from dataclasses import dataclass
from datetime import datetime, timedelta
import asyncio

from typing_extensions import (
  AsyncIterable,
  ClassVar,
  Collection,
  Literal,
  Mapping,
  Sequence,
  overload,
)
from tribulnation.sdk.core import PaginatedResponse
from tribulnation.sdk.market import (
  Balance,
  Exchange,
  ExchangeFundingPayment,
  ExchangeTrade,
  FundingPayment,
  PerpCollateral,
  PerpExchange,
  PerpStats,
  Settings,
  SpotExchange,
  Ticker,
  Trade,
)

from . import account, history
from .common import Public, parse_next_funding
from .markets import BackpackPerpMarket, BackpackSpotMarket


@dataclass(frozen=True, kw_only=True)
class NativeExchange(Public, Exchange):
  """What both exchanges answer for their own kind of market."""

  KIND: ClassVar[Literal['SPOT', 'PERP']]
  """What Backpack calls its kind of market."""

  async def markets(self) -> Sequence[str]:
    """Every market of the exchange that Backpack shows and has not closed, by symbol."""
    rows = await self.shared.markets()
    return [
      s
      for s, m in rows.items()
      if m['marketType'] == self.KIND
      and m['visible']
      and m['orderBookState'] != 'Closed'
    ]

  async def wanted(self, markets: Collection[str] | None) -> set[str]:
    """The exchange's markets among `markets`, or every one."""
    listed = set(await self.markets())
    return listed if markets is None else listed & set(markets)

  async def tickers(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, Ticker]:
    """Last prices and 24h volumes. Backpack publishes no bid or ask in bulk."""
    wanted = await self.wanted(markets)
    if not wanted:
      return {}
    rows = await self.shared.reads.read(
      ('tickers',),
      lambda: self.shared.call(self.shared.client.markets.tickers),
      ttl=ttl,
    )
    return {
      t['symbol']: Ticker(
        last=t['lastPrice'],
        base_volume_24h=t['volume'],
        quote_volume_24h=t['quoteVolume'],
      )
      for t in rows
      if t['symbol'] in wanted
    }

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
    """The account's fills, of one market or every market, oldest first."""
    pages = history.trades_history(self.shared, market_id, self.KIND, start, end)
    async for page in pages:
      yield page


@dataclass(frozen=True, kw_only=True)
class BackpackSpotExchange(NativeExchange, SpotExchange):
  """Every spot market, on the balances of the account."""

  KIND = 'SPOT'

  @property
  def exchange_id(self) -> str:
    """The spot exchange."""
    return 'spot'

  async def market(self, market_id: str, /) -> BackpackSpotMarket:
    """A spot market by symbol."""
    row = await self.shared.market(market_id, self.KIND)
    return BackpackSpotMarket(shared=self.shared, symbol=row['symbol'])

  async def balance(self, asset: str, /, *, ttl: timedelta | None = None) -> Balance:
    """The account's balance of an asset, without what it lends."""
    [balance] = await account.balances(self.shared, asset, ttl=ttl)
    return balance


@dataclass(frozen=True, kw_only=True)
class BackpackPerpExchange(NativeExchange, PerpExchange):
  """Every perpetual market, backed by the account's one cross-margin bucket."""

  KIND = 'PERP'

  @property
  def exchange_id(self) -> str:
    """The perpetual exchange."""
    return 'perp'

  async def market(self, market_id: str, /) -> BackpackPerpMarket:
    """A perpetual by symbol."""
    row = await self.shared.market(market_id, self.KIND)
    return BackpackPerpMarket(shared=self.shared, symbol=row['symbol'])

  async def perp_stats(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, PerpStats]:
    """Index, mark, funding estimate and open interest in base units, from two reads."""
    wanted = await self.wanted(markets)
    if not wanted:
      return {}
    listed, prices, interest = await asyncio.gather(
      self.shared.markets(),
      self.shared.mark_prices(ttl=ttl),
      self.shared.reads.read(
        ('open_interest',),
        lambda: self.shared.call(
          lambda: self.shared.client.futures.open_interest(market_type=[self.KIND])
        ),
        ttl=ttl,
      ),
    )
    open_interest = {r['symbol']: r.get('openInterest') for r in interest}
    stats: dict[str, PerpStats] = {}
    for symbol, price in prices.items():
      if symbol in wanted and (index := price.get('indexPrice')) is not None:
        funding = parse_next_funding(price, listed[symbol])
        stats[symbol] = PerpStats(
          index=index,
          mark=price['markPrice'],
          funding=funding.rate,
          next_funding_time=funding.time,
          funding_interval=funding.interval,
          open_interest=open_interest.get(symbol),
        )
    return stats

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
    """The account's funding, positive when received, of one market or every market."""
    async for page in history.funding_payments(self.shared, market_id, start, end):
      yield page

  async def perp_collateral(
    self, market_id: str | None = None, /, *, ttl: timedelta | None = None
  ) -> PerpCollateral:
    """The account's one cross bucket, whatever the market."""
    if market_id is not None:
      await self.shared.market(market_id, self.KIND)
    return await account.collateral(self.shared, ttl=ttl)
