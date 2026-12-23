"""The spot and perpetual Market objects; market IDs are Bitstamp's names (`BTC/USD`,
`BTC/USD-PERP`)."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from typing_extensions import AsyncContextManager, AsyncIterable, Never, Sequence
from tribulnation.sdk.core import OverflowPolicy, PaginatedResponse
from tribulnation.sdk.market import (
  Book,
  Candle,
  CandleInterval,
  FundingPayment,
  FundingRate,
  Market,
  NextFunding,
  Order,
  OrderResponse,
  OrderState,
  PerpCollateral,
  PerpMarket,
  PerpPosition,
  Settings,
  SpotBalances,
  SpotMarket,
  Trade,
)

from . import books, history, stats
from .common import Public

PUBLIC_ONLY = 'Bitstamp Market supports public data only'
"""Why account reads and trading are not supported."""


@dataclass(frozen=True, kw_only=True)
class OrderBookMarket(Public, Market):
  """What spot markets and perpetuals share: books, candles and the methods that are
  not supported."""

  name: str
  """Bitstamp's market name, the market ID."""
  CANDLE_INTERVALS = history.CANDLE_INTERVALS

  @property
  def market_id(self) -> str:
    """Bitstamp's market name."""
    return self.name

  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    """The whole aggregated book, or its best `levels` per side.

    Raises:
      ValueError: `levels` is below 1.
    """
    return await books.depth(self.shared, self.name, levels=levels)

  def depth_stream(
    self,
    *,
    levels: int | None = None,
    queue_size: int = 1,
    overflow: OverflowPolicy = 'latest',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Book]]:
    """Full snapshots of at most 100 levels per side, the most Bitstamp pushes: with
    `levels=None` too. One subscription serves every consumer of the market. A market
    without changes, such as a disabled one, may send nothing.

    Raises:
      ValueError: `levels` is below 1.
    """
    return books.depth_stream(
      self.shared, self.name, levels=levels, queue_size=queue_size, overflow=overflow
    )

  def candles(
    self, interval: CandleInterval, start: datetime, end: datetime
  ) -> PaginatedResponse[Candle]:
    """Trade candles opening in `[start, end)`, oldest first, up to 1,000 per page, with
    base volume only. Bitstamp fills intervals without trades with zero-volume
    candles."""
    self.check_candles(interval, start, end)
    return PaginatedResponse(
      history.candles(self.shared, self.name, interval, start, end)
    )

  async def rules(self, *, refetch: bool = False) -> Never:
    """Not supported: Bitstamp's API does not say which asset fees are charged in."""
    raise NotImplementedError(
      "Bitstamp's API does not say which asset fees are charged in"
    )

  async def open_orders(self) -> Sequence[OrderState]:
    """Not supported: public data only."""
    raise NotImplementedError(PUBLIC_ONLY)

  def trades_history(self, start: datetime, end: datetime) -> PaginatedResponse[Trade]:
    """Not supported: public data only."""
    raise NotImplementedError(PUBLIC_ONLY)

  def trades_stream(
    self,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Trade]]:
    """Not supported: public data only."""
    raise NotImplementedError(PUBLIC_ONLY)

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    """Not supported: public data only."""
    raise NotImplementedError(PUBLIC_ONLY)

  async def cancel_order(self, id: str, *, settings: Settings = {}) -> Never:
    """Not supported: public data only."""
    raise NotImplementedError(PUBLIC_ONLY)


@dataclass(frozen=True, kw_only=True)
class BitstampSpotMarket(OrderBookMarket, SpotMarket):
  """A spot market."""

  @property
  def exchange_id(self) -> str:
    """The spot exchange."""
    return 'spot'

  async def balances(self, *, ttl: timedelta | None = None) -> SpotBalances:
    """Not supported: public data only."""
    raise NotImplementedError(PUBLIC_ONLY)


@dataclass(frozen=True, kw_only=True)
class BitstampPerpMarket(OrderBookMarket, PerpMarket):
  """A linear perpetual, with contracts of one base unit."""

  @property
  def exchange_id(self) -> str:
    """The perpetual exchange."""
    return 'perp'

  async def index(self, *, settings: Settings = {}) -> Decimal:
    """The index price.

    Raises:
      MissingData: Bitstamp's ticker has no index price for the market.
    """
    return await stats.index(self.shared, self.name)

  async def next_funding(self, *, ttl: timedelta | None = None) -> NextFunding:
    """The current rate, positive when longs pay, and when it is next charged. Funding
    is charged every 8 hours from 00:00 UTC. No premium is reported.

    Perpetuals with market hours, such as `GOLD` and `QQQ`, skip charges while they are
    closed, so `annualized` overstates them.
    """
    return await stats.next_funding(self.shared, self.name, ttl=ttl)

  def funding_rates(
    self, start: datetime | None = None, end: datetime | None = None
  ) -> PaginatedResponse[FundingRate]:
    """Charged rates with `start <= time <= end`, newest first, up to 100 per page,
    positive when longs pay. A charge skipped while a market is closed is usually a rate of 0."""
    return PaginatedResponse(history.funding_rates(self.shared, self.name, start, end))

  def funding_payments(
    self, start: datetime, end: datetime
  ) -> PaginatedResponse[FundingPayment]:
    """Not supported: public data only."""
    raise NotImplementedError(PUBLIC_ONLY)

  async def perp_position(self, *, ttl: timedelta | None = None) -> PerpPosition:
    """Not supported: public data only."""
    raise NotImplementedError(PUBLIC_ONLY)

  async def perp_collateral(self, *, ttl: timedelta | None = None) -> PerpCollateral:
    """Not supported: public data only."""
    raise NotImplementedError(PUBLIC_ONLY)
