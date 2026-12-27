"""What a pair and a contract do alike: the live book, candles, and what needs an account."""

from abc import abstractmethod
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from typing_extensions import (
  AsyncContextManager,
  AsyncGenerator,
  AsyncIterable,
  AsyncIterator,
  Awaitable,
  Callable,
  ClassVar,
  NoReturn,
  Sequence,
)
from tribulnation.sdk.core import (
  NetworkError,
  OverflowPolicy,
  PaginatedResponse,
  Subscription,
)
from tribulnation.sdk.market import (
  Book,
  Candle,
  CandleInterval,
  Market,
  Order,
  OrderResponse,
  OrderState,
  Settings,
  Trade,
  candle_windows,
  detached_books,
)

from .mixin import VenueMixin

SECOND = timedelta(seconds=1)
"""The resolution of Gate's candle bounds, which are both inclusive."""


def check_levels(levels: int | None):
  """Refuse a number of levels that asks for nothing.

  Raises:
    ValueError: It is below 1.
  """
  if levels is not None and levels < 1:
    raise ValueError(f'Book levels must be positive, not {levels}')


def needs_account(method: str) -> NoReturn:
  """Refuse a method that is not built yet.

  Raises:
    NotImplementedError: Always.
  """
  raise NotImplementedError(f'Gate: {method} is not implemented, only market data is')


@dataclass(frozen=True, kw_only=True)
class GateTradingMarket(VenueMixin, Market):
  """One market of either exchange."""

  CANDLE_INTERVALS = frozenset({'1m', '5m', '15m', '1h', '4h', '1d'})
  CANDLES_PAGE: ClassVar[int]
  """The most candles that Gate sends per request."""

  symbol: str
  """Gate's name of the pair or the contract."""

  @property
  def market_id(self) -> str:
    """Gate's name of the pair or the contract, such as `BTC_USDT`."""
    return self.symbol

  @abstractmethod
  async def open_book(
    self,
  ) -> tuple[AsyncIterable[Book], Callable[[], Awaitable[object]]]:
    """Open the market's channel of books: the stream, and what closes it."""

  async def subscribe_book(
    self,
  ) -> tuple[AsyncIterable[Book], Callable[[], Awaitable[object]]]:
    """Open the channel for the readers to share.

    Raises:
      NetworkError: The channel is still closing after its last reader left.
    """
    try:
      return await self.open_book()
    except RuntimeError as exc:
      raise NetworkError(
        f'The previous subscription to the book of {self.id} is still closing'
      ) from exc

  @abstractmethod
  async def candle_page(
    self, interval: CandleInterval, *, start: datetime, end: datetime
  ) -> Sequence[Candle]:
    """The candles between two times, both inclusive, oldest first, in one request."""

  @asynccontextmanager
  async def depth_stream(
    self,
    *,
    levels: int | None = None,
    queue_size: int = 1,
    overflow: OverflowPolicy = 'latest',
    settings: Settings = {},
  ) -> AsyncGenerator[AsyncIterable[Book]]:
    """Subscribe to the order book: 400 levels per side, changing every 100 ms.

    Every reader of the market shares one subscription, trimmed to `levels` for each. It
    ends for all of them with any SDK `Error`: a `NetworkError` when the connection drops
    or a message is lost. Subscribing again starts from a whole book.
    """
    check_levels(levels)
    subscription = self.cache.books.setdefault(
      self.id, Subscription[Book].of(self.subscribe_book)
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
      # Gate drops the fraction of a second, and has nothing between equal bounds.
      last = max(upper - datetime.resolution, lower + SECOND)
      rows = await self.candle_page(interval, start=lower, end=last)
      if kept := [row for row in rows if lower <= row.time < upper]:
        yield kept

  async def open_orders(self) -> Sequence[OrderState]:
    """Not implemented yet."""
    return needs_account('open_orders')

  def trades_history(self, start: datetime, end: datetime) -> PaginatedResponse[Trade]:
    """Not implemented yet."""
    return needs_account('trades_history')

  def trades_stream(
    self,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Trade]]:
    """Not implemented yet."""
    return needs_account('trades_stream')

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    """Not implemented yet."""
    return needs_account('place_order')

  async def cancel_order(self, id: str, *, settings: Settings = {}) -> object:
    """Not implemented yet."""
    return needs_account('cancel_order')
