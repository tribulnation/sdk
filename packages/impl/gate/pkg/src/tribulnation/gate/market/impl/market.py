"""What a pair and a contract do alike: the live book, candles, fills and orders."""

from abc import abstractmethod
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from typing_extensions import (
  AsyncGenerator,
  AsyncIterable,
  AsyncIterator,
  Awaitable,
  Callable,
  ClassVar,
  Sequence,
)
from tribulnation.sdk.core import (
  BadRequest,
  OrderNotFound,
  OverflowPolicy,
  PaginatedResponse,
)
from tribulnation.sdk.market import (
  Book,
  CancelAfter,
  Candle,
  CandleInterval,
  Market,
  Order,
  OrderResponse,
  Settings,
  Trade,
  candle_windows,
  detached_books,
)
from tribulnation.sdk.util import inactive_fill, wait_final

from . import history, trading
from .mixin import BookLevel, VenueMixin
from .orders import random_client_order_id
from .parse import Fill
from .streams import once, shared

SECOND = timedelta(seconds=1)
"""The resolution of Gate's candle bounds."""
FEES_TTL = timedelta(hours=1)
"""How long the account's fee rates are reused."""
SHORTEST_TIMER = timedelta(seconds=5)
"""The shortest cancel-all timer. Gate documents no longest one."""


def check_levels(levels: int | None):
  """Refuse a number of levels that asks for nothing.

  Raises:
    ValueError: It is below 1.
  """
  if levels is not None and levels < 1:
    raise ValueError(f'Book levels must be positive, not {levels}')


