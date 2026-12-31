"""What a pair and a contract do alike: books, candles, fees, orders and fills."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from typing_extensions import AsyncContextManager, AsyncIterable, Sequence
from typed_okx.trade.schemas import CanceledOrder
from tribulnation.sdk.core import (
  BadRequest,
  Error,
  OrderNotFound,
  OverflowPolicy,
  PaginatedResponse,
)
from tribulnation.sdk.market import (
  Book,
  CancelAfter,
  Candle,
  CandleInterval,
  Fees,
  Market,
  Order,
  OrderResponse,
  OrderState,
  Settings,
  Trade,
)
from tribulnation.sdk.util import confirm_each, inactive_fill, wait_final

from . import account, history, parse, streams, trading
from .errors import NOT_FOUND, error_code
from .mixin import OkxMarketBase
from .orders import native_order, random_client_order_id

BOOK_LEVELS = 400
"""The most levels per side of OKX's `books` and of the stream. Its `books-full` has 5000, at
a lower rate limit, and is not used."""
FEES_TTL = timedelta(hours=1)
"""How long the account's fee rates are reused."""
SHORTEST_TIMER = timedelta(seconds=10)
"""The shortest cancel-all timer."""
LONGEST_TIMER = timedelta(seconds=120)
"""The longest cancel-all timer."""


def check_levels(levels: int | None):
  """Refuse a number of levels that asks for nothing.

  Raises:
    ValueError: It is below 1.
  """
  if levels is not None and levels < 1:
    raise ValueError(f'Book levels must be positive, not {levels}')


