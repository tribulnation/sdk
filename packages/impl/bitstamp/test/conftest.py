"""A stand-in Bitstamp client answering with replies recorded from the public API, so no
test opens a connection.

The files in `fixtures/` are replies of 2026-12-23, cut to a few markets and levels:

- `markets.json`, `tickers.json`: two spot markets with prices (`EUR/USD` with an index
  price), one without asks (`ATOM/USD`), one disabled (`PNUT/USD`) and two perpetuals.
- `ticker.json`, `order_book.json`, `order_book_message.json`: `BTC/USD-PERP`.
- `funding_rate.json`: `GOLD/USD-PERP`, whose next charge skips one.
- `candles.json`: 13 hourly candles of `BTC/USD`.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pydantic import TypeAdapter
import pytest
from typing_extensions import TypeVar, cast
from typed_bitstamp import Bitstamp
from typed_bitstamp.core.exc import ApiError as ClientApiError
from typed_bitstamp.market.funding_rate import CurrentFundingRate
from typed_bitstamp.market.funding_rate_history import (
  FundingRateHistory,
  FundingRates,
  HistoricalFundingRate,
)
from typed_bitstamp.market.markets import MarketInfo
from typed_bitstamp.market.ohlc import Candle, CandlesReply
from typed_bitstamp.market.order_book import MarketOrderBook
from typed_bitstamp.market.ticker import MarketTicker
from typed_bitstamp.market.tickers import ListedTicker
from typed_bitstamp.streams.public.order_book import OrderBookMessage
from typed_core.util import Stream, StreamManager

from tribulnation.bitstamp import BitstampMarket
from tribulnation.bitstamp.core import Shared

T = TypeVar('T')
FIXTURES = Path(__file__).parent / 'fixtures'
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def recorded(name: str, type: type[T]) -> T:
  """A recorded reply, parsed as the client parses it."""
  return TypeAdapter(type).validate_json((FIXTURES / f'{name}.json').read_bytes())


class FakeMarket:
  """The public REST operations. A test can change the replies."""

  def __init__(self):
    self.requests: list[tuple[str, dict[str, object]]] = []
    """Every operation requested, with its arguments."""
    self.errors: list[Exception | None] = []
    """What the next requests raise, in order; `None` lets one through."""
    self.market_rows = recorded('markets', list[MarketInfo])
    self.ticker_rows = recorded('tickers', list[ListedTicker])
    self.ticker_row = recorded('ticker', MarketTicker)
    self.book = recorded('order_book', MarketOrderBook)
    self.candles = recorded('candles', list[Candle])
    self.funding = recorded('funding_rate', CurrentFundingRate)
    self.charges: list[HistoricalFundingRate] = []
    """Every past charge, oldest first."""

  def request(self, operation: str, **arguments: object):
    """Record a request, and fail it if a test said so."""
    self.requests.append((operation, arguments))
    if self.errors and (error := self.errors.pop(0)) is not None:
      raise error

  async def markets(self) -> list[MarketInfo]:
    """Every market."""
    self.request('markets')
    await asyncio.sleep(0)  # Lets another caller in before the reply.
    return self.market_rows

  async def tickers(self) -> list[ListedTicker]:
    """The ticker of every market."""
    self.request('tickers')
    return self.ticker_rows

  async def ticker(self, market_symbol: str) -> MarketTicker:
    """The ticker of one market."""
    self.request('ticker', market_symbol=market_symbol)
    return self.ticker_row

  async def order_book(self, market_symbol: str, *, group: int) -> MarketOrderBook:
    """The whole book of one market."""
    self.request('order_book', market_symbol=market_symbol, group=group)
    return self.book

  async def ohlc(
    self, market_symbol: str, *, step: int, limit: int, end: datetime
  ) -> CandlesReply:
    """The `limit` slots up to the one containing `end`, as Bitstamp counts them: slots
    without a candle yet count too."""
    self.request('ohlc', market_symbol=market_symbol, step=step, limit=limit, end=end)
    assert 1 <= limit <= 1000
    width = timedelta(seconds=step)
    last = end - (end - EPOCH) % width
    rows = [c for c in self.candles if last - limit * width < c['timestamp'] <= last]
    return {'data': {'ohlc': rows}}

  async def funding_rate(self, market_symbol: str) -> CurrentFundingRate:
    """The current funding rate of one perpetual."""
    self.request('funding_rate', market_symbol=market_symbol)
    return self.funding

  funding_rate_history_paged = FundingRateHistory.funding_rate_history_paged

  async def funding_rate_history(
    self,
    market_symbol: str,
    *,
    limit: int | None = None,
    since_timestamp: datetime | None = None,
    until_timestamp: datetime | None = None,
    validate: bool | None = None,
  ) -> FundingRates:
    """The newest 100 charges of a range in whole seconds, or Bitstamp's error for a
    range without any."""
    self.request('funding_rate_history', market_symbol=market_symbol)
    rows = [
      row
      for row in self.charges
      if (
        since_timestamp is None
        or row['timestamp'] >= since_timestamp.replace(microsecond=0)
      )
      and (until_timestamp is None or row['timestamp'] <= until_timestamp)
    ]
    if not rows:
      message = 'Cannot fetch funding rate history for market BTC/USD-PERP'
      raise ClientApiError(400, {'message': message})
    return {'market': 'BTC/USD-PERP', 'funding_rate_history': rows[-100:]}


class FakeStreams:
  """The public channels. Every subscription reads from the same `messages`."""

  def __init__(self):
    self.subscribed: list[str] = []
    """The symbol of every subscription made."""
    self.unsubscribed: list[str] = []
    """The symbol of every subscription ended."""
    self.messages: asyncio.Queue[OrderBookMessage | Exception] = asyncio.Queue()
    """What the channel pushes; an exception drops the connection."""
    self.connect_errors: list[Exception] = []
    """What the next subscriptions raise, in order."""

  def order_book(
    self, market_symbol: str
  ) -> StreamManager[OrderBookMessage, None, None]:
    """Subscribe to the book of one market."""

    async def pushed():
      """Yield each message put in the queue."""
      while True:
        message = await self.messages.get()
        if isinstance(message, Exception):
          raise message
        yield message

    async def unsubscribe():
      """Record the end of the subscription."""
      self.unsubscribed.append(market_symbol)

    async def connect() -> Stream[OrderBookMessage, None, None]:
      """Record the subscription, and fail it if a test said so."""
      if self.connect_errors:
        raise self.connect_errors.pop(0)
      self.subscribed.append(market_symbol)
      return Stream(reply=None, stream=pushed(), unsubscribe=unsubscribe)

    return StreamManager(connect)


class FakeSections:
  """The sections of `client.streams`."""

  def __init__(self):
    self.public = FakeStreams()


class Fake:
  """The parts of the client that the package uses."""

  def __init__(self):
    self.market = FakeMarket()
    self.streams = FakeSections()


@pytest.fixture
def fake() -> Fake:
  """A client answering with the recorded replies."""
  return Fake()


@pytest.fixture
def venue(fake: Fake) -> BitstampMarket:
  """The venue over `fake`."""
  return BitstampMarket(shared=Shared(client=cast(Bitstamp, fake)))


@pytest.fixture
def book_message() -> OrderBookMessage:
  """A recorded snapshot of `BTC/USD-PERP`, with 100 levels per side."""
  return recorded('order_book_message', OrderBookMessage)
