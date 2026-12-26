"""The spot and perpetual exchanges: discovery, bulk snapshots, balances and exchange-wide
history."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from typing_extensions import (
  AsyncIterable,
  ClassVar,
  Collection,
  Mapping,
  Sequence,
  overload,
)
from typed_pacifica.schemas import InstrumentType, MarketPrices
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
from .markets import PacificaPerpMarket, PacificaSpotMarket


def parse_stats(p: MarketPrices) -> PerpStats:
  """A market's statistics. Pacifica counts long and short positions in the open
  interest, so half of it is what is open."""
  funding = parse_next_funding(p)
  return PerpStats(
    index=p['oracle'],
    mark=p['mark'],
    funding=funding.rate,
    next_funding_time=funding.time,
    funding_interval=funding.interval,
    open_interest=p['open_interest'] / 2,
  )


@dataclass(frozen=True, kw_only=True)
class NativeExchange(Public, Exchange):
  """What both exchanges answer for their own kind of market."""

  KIND: ClassVar[InstrumentType]
  """What Pacifica calls its kind of market."""

  async def markets(self) -> Sequence[str]:
    """Every listed market of the exchange, by symbol."""
    rows = await self.shared.markets()
    return [s for s, m in rows.items() if m['instrument_type'] == self.KIND]

  async def prices(
    self, markets: Collection[str] | None, *, ttl: timedelta | None
  ) -> Mapping[str, MarketPrices]:
    """Prices of the exchange's markets among `markets`, or of every one."""
    wanted = set(await self.markets())
    if markets is not None:
      wanted &= set(markets)
    if not wanted:
      return {}
    rows = await self.shared.prices(ttl=ttl)
    return {s: p for s, p in rows.items() if s in wanted}

  async def tickers(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, Ticker]:
    """24h quote volumes, the only ticker field Pacifica publishes in bulk. It counts
    both sides of each trade, so half of it is what changed hands."""
    rows = await self.prices(markets, ttl=ttl)
    return {s: Ticker(quote_volume_24h=p['volume_24h'] / 2) for s, p in rows.items()}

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
    pages = history.trades_history(self.shared, market_id, self.KIND, start, end)
    async for page in pages:
      yield page


@dataclass(frozen=True, kw_only=True)
class PacificaSpotExchange(NativeExchange, SpotExchange):
  """Every spot market, on the balances of the account."""

  KIND = 'spot'

  @property
  def exchange_id(self) -> str:
    """The spot exchange."""
    return 'spot'

  async def market(self, market_id: str, /) -> PacificaSpotMarket:
    """A spot market by symbol."""
    row = await self.shared.market(market_id, self.KIND)
    return PacificaSpotMarket(shared=self.shared, symbol=row['symbol'])

  async def balance(self, asset: str, /, *, ttl: timedelta | None = None) -> Balance:
    """The account's balance of `USDC` or a spot asset, as `balances` of a market reads
    it."""
    [balance] = await account.balances(self.shared, asset, ttl=ttl)
    return balance


@dataclass(frozen=True, kw_only=True)
class PacificaPerpExchange(NativeExchange, PerpExchange):
  """Every perpetual market, backed by the account's one cross-margin bucket."""

  KIND = 'perpetual'

  @property
  def exchange_id(self) -> str:
    """The perpetual exchange."""
    return 'perp'

  async def market(self, market_id: str, /) -> PacificaPerpMarket:
    """A perpetual by symbol."""
    row = await self.shared.market(market_id, self.KIND)
    return PacificaPerpMarket(shared=self.shared, symbol=row['symbol'])

  async def perp_stats(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, PerpStats]:
    """Index, mark, funding estimate and open interest in base units, from one read."""
    rows = await self.prices(markets, ttl=ttl)
    return {s: parse_stats(p) for s, p in rows.items()}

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
    """The account's hourly funding, positive when received, of one market or every
    market."""
    async for page in history.funding_payments(self.shared, market_id, start, end):
      yield page

  async def perp_collateral(
    self, market_id: str | None = None, /, *, ttl: timedelta | None = None
  ) -> PerpCollateral:
    """The account's one cross bucket, whatever the market."""
    if market_id is not None:
      await self.shared.market(market_id, self.KIND)
    return await account.collateral(self.shared, ttl=ttl)