@dataclass(frozen=True, kw_only=True)
class OkxTradingMarket(OkxMarketBase, Market):
  """The methods that differ only in units and in OKX's instrument type."""

  CANDLE_INTERVALS = frozenset(history.BARS)

  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    """Fetch the order book, at most 400 levels per side, which is also the default."""
    check_levels(levels)
    size = min(levels or BOOK_LEVELS, BOOK_LEVELS)
    row = await self.only_row(lambda: self.client.market.books(self.market_id, sz=size))
    return parse.book(
      bids=row['bids'], asks=row['asks'], time=row['ts'], size=self.instrument.size
    )

  def depth_stream(
    self,
    *,
    levels: int | None = None,
    queue_size: int = 1,
    overflow: OverflowPolicy = 'latest',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Book]]:
    """Subscribe to the order book: 400 levels per side, changing every 100 ms.

    `levels=1` reads OKX's faster `bbo-tbt` instead, which sends the best bid and ask at
    most every 10 ms, when they change, timed by the matching engine.

    Every reader of the market and channel shares one subscription, trimmed to `levels`
    for each. It ends for all of them with any SDK `Error`: a `NetworkError` when the
    connection drops or a message of `books` is lost. Subscribing again starts from a new
    snapshot.
    """
    check_levels(levels)
    return streams.depth_stream(
      self, levels=levels, queue_size=queue_size, overflow=overflow
    )

  async def fees(self, *, refetch: bool = False) -> Fees:
    """Fetch the account's rates on this market, reused for an hour unless `refetch`.

    Raises:
      MissingData: OKX does not send one maker and one taker rate for it.
    """
    row = self.instrument.row
    trade_fee = self.client.account.trade_fee

    async def fetch() -> Fees:
      """The rates of the pair, or of the contract's family."""
      if row['instType'] == 'SPOT':
        answer = await self.only_row(lambda: trade_fee('SPOT', inst_id=self.market_id))
      else:
        answer = await self.only_row(
          lambda: trade_fee(row['instType'], inst_family=row['instFamily'])
        )
      return account.fees(answer, self.market_id)

    return await self.cache.reads.read(
      ('fees', self.market_id), fetch, ttl=None if refetch else FEES_TTL
    )

  def candles(
    self, interval: CandleInterval, start: datetime, end: datetime
  ) -> PaginatedResponse[Candle]:
    """Fetch trade candles opening within `[start, end)`, newest first.

    OKX keeps years of them, and answers with nothing before that. Its prices are as they
    were traded, not adjusted for stock splits.
    """
    self.check_candles(interval, start, end)
    return PaginatedResponse(history.candles(self, interval, start, end))

  async def query_order(self, id: str) -> OrderState | None:
    """Read one order of this market, `None` when OKX does not have it.

    OKX keeps an order that was cancelled without a fill for 2 hours only.

    Raises:
      BadRequest: `id` is not in the form of OKX's order IDs.
    """
    try:
      row = await self.only_row(
        lambda: self.client.trade.order(inst_id=self.market_id, ord_id=id)
      )
    except Error as exc:
      if error_code(exc) != NOT_FOUND:
        raise
    else:
      return parse.order_state(row, self.instrument.size)

  async def open_orders(self) -> Sequence[OrderState]:
    """Fetch the open orders of this market.

    Trigger, stop, trailing, iceberg, TWAP, grid and spread orders placed elsewhere are
    not in it, though they can hold money. On a pair, margin orders placed elsewhere are.
    """
    rows = await self.client.trade.orders_pending_paged(inst_id=self.market_id).via(
      self.call_okx
    )
    return [parse.order_state(row, self.instrument.size) for row in rows]

  def trades_stream(
    self,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Trade]]:
    """Subscribe to the account's fills on this market.

    Every market shares one subscription to the account's orders, so `queue_size` counts
    the fills of all of them, and a message that cannot be read ends the stream for all. It
    ends with any SDK `Error`. Fills made while disconnected are not sent later: read
    `trades_history` after subscribing again. On a pair, it includes the fills of margin
    orders placed elsewhere.
    """
    return streams.trades_stream(self, queue_size=queue_size, overflow=overflow)

  def random_client_order_id(self) -> str:
    """32 random hexadecimal digits. OKX takes up to 32 letters and digits."""
    return random_client_order_id()

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    """Place an order, which OKX discards if it arrives more than 5 seconds late.

    `MARKET` is an immediate-or-cancel limit at `price`, moved to the tick on the safe
    side; OKX may improve it to its own price limit. No other price and no size is
    rounded. `settings={'okx': {'reduce_only': True}}` only reduces a perpetual position:
    OKX can shrink or cancel such an order by itself. A `POST_ONLY` order that would take
    is accepted, then cancelled by OKX.

    The order is sent once. If its outcome is unknown, the error has its client order ID
    and says when to look for it: do that instead of retrying, since an ID only protects
    against a second order while the first is open.

    Raises:
      ValueError: The size or the price is off its step or its bounds, or a setting is
        unknown. Any setting is on spot. Nothing is sent.
      NotImplementedError: The account's modes do not serve such orders. Nothing is sent.
      OrderRejected: OKX refused it with a code that proves that there is no order.
      ApiError: Any other answer, a position limit or too little balance included. The
        order may exist whenever the text says so. That can also be a `RateLimited`, with
        code 50013 or without a code, or an `AuthError`.
      NetworkError: OKX could not be reached, or did not answer. The order may exist.
      ValidationError: OKX's answer could not be read. The order may exist.
    """
    venue = await trading.preflight(self, settings)
    native = native_order(order, await self.current(), venue)
    return await self.confirmed(await trading.place(self, native), confirm)

  async def confirmed(
    self, response: OrderResponse, confirm: timedelta | None
  ) -> OrderResponse:
    """The response with the order's fill, if it is final within `confirm`."""
    return await wait_final(response, lambda: inactive_fill(self, response.id), confirm)

  async def place_orders(
    self,
    orders: Sequence[Order],
    *,
    settings: Settings = {},
    confirm: timedelta | None = None,
  ) -> Sequence[OrderResponse | Exception]:
    """Place several orders, 20 per request, each as `place_order` does.

    An invalid order gets its `ValueError` and is not sent. The other requests are still
    sent after one whose outcome is unknown.

    Raises:
      ValueError: A setting is unknown. Nothing is sent.
      NotImplementedError: The account's modes do not serve such orders. Nothing is sent.
    """
    venue = await trading.preflight(self, settings)
    results = await trading.place_all(self, orders, venue)
    return await confirm_each(
      orders, results, lambda _, response: self.confirmed(response, confirm)
    )

  async def replace_order(
    self, id: str, order: Order, *, settings: Settings = {}
  ) -> OrderResponse:
    """Cancel `id`, then place `order`, once `order` passes the checks of `place_order`.

    OKX accepts a cancel before it is done, so `id` can still fill while `order` is
    placed, and both can.

    Raises:
      ValueError: `order` or its settings are invalid; `id` still rests.
      NotImplementedError: The account's modes do not serve such orders; `id` still rests.
      OrderRejected: OKX refused `order`; `id` is gone.
    """
    venue = await trading.preflight(self, settings)
    native = native_order(order, await self.current(), venue)
    try:
      await self.cancel_order(id)
    except OrderNotFound:
      pass
    return await trading.place(self, native)

  async def replace_orders(
    self, orders: Sequence[tuple[str, Order]], *, settings: Settings = {}
  ) -> Sequence[OrderResponse | Exception]:
    """Replace several orders at the same time, each as `replace_order` does.

    Raises:
      ValueError: A setting is unknown. Nothing is sent.
      NotImplementedError: The account's modes do not serve such orders. Nothing is sent.
    """
    await trading.preflight(self, settings)
    return await super().replace_orders(orders, settings=settings)

  async def cancel_order(self, id: str, *, settings: Settings = {}) -> CanceledOrder:
    """Ask OKX to cancel an order. It answers before it does, so the order can still fill.

    Raises:
      OrderNotFound: The order filled, was cancelled or never existed.
    """
    return await trading.cancel(self, id)

  async def cancel_orders(
    self, ids: Sequence[str], *, settings: Settings = {}
  ) -> Sequence[CanceledOrder | Error]:
    """Cancel several orders, 20 per request: OKX's answer or the error of each."""
    return await trading.cancel_all(self, ids)

  async def cancel_open_orders(
    self, *, settings: Settings = {}
  ) -> Sequence[CanceledOrder]:
    """Cancel what `open_orders` lists, and nothing that it misses.

    Raises:
      Error: An order could not be cancelled, and may still be open.
    """
    orders = await self.open_orders()
    return await trading.cancel_open(self, [order.id for order in orders])

  async def cancel_all_after(self, after: timedelta) -> CancelAfter:
    """Set OKX's timer, 10 to 120 whole seconds, which cancels every order of the account
    except spread orders. `timedelta(0)` stops it.

    Raises:
      BadRequest: `after` is out of bounds, or not in whole seconds.
    """
    if after.microseconds:
      raise BadRequest(f'OKX takes whole seconds for its cancel-all timer, not {after}')
    timer = CancelAfter.checked(
      after, scope='account', min_after=SHORTEST_TIMER, max_after=LONGEST_TIMER
    )
    seconds = Decimal(int(after.total_seconds()))
    await self.only_row(lambda: self.client.trade.cancel_all_after(seconds))
    return timer
