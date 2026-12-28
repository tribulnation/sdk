"""The spot and perpetual Market objects; market IDs are Bitstamp's names (`BTC/USD`,
`BTC/USD-PERP`)."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from typing_extensions import AsyncContextManager, AsyncIterable, Never, Sequence
from typed_bitstamp.orders.cancel_order import CanceledOrder
from typed_bitstamp.schemas import CanceledOrders
from tribulnation.sdk.core import OverflowPolicy, PaginatedResponse
from tribulnation.sdk.market import (
  POSITION_LIMIT_TTL,
  Book,
  Candle,
  CandleInterval,
  Fees,
  FundingPayment,
  FundingRate,
  Market,
  NextFunding,
  Order,
  OrderResponse,
  OrderState,
  PerpMarket,
  Settings,
  SpotBalances,
  SpotMarket,
  SpotRules,
  Trade,
)

from . import account, books, history, orders, stats
from .common import Public, spot_rules

NO_MAKER = 'Bitstamp does not say whether a fill was maker or taker'
"""Why the account's fills are not supported."""
PERP_PUBLIC_ONLY = 'Bitstamp perpetuals support public data only for now'
"""Why their account reads and orders are not supported."""


def refuse_settings(settings: Settings):
  """Refuse order settings meant for Bitstamp, which has none.

  Raises:
    ValueError: There are `bitstamp` settings.
  """
  if settings.get('bitstamp'):
    raise ValueError('Bitstamp has no order settings')


@dataclass(frozen=True, kw_only=True)
class OrderBookMarket(Public, Market):
  """What spot markets and perpetuals share: books and candles."""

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


@dataclass(frozen=True, kw_only=True)
class BitstampSpotMarket(OrderBookMarket, SpotMarket):
  """A spot market: public data, balances, fees and orders."""

  @property
  def exchange_id(self) -> str:
    """The spot exchange."""
    return 'spot'

  async def rules(self, *, refetch: bool = False) -> SpotRules:
    """Price and size steps, minimum order value and assets. `api` is false while
    Bitstamp halts trading or matching: the list of markets is read once, pass `refetch`
    for the current one.

    `fee_asset` is the counter currency. Bitstamp does not document it: that is what a
    real account was charged, on buys and sales, in markets quoted in USD. `fees` is
    `None`: the market list has no rates, and `fees()` gives the account's own.
    """
    return spot_rules(await self.shared.row(self.name, kind='spot', refetch=refetch))

  async def balances(self, *, ttl: timedelta | None = None) -> SpotBalances:
    """The base and quote balances, from one request of every balance, shared for
    `ttl`."""
    return await account.balances(self.private, self.name, ttl=ttl)

  async def fees(self, *, refetch: bool = False) -> Fees:
    """The account's maker and taker rates in this market, the same for buys and sells,
    always read afresh."""
    return await account.fees(self.private, self.name)

  async def query_order(self, id: str) -> OrderState | None:
    """An order of this market by ID, open or closed; `None` when Bitstamp does not know
    it or it belongs to another market.

    Raises:
      MissingData: Bitstamp does not report the order's price, or its executions and
        what remains do not add up to its size. The price can be missing right after
        the order was placed, resting or ended: the list of open orders can be 10
        seconds old and the order events come late. That of a closed order is missing
        again 24 hours after it was placed.
    """
    return await orders.query_order(self.private, self.name, id)

  async def open_orders(self) -> Sequence[OrderState]:
    """The resting orders. Bitstamp's reply can be 10 seconds old: for the state of one
    order, use `query_order`."""
    return await orders.open_orders(self.private, self.name)

  def trades_history(self, start: datetime, end: datetime) -> PaginatedResponse[Trade]:
    """Not supported: Bitstamp does not say whether a fill was maker or taker, in its
    documentation or in the fills of a real account."""
    raise NotImplementedError(NO_MAKER)

  def trades_stream(
    self,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Trade]]:
    """Not supported: no documented field says whether a fill was maker or taker, and no
    message has been seen on a real account."""
    raise NotImplementedError(NO_MAKER)

  def random_client_order_id(self) -> str:
    """A fresh client order ID: 32 random hex digits."""
    return orders.random_client_order_id()

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    """Place an order. `MARKET` is an immediate-or-cancel limit at `price`, rounded to
    the tick in the caller's favour. While Bitstamp halts matching, it still takes orders
    and matches none, so a `MARKET` order may wait instead of ending.

    An order always carries a `client_order_id`: a new one if you give none, and one that
    you never used before if you do. When an error leaves the outcome open, the order is
    looked up once by that ID and never sent again. A `Context` that retries this method
    does send another order, with a new ID unless you gave one.

    Raises:
      ValueError: The size or the price is not valid, or there are `bitstamp` settings.
      OrderRejected: Bitstamp refused the order with an error code: nothing rests.
      BadRequest: The client refused the order before sending it, or the
        `client_order_id` exists already (`400.019`): the first order with it may be open.
    """
    refuse_settings(settings)
    return await orders.place_order(self.private, self.name, order, confirm=confirm)

  async def replace_order(
    self, id: str, order: Order, *, settings: Settings = {}
  ) -> OrderResponse:
    """Cancel `id`, then place `order` as `place_order` does. The size, the price and
    the settings are checked before the cancel. The cancel is by ID alone: an ID of
    another market, a perpetual included, is cancelled too.

    Raises:
      ValueError: The size or the price is not valid, or there are `bitstamp` settings:
        nothing is cancelled.
      ApiError: Bitstamp has not cancelled `id` yet: `order` is not placed.
    """
    refuse_settings(settings)
    return await orders.replace_order(self.private, self.name, id, order)

  async def cancel_order(self, id: str, *, settings: Settings = {}) -> CanceledOrder:
    """Cancel an order by ID alone: an ID of another market, a perpetual included, is
    cancelled too. With the `status` `Cancel pending` it may still fill.

    Raises:
      OrderNotFound: Bitstamp says that the order does not exist.
    """
    return await orders.cancel_order(self.private, id)

  async def cancel_open_orders(self, *, settings: Settings = {}) -> CanceledOrders:
    """Cancel every order of this market, in one request.

    Raises:
      ApiError: Bitstamp left orders open.
    """
    return await orders.cancel_open_orders(self.private, self.name)


