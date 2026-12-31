"""The Market object; market ids are Phoenix's symbols."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from typing_extensions import (
  Any,
  AsyncContextManager,
  AsyncIterable,
  ClassVar,
  Sequence,
)
from tribulnation.sdk.core import NotSupported, OverflowPolicy, PaginatedResponse
from tribulnation.sdk.market import (
  POSITION_LIMIT_TTL,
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
  RemainingPositionLimit,
  Rules,
  Settings,
  Trade,
)
from tribulnation.sdk.util import inactive_fill, wait_final

from ..core import COLLATERAL
from . import account, books, history, orders
from .common import Public, parse_id, parse_next_funding, step_size, tick_size


@dataclass(frozen=True, kw_only=True)
class PhoenixPerpMarket(Public, PerpMarket):
  """A perpetual margined in USDC, on the cross-margin account of the wallet's first trader
  account. Isolated positions are other accounts, which it neither reads nor trades, and so
  are the further trader accounts that a wallet can open."""

  symbol: str
  """Phoenix's symbol, case-sensitive (`SOL`, `kBONK`)."""
  CANDLE_INTERVALS = history.CANDLE_INTERVALS
  COMPOSES_MARGIN: ClassVar[bool] = True
  MARGIN_TURNS_AROUND: ClassVar[bool] = True

  @property
  def market_id(self) -> str:
    """Phoenix's symbol."""
    return self.symbol

  @property
  def exchange_id(self) -> str:
    """The one exchange, `'perp'`."""
    return 'perp'

  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    """The whole REST book. Phoenix does not say when it was taken, so `time` is `None`.

    Args:
      levels: Keep at most this many levels per side.
      settings: Unused: Phoenix has no depth settings.
    """
    return await books.depth(self.shared, self.symbol, levels=levels)

  def depth_stream(
    self,
    *,
    levels: int | None = None,
    queue_size: int = 1,
    overflow: OverflowPolicy = 'latest',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Book]]:
    """The book as it changes, whole in every message, with its time to the second.
    Consumers of one market share a single upstream.

    Args:
      levels: Keep at most this many levels per side.
      queue_size: Books buffered for this subscriber.
      overflow: What to do when the buffer is full.
      settings: Unused: Phoenix has no depth settings.
    """
    return books.depth_stream(
      self.shared, self.symbol, levels=levels, queue_size=queue_size, overflow=overflow
    )

  async def rules(self, *, refetch: bool = False) -> Rules:
    """The steps, and the fees before any multiplier of the account. Phoenix has no minimum
    order. `api` is false while the market takes no orders of every kind, and for one that
    takes isolated positions only."""
    m = await self.shared.market(self.symbol, refetch=refetch)
    return Rules(
      fee_asset=COLLATERAL,
      tick_size=tick_size(m),
      step_size=step_size(m),
      fees=Fees.symmetric(maker=m['makerFee'], taker=m['takerFee']),
      api=m['marketStatus'] == 'active' and not m['isolatedOnly'],
      details=m,
    )

  async def fees(self, *, refetch: bool = False) -> Fees:
    """The account's maker and taker rates on the market."""
    return await account.fees(self.shared, self.symbol, refetch=refetch)

  def candles(
    self, interval: CandleInterval, start: datetime, end: datetime
  ) -> PaginatedResponse[Candle]:
    """Trade candles opening in `[start, end)`, oldest first. Those without a trade are left
    out: Phoenix fills them with its mark price, or with another exchange's prices for the
    time before it listed the market."""
    self.check_candles(interval, start, end)
    return PaginatedResponse(
      history.candles(self.shared, self.symbol, interval, start, end)
    )

  async def query_order(self, id: str) -> OrderState | None:
    """Look up an order. While it rests, its size and fill leave out what it filled on
    arrival, unless this client sent it; once it has ended, they are whole.

    An order that was just placed or has just ended can be missing for a moment. For an
    order that this client sent in the last day, `None` comes after reading those that ended
    since. For any other it comes after reading all of the account's ended orders in the
    market, which can take minutes for a wallet with many.

    The signature of a transaction, the id of an order that never rested, is looked up in
    the Solana node. It gives the resting order if there is one. For one that never rested
    it is `None` unless this client sent it, less than a day ago: `trades_history` has its
    fills.

    Raises:
      ValueError: The id is not one of Phoenix's.
      AuthError: It is a signature, and no node was configured.
      NetworkError: It is a signature that the node does not know: it may still land.
      ApiError: It is a signature whose events cannot be read: an order may rest.
    """
    return await orders.query_order(self.shared, self.symbol, id)

  async def open_orders(self) -> Sequence[OrderState]:
    """The account's resting orders in the market, take profits and stop losses left out.
    Their size and fill are those of the part that went to rest, and whole for those that
    this client sent in the last day.

    A reduce-only order shrinks with the position, so its size is what it filled and what is
    left. What such an order filled is read from the account's fills, back to the one that
    opened the position or to when this client sent the order. That can lag for a moment, and
    is slow for a position with thousands of fills."""
    return await account.open_orders(self.shared, self.symbol)

  def random_client_order_id(self) -> str:
    """32 random hexadecimal digits, the form that `place_order` takes."""
    return orders.random_client_order_id()

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    """Sign an order, send it through the Solana node and wait until it lands, for up to two
    minutes. `POST_ONLY` never takes, and `MARKET` never fills worse than `price`.

    `settings['phoenix']` takes `reduce_only`, `valid_for` and `priority_fee`. A `MARKET`
    order is valid for 10 seconds by default. One that lands later does nothing and raises
    `NetworkError`.

    The id is `<price>:<sequence>` for an order that rests, with what it filled on arrival
    in `filled_qty`; otherwise it is the signature of the transaction, and `filled_qty` is
    final.

    A `client_order_id` is 32 lowercase hexadecimal digits. Placing an order again with the
    same one gives the first order, and never sends a second. This client remembers it for a
    day after the outcome is known. It can be used again once nothing was placed.

    Raises:
      AuthError: There is no key, or it may not trade for the wallet.
      OrderRejected: Phoenix refused the order: nothing rests or filled.
      BadRequest: It is not valid, or its client order id is another order's. Not sent.
      NotSupported: The market takes isolated positions only.
      ValueError: The settings are not Phoenix's.
      RateLimited: Nothing was sent.
      NetworkError: The outcome is unknown, unless it says that nothing was sent or done.
        Placing the same order again with the same client order id finds out.
      ApiError: Solana refused the transaction, as without SOL for its fee, and the message
        says that nothing was done; or that the outcome cannot be read.
    """
    response = await orders.place_order(
      self.shared, self.symbol, order, settings=settings
    )
    if parse_id(response.id) is None:
      return response
    else:
      return await wait_final(
        response, lambda: inactive_fill(self, response.id), confirm
      )

  async def cancel_order(self, id: str, *, settings: Settings = {}) -> Any:
    """Cancel an order by id, and wait until the cancel lands; see `cancel_orders`."""
    return await self.cancel_orders([id], settings=settings)

  async def cancel_orders(self, ids: Sequence[str], *, settings: Settings = {}) -> Any:
    """Cancel orders by id, 20 in each transaction, and wait until all have landed. The
    signature of a transaction cancels the order that it left resting. The `priority_fee` of
    `settings['phoenix']` is for each transaction.

    Raises:
      AuthError: There is no key.
      ValueError: An id or the settings are not Phoenix's. Nothing is sent.
      OrderNotFound: The orders it names do not rest. The others are cancelled.
      ApiError: The orders it names may still rest, as with a `NetworkError`. The others are
        cancelled. A signature that the node does not know is one of them.
    """
    return await orders.cancel_orders(self.shared, self.symbol, ids, settings=settings)

  async def cancel_open_orders(self, *, settings: Settings = {}) -> Any:
    """Cancel every resting order of the account in the market, in one transaction. Take
    profits and stop losses stay."""
    return await orders.cancel_open_orders(self.shared, self.symbol, settings=settings)

  async def replace_order(
    self, id: str, order: Order, *, settings: Settings = {}
  ) -> OrderResponse:
    """Cancel, then place, in two transactions. All that can be checked of the new order is
    checked first: a wrong size, price, setting or client order id, or one already used,
    raises and leaves the old order resting.

    Once the cancel has landed the old order is gone, and an error is about the new one: that
    nothing was sent does not mean that the old one still rests. When the cancel is not proven
    the error says so, and nothing is placed."""
    await orders.check_new(self.shared, self.symbol, order, settings=settings)
    return await super().replace_order(id, order, settings=settings)

  def trades_history(self, start: datetime, end: datetime) -> PaginatedResponse[Trade]:
    """The account's fills, newest first, inclusive bounds. The taker fills of an order that
    still rests have no `order_id`.

    A maker fill can lack its `client_order_id`: it is known for orders that this client sent
    in the last day, and for those read to find the orders of taker fills. That reads back
    every order that ended since the taker fill, cancelled ones included: minutes for a wallet
    that cancels thousands an hour."""
    return PaginatedResponse(
      history.trades_history(self.shared, self.symbol, start, end)
    )

  def trades_stream(
    self,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Trade]]:
    """The account's new fills on this market, from the one stream every market shares.
    Phoenix does not say there which order a fill is of. That is known for the taker fills of
    the orders this client sent in the last day; the others, every maker fill included, have
    no `order_id`. `trades_history` has them."""
    return history.trades_stream(
      self.shared, self.symbol, queue_size=queue_size, overflow=overflow
    )

  async def perp_position(self, *, ttl: timedelta | None = None) -> PerpPosition:
    """The signed position, its entry price and Phoenix's liquidation estimate."""
    return await account.perp_position(self.shared, self.symbol, ttl=ttl)

  async def perp_collateral(self, *, ttl: timedelta | None = None) -> PerpCollateral:
    """The account's one cross pool, whatever the market. The equity discounts collateral
    that is not USDC, as Phoenix does to liquidate."""
    return await account.collateral(self.shared, ttl=ttl)

  async def collateral_id(self) -> str:
    """The cross pool, `<account_id>:perp`, for every market."""
    return f'{self.account_id}:{self.exchange_id}'

  async def leverage(self, *, ttl: timedelta | None = None) -> Decimal:
    """The most leverage the market gives a position of the size held: Phoenix has no
    leverage setting, and lowers it by tiers as the position grows."""
    return await account.leverage(self.shared, self.symbol, ttl=ttl)

  async def set_leverage(self, leverage: Decimal) -> Any:
    """Not supported: Phoenix has no leverage setting."""
    raise NotSupported('Phoenix has no leverage setting')

  async def remaining_position_limit(
    self, *, ttl: timedelta | None = POSITION_LIMIT_TTL
  ) -> RemainingPositionLimit:
    """The room under the market's open-interest cap: the same for everyone, and in both
    directions. Needs no account."""
    return await account.remaining_position_limit(self.shared, self.symbol, ttl=ttl)

  async def margin_funding(self, *, ttl: timedelta | None) -> PerpCollateral:
    """What funds new orders, for `margin()`: see `account.margin_funding`."""
    return await account.margin_funding(self.shared, self.symbol, ttl=ttl)

  async def margin_limits(self, *, ttl: timedelta | None) -> RemainingPositionLimit:
    """The room within the first leverage tier, for `margin()`: see
    `account.margin_limits`."""
    return await account.margin_limits(self.shared, self.symbol, ttl=ttl)

  async def margin_mark(self, *, ttl: timedelta | None) -> Decimal:
    """The mark price, for `margin()`."""
    return (await self.shared.market_stats(self.symbol, ttl=ttl))['mark_price']

  async def index(self, *, settings: Settings = {}) -> Decimal:
    """The market's oracle price."""
    return (await self.shared.market_stats(self.symbol, ttl=None))['oracle_price']

  async def next_funding(self, *, ttl: timedelta | None = None) -> NextFunding:
    """Phoenix's estimate for the interval under way, positive when longs pay, and when it
    is paid."""
    market = await self.shared.market(self.symbol)
    return parse_next_funding(
      await self.shared.market_stats(self.symbol, ttl=ttl), market
    )

  def funding_rates(
    self, start: datetime | None = None, end: datetime | None = None
  ) -> PaginatedResponse[FundingRate]:
    """Settled hourly rates, newest first, inclusive bounds."""
    return PaginatedResponse(
      history.funding_rates(self.shared, self.symbol, start, end)
    )

  def funding_payments(
    self, start: datetime, end: datetime
  ) -> PaginatedResponse[FundingPayment]:
    """The account's hourly funding on the market, newest first, inclusive bounds, positive
    when received, in USDC."""
    return PaginatedResponse(
      history.funding_payments(self.shared, self.symbol, start, end)
    )
