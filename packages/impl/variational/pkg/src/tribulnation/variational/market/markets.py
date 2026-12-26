"""The Market object. Its id is the venue's symbol (`BTC-PERP`, `XAU-SWAP`)."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
import asyncio

from typing_extensions import Any, AsyncContextManager, AsyncIterable
from typed_variational.schemas import PricePrecision
from tribulnation.sdk.core import MissingData, OverflowPolicy, PaginatedResponse
from tribulnation.sdk.market import (
  Book,
  Candle,
  CandleInterval,
  Fees,
  FundingPayment,
  FundingRate,
  NextFunding,
  Order,
  OrderResponse,
  OrderState,
  PerpCollateral,
  PerpMarket,
  PerpPosition,
  Rules,
  Settings,
  Trade,
)

from ..core import STATS_TTL, Listing
from . import depth
from .common import Public

NO_STREAMS = 'Variational has no streams'
NO_CANDLES = 'Variational has no candles'
NO_FUNDING_HISTORY = 'Variational has no funding history'
NOT_YET = 'Variational accounts and orders are not implemented yet'


def next_funding(row: Listing) -> NextFunding | None:
  """The next payment of a perpetual; `None` for a swap, and when the venue has none."""
  if row['contract_type'] == 'swap' or row['funding'] is None:
    return None
  funding = row['funding']
  rate = funding['next']
  if rate is None:
    return None
  return NextFunding(
    rate=rate['interval_rate'],
    time=funding['next_timestamp'],
    interval=timedelta(seconds=funding['interval_seconds']),
  )


def tick_size(precision: PricePrecision, *, price: Decimal) -> Decimal:
  """The finest price step the venue accepts around `price`."""
  if price < 1:
    digits = precision['max_decimal_only_figures']
    return Decimal(1).scaleb(price.adjusted() - digits + 1)
  digits = precision['max_significant_figures']
  return min(
    Decimal(1).scaleb(-precision['min_decimal_figures']),
    Decimal(1).scaleb(price.adjusted() - digits + 1),
  )


@dataclass(frozen=True, kw_only=True)
class VariationalPerpMarket(Public, PerpMarket):
  """A perpetual or a swap, margined and settled in USDC."""

  symbol: str
  """The venue's symbol, e.g. `BTC-PERP`."""

  @property
  def market_id(self) -> str:
    """The venue's symbol."""
    return self.symbol

  @property
  def exchange_id(self) -> str:
    """Always `perp`."""
    return 'perp'

  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    """The venue's quotes as a book: indicative, not executable. Variational has no order
    book, and an order may fill at another price.

    It has at most three levels a side: `Book.market_buy_price` and `market_sell_price`
    give the quoted price for orders of 1,000, 100,000 and, on the largest markets,
    1,000,000 USDC, or a slightly worse one, and an estimate in between. `Book.time` is when the venue made the
    quotes, usually up to 100 seconds ago.

    Raises:
      MissingData: The market has no quotes, as when a swap's market is closed, or they
        are more than 3 minutes old.
    """
    book = depth.depth(await self.shared.listing(self.symbol, ttl=STATS_TTL))
    return book if levels is None else book.limit(levels)

  def depth_stream(
    self,
    *,
    levels: int | None = None,
    queue_size: int = 1,
    overflow: OverflowPolicy = 'latest',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Book]]:
    """Not supported: Variational has no streams."""
    raise NotImplementedError(NO_STREAMS)

  async def rules(self, *, refetch: bool = False) -> Rules:
    """Price and size steps, smallest value, and whether the market takes new positions
    now (`api`). Needs an API key. There are no trading fees.

    Both steps depend on the price and are read each time. `tick_size` is the one at the
    mark price. The step changes at every power of ten, and below 1, so a limit price on
    the other side of one from the mark may need a coarser step.

    Raises:
      MissingData: The venue has no price for the market now, and so no steps.
    """
    instrument, prices = await asyncio.gather(
      self.shared.call(lambda: self.shared.client.instruments.get(self.symbol)),
      self.shared.call(lambda: self.shared.client.ticker.get(self.symbol)),
    )
    step, mark = instrument.get('size_step'), prices.get('mark_price')
    if step is None or mark is None:
      raise MissingData(
        f'Variational has no price for {self.symbol} now',
        market_id=self.symbol,
        field='rules',
      )
    return Rules(
      fee_asset=instrument['settlement_asset'],
      tick_size=tick_size(instrument['price_precision'], price=mark),
      step_size=step,
      min_value=instrument['min_notional'],
      fees=Fees.symmetric(maker=Decimal(0), taker=Decimal(0)),
      api=instrument.get('status') == 'open' and not instrument['close_only'],
      details=instrument,
    )

  async def index(self, *, settings: Settings = {}) -> Decimal:
    """The index price. Needs an API key. When it stops updating, the venue keeps giving
    the last one, without a sign here.

    Raises:
      MissingData: The venue has none for the market now.
    """
    ticker = await self.shared.call(lambda: self.shared.client.ticker.get(self.symbol))
    index = ticker.get('index_price')
    if index is None:
      raise MissingData(
        f'Variational has no index price for {self.symbol}',
        market_id=self.symbol,
        field='index',
      )
    return index

  async def next_funding(self, *, ttl: timedelta | None = None) -> NextFunding:
    """The rate and time of a perpetual's next payment; longs pay when it is positive.

    One request reads every market, and the venue allows 10 in 10 seconds: for many
    markets, pass a `ttl` or use `perp_stats`. Just after a payment, `time` can still be
    that payment's for a few minutes: it is served as the venue gives it.

    Raises:
      NotImplementedError: The market is a swap: longs and shorts pay different rates,
        and the SDK holds one.
      MissingData: The venue has no funding data for the market now.
    """
    row = await self.shared.listing(self.symbol, ttl=ttl)
    if row['contract_type'] == 'swap':
      raise NotImplementedError(
        'Variational swaps have different funding rates for longs and shorts'
      )
    funding = next_funding(row)
    if funding is None:
      raise MissingData(
        f'Variational has no funding data for {self.symbol}',
        market_id=self.symbol,
        field='funding',
      )
    return funding

  def candles(
    self, interval: CandleInterval, start: datetime, end: datetime
  ) -> PaginatedResponse[Candle]:
    """Not supported: Variational has no candles."""
    raise NotImplementedError(NO_CANDLES)

  def funding_rates(
    self, start: datetime | None = None, end: datetime | None = None
  ) -> PaginatedResponse[FundingRate]:
    """Not supported: Variational has no funding history."""
    raise NotImplementedError(NO_FUNDING_HISTORY)

  def funding_payments(
    self, start: datetime, end: datetime
  ) -> PaginatedResponse[FundingPayment]:
    """Not supported: Variational has no funding history."""
    raise NotImplementedError(NO_FUNDING_HISTORY)

  def trades_stream(
    self,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Trade]]:
    """Not supported: Variational has no streams."""
    raise NotImplementedError(NO_STREAMS)

  def trades_history(self, start: datetime, end: datetime) -> PaginatedResponse[Trade]:
    """Not implemented yet."""
    raise NotImplementedError(NOT_YET)

  async def open_orders(self) -> Sequence[OrderState]:
    """Not implemented yet."""
    raise NotImplementedError(NOT_YET)

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    """Not implemented yet."""
    raise NotImplementedError(NOT_YET)

  async def cancel_order(self, id: str, *, settings: Settings = {}) -> Any:
    """Not implemented yet."""
    raise NotImplementedError(NOT_YET)

  async def perp_position(self, *, ttl: timedelta | None = None) -> PerpPosition:
    """Not implemented yet."""
    raise NotImplementedError(NOT_YET)

  async def perp_collateral(self, *, ttl: timedelta | None = None) -> PerpCollateral:
    """Not implemented yet."""
    raise NotImplementedError(NOT_YET)