@dataclass(frozen=True, kw_only=True)
class BitstampPerpMarket(OrderBookMarket, PerpMarket):
  """A linear perpetual, with contracts of one base unit: public data only."""

  @property
  def exchange_id(self) -> str:
    """The perpetual exchange."""
    return 'perp'

  async def rules(self, *, refetch: bool = False) -> Never:
    """Not supported: public data only, which does not say which asset fees are charged
    in."""
    raise NotImplementedError(
      "Bitstamp's public data does not say which asset perpetual fees are charged in"
    )

  async def index(self, *, settings: Settings = {}) -> Decimal:
    """The index price.

    Raises:
      MissingData: Bitstamp's ticker has no index price for the market.
    """
    return await stats.index(self.shared, self.name)

  async def next_funding(self, *, ttl: timedelta | None = None) -> NextFunding:
    """The current rate, and when it is next charged. Funding is charged every 8 hours
    from 00:00 UTC. A positive rate is expected to mean that longs pay: inferred from
    public data, not confirmed on an account. No premium is reported.

    Perpetuals with market hours, such as `GOLD` and `QQQ`, skip charges while they are
    closed, so `annualized` overstates them.
    """
    return await stats.next_funding(self.shared, self.name, ttl=ttl)

  def funding_rates(
    self, start: datetime | None = None, end: datetime | None = None
  ) -> PaginatedResponse[FundingRate]:
    """Charged rates with `start <= time <= end`, newest first, up to 100 per page.
    A positive rate is expected to mean that longs pay: inferred from public data, not
    confirmed on an account. A charge skipped while a market is closed is usually a rate
    of 0."""
    return PaginatedResponse(history.funding_rates(self.shared, self.name, start, end))

  def funding_payments(
    self, start: datetime, end: datetime
  ) -> PaginatedResponse[FundingPayment]:
    """Not supported: public data only."""
    raise NotImplementedError(PERP_PUBLIC_ONLY)

  async def fees(self, *, refetch: bool = False) -> Never:
    """Not supported: public data only."""
    raise NotImplementedError(PERP_PUBLIC_ONLY)

  async def open_orders(self) -> Never:
    """Not supported: public data only."""
    raise NotImplementedError(PERP_PUBLIC_ONLY)

  def trades_history(self, start: datetime, end: datetime) -> PaginatedResponse[Trade]:
    """Not supported: public data only."""
    raise NotImplementedError(PERP_PUBLIC_ONLY)

  def trades_stream(
    self,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Trade]]:
    """Not supported: public data only."""
    raise NotImplementedError(PERP_PUBLIC_ONLY)

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> Never:
    """Not supported: public data only."""
    raise NotImplementedError(PERP_PUBLIC_ONLY)

  async def cancel_order(self, id: str, *, settings: Settings = {}) -> Never:
    """Not supported: public data only."""
    raise NotImplementedError(PERP_PUBLIC_ONLY)

  async def perp_position(self, *, ttl: timedelta | None = None) -> Never:
    """Not supported: public data only."""
    raise NotImplementedError(PERP_PUBLIC_ONLY)

  async def perp_collateral(self, *, ttl: timedelta | None = None) -> Never:
    """Not supported: public data only."""
    raise NotImplementedError(PERP_PUBLIC_ONLY)

  async def collateral_id(self) -> Never:
    """Not supported: public data only."""
    raise NotImplementedError(PERP_PUBLIC_ONLY)

  async def remaining_position_limit(
    self, *, ttl: timedelta | None = POSITION_LIMIT_TTL
  ) -> Never:
    """Not supported: public data only."""
    raise NotImplementedError(PERP_PUBLIC_ONLY)

  async def leverage(self, *, ttl: timedelta | None = None) -> Never:
    """Not supported: public data only."""
    raise NotImplementedError(PERP_PUBLIC_ONLY)

  async def set_leverage(self, leverage: Decimal) -> Never:
    """Not supported: public data only."""
    raise NotImplementedError(PERP_PUBLIC_ONLY)