@dataclass(frozen=True, kw_only=True)
class GateTradingMarket(VenueMixin, Market):
  """One market of either exchange."""

  CANDLE_INTERVALS = frozenset({'1m', '5m', '15m', '1h', '4h', '1d'})
  ESTIMATE_FEEDS = ({'levels': 1}, {'levels': 50}, {})
  CANDLES_PAGE: ClassVar[int]
  """How many candles to ask for per request: one less than Gate sends."""

  symbol: str
  """Gate's name of the pair or the contract."""
  size: Decimal
  """Base units per unit of Gate's sizes."""

  @property
  def market_id(self) -> str:
    """Gate's name of the pair or the contract, such as `BTC_USDT`."""
    return self.symbol

  @abstractmethod
  async def open_book(
    self, level: BookLevel
  ) -> tuple[AsyncIterable[Book], Callable[[], Awaitable[object]]]:
    """Open the market's channel of books of `level` levels: the stream, and what closes
    it."""

  @abstractmethod
  async def open_quotes(
    self,
  ) -> tuple[AsyncIterable[Book], Callable[[], Awaitable[object]]]:
    """Open the market's channel of the best bid and ask: the stream, and what closes it."""

  @abstractmethod
  async def candle_page(
    self, interval: CandleInterval, *, start: datetime, end: datetime
  ) -> Sequence[Candle]:
    """The candles between two times, oldest first, in one request."""

  @asynccontextmanager
  async def depth_stream(
    self,
    *,
    levels: int | None = None,
    queue_size: int = 1,
    overflow: OverflowPolicy = 'latest',
    settings: Settings = {},
  ) -> AsyncGenerator[AsyncIterable[Book]]:
    """Subscribe to the order book: 400 levels per side, changing every 100 ms, or 50
    changing every 20 ms when `levels` is 2 to 50.

    `levels=1` reads Gate's faster channel of the best bid and ask instead. It sends
    nothing until they change, so the first book of a quiet market can take minutes.

    Every reader of the market and channel shares one subscription, trimmed to `levels`
    for each. It ends for all of them with any SDK `Error`: a `NetworkError` when the
    connection drops or a message of the 50 or 400 levels is lost. Subscribing again to those
    starts from a whole book.
    """
    check_levels(levels)
    if levels == 1:
      subscription = self.cache.quotes.setdefault(
        self.id, shared(self.open_quotes, f'the best bid and ask of {self.id}')
      )
    else:
      level: BookLevel = 50 if levels is not None and levels <= 50 else 400
      subscription = self.cache.books.setdefault(
        (self.id, level),
        shared(lambda: self.open_book(level), f'the {level} levels of {self.id}'),
      )
    async with subscription.subscribe(
      queue_size=queue_size, overflow=overflow
    ) as stream:
      yield detached_books(stream, levels)

  def candles(
    self, interval: CandleInterval, start: datetime, end: datetime
  ) -> PaginatedResponse[Candle]:
    """Fetch trade candles opening within `[start, end)`, oldest first.

    Gate keeps the last 10,000 of each interval: about 7 days of `1m`.

    Raises:
      BadRequest: `start` is older than that.
    """
    self.check_candles(interval, start, end)
    return PaginatedResponse(self.candle_pages(interval, start, end))

  async def candle_pages(
    self, interval: CandleInterval, start: datetime, end: datetime
  ) -> AsyncIterator[Sequence[Candle]]:
    """One page per request. Gate refuses a range that is all in the future."""
    end = max(start, min(end, datetime.now(timezone.utc)))
    for lower, upper in candle_windows(start, end, interval, size=self.CANDLES_PAGE):
      # Gate drops the fraction of a second, and only sometimes has the candle that opens
      # at the end. So ask for a second more, which can bring one candle too many.
      rows = await self.candle_page(interval, start=lower, end=upper + SECOND)
      if kept := [row for row in rows if lower <= row.time < upper]:
        yield kept

  @abstractmethod
  def fill_pages(self, start: datetime, end: datetime) -> AsyncIterator[Sequence[Fill]]:
    """What Gate sends of the market's fills for a window, which can be more."""

  def trades_history(self, start: datetime, end: datetime) -> PaginatedResponse[Trade]:
    """Fetch the account's fills within `[start, end]`, each once.

    On a pair, Gate selects them by when their order ended: a fill of an order that is
    still open, or that ended after `end`, can be missing. It serves about 101,000 of them
    per 30 days, counted back from `end`, and then raises: ask for shorter windows if there
    are more.

    Raises:
      ValueError: A bound has no timezone.
    """
    return PaginatedResponse(self.trade_pages(history.utc(start), history.utc(end)))

  async def trade_pages(
    self, start: datetime, end: datetime
  ) -> AsyncIterator[Sequence[Trade]]:
    """The fills in base units."""
    async for page in history.within(self.fill_pages(start, end), start, end):
      yield [fill.scaled(self.size) for fill in page]

  @abstractmethod
  async def open_fills(
    self,
  ) -> tuple[AsyncIterable[Fill], Callable[[], Awaitable[object]]]:
    """Open the channel of the account's fills on every market of the exchange: the stream,
    and what closes it."""

  @asynccontextmanager
  async def trades_stream(
    self,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
    settings: Settings = {},
  ) -> AsyncGenerator[AsyncIterable[Trade]]:
    """Subscribe to the account's fills on this market.

    Every market of the exchange shares one subscription, so `queue_size` counts the fills
    of all of them, and a message that cannot be read ends the stream for all. It ends with
    any SDK `Error`. Gate does not say that it sends the fills made while disconnected:
    read `trades_history` after subscribing again.
    """

    async def open() -> tuple[AsyncIterable[Fill], Callable[[], Awaitable[object]]]:
      """Open the channel, and drop what it repeats once for every reader."""
      fills, close = await self.open_fills()
      return once(fills), close

    subscription = self.cache.fills.setdefault(
      self.exchange_id, shared(open, f'the fills of {self.exchange_id}')
    )
    async with subscription.subscribe(
      queue_size=queue_size, overflow=overflow
    ) as stream:

      async def own() -> AsyncIterator[Trade]:
        """This market's part of the account's fills."""
        async for fill in stream:
          if fill.market_id == self.symbol:
            yield fill.scaled(self.size)

      yield own()

  def random_client_order_id(self) -> str:
    """`t-` and 28 random hexadecimal digits, the longest ID that Gate takes."""
    return random_client_order_id()

  @abstractmethod
  async def ready(self, order: Order, settings: Settings) -> trading.ReadyOrder:
    """Check an order and what the account allows, sending nothing of it."""

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    """Place an order, which Gate refuses if it arrives more than 5 seconds late.

    `MARKET` is an immediate-or-cancel limit at `price`, moved to the tick on the safe
    side. No other price and no size is rounded. A client order ID is `t-` and 1 to 28
    letters, digits, `_`, `-` or `.`; without one, a random one is sent. On a perpetual,
    `settings={'gate': {'reduce_only': True}}` only reduces the position.

    An order that Gate accepts and ends at once is returned with its ID and what it filled,
    not raised: an immediate one that finds no match, a post-only one that would take, or
    one that would match the account's own. `filled_qty` is `None` when Gate does not say.

    The order is sent once. If its outcome is unknown, the error has its client order ID
    and says when to look for it: do that instead of retrying.

    Raises:
      ValueError: The size or the price is off its step or its bounds, the client order ID
        is not in Gate's form, a setting is unknown, or the contract's size changed. Any
        setting is on spot. Nothing is sent.
      NotImplementedError: The futures account is unified, or not in one-way mode; or
        orders on the pair can be paid in several currencies. Nothing is sent.
      OrderRejected: Gate refused it with a label that says that there is no order.
      PositionLimitExceeded: It would take the position past the risk limit.
      ApiError: Any other answer. The order may exist whenever the text says so.
      NetworkError: Gate could not be reached, or did not answer. The order may exist
        whenever the text says so.
      ValidationError: Gate's answer could not be read. The order may exist.
    """
    placed = await trading.place(await self.ready(order, settings))
    response = placed.response
    if placed.ended and response.filled_qty is not None:
      return response
    else:
      return await wait_final(
        response, lambda: inactive_fill(self, response.id), confirm
      )

  async def replace_order(
    self, id: str, order: Order, *, settings: Settings = {}
  ) -> OrderResponse:
    """Cancel `id`, then place `order`, once `order` passes the checks of `place_order`.

    Raises:
      ValueError: `order` or its settings are invalid; `id` still rests.
      NotImplementedError: The futures account or the pair does not serve such orders;
        `id` still rests.
      OrderRejected: Gate refused `order`; `id` is gone.
    """
    ready = await self.ready(order, settings)
    try:
      await self.cancel_order(id)
    except OrderNotFound:
      pass
    return (await trading.place(ready)).response

  @abstractmethod
  async def start_timer(self, seconds: int) -> object:
    """Set the timer that cancels the orders of this market; 0 stops it."""

  async def cancel_all_after(self, after: timedelta) -> CancelAfter:
    """Set this market's timer, 5 whole seconds or more, which cancels its orders.
    `timedelta(0)` stops it.

    Raises:
      BadRequest: `after` is too short, or not in whole seconds.
    """
    if after.microseconds:
      raise BadRequest(
        f'Gate takes whole seconds for its cancel-all timer, not {after}'
      )
    timer = CancelAfter.checked(after, scope='market', min_after=SHORTEST_TIMER)
    await self.call_gate(lambda: self.start_timer(int(after.total_seconds())))
    return timer
