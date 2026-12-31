"""One-level depth streams read the mini ticker's best bid and ask."""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from typed_core.util import Stream, StreamManager
from typing_extensions import Any, AsyncIterator

from tribulnation.grvt.core import Shared
from tribulnation.grvt.market.markets import (
  GrvtPerpMarket,
  GrvtSpotMarket,
  OrderBookMarket,
)
from tribulnation.sdk.core import skipped
from tribulnation.sdk.market import Book

T0 = datetime(2026, 12, 30, 9, tzinfo=timezone.utc)
BTC = 'BTC_USDT_Perp'
DEEP: dict[str, Any] = {
  'event_time': T0,
  'bids': [{'price': Decimal(100 - i), 'size': Decimal(1)} for i in range(5)],
  'asks': [{'price': Decimal(101 + i), 'size': Decimal(1)} for i in range(5)],
}


def ticker(second: int, **fields: str) -> dict[str, Any]:
  """A `v1.mini.d` frame: only the fields that changed."""
  changed = {name: Decimal(value) for name, value in fields.items()}
  return {'event_time': T0 + timedelta(seconds=second), 'instrument': BTC, **changed}


def snapshot(**fields: str) -> dict[str, Any]:
  """The first frame, with every field."""
  quote = {
    'best_bid_price': '100',
    'best_bid_size': '1',
    'best_ask_price': '101',
    'best_ask_size': '2',
  }
  return ticker(0, mark_price='100.4', **{**quote, **fields})


class Feeds:
  """Both market streams, pushing fixed frames and recording each one's lifetime."""

  def __init__(self, fake: Any, *tickers: dict[str, Any]):
    self.subscribed: list[tuple[str, str, int]] = []
    self.unsubscribed: list[tuple[str, str, int]] = []
    frames: dict[str, list[dict[str, Any]]] = {'mini': list(tickers), 'book': [DEEP]}

    def feed(name: str):
      """The client's method of one feed."""

      def subscribe(instrument: str, *, rate: int) -> StreamManager[Any, Any, Any]:
        """Push the frames, then idle until unsubscribed."""
        topic = name, instrument, rate

        async def rows() -> AsyncIterator[Any]:
          """The frames, then nothing."""
          for frame in frames[name]:
            yield frame
          await asyncio.Event().wait()

        async def unsubscribe():
          """Record the release."""
          self.unsubscribed.append(topic)

        async def connect() -> Stream[Any, Any, Any]:
          """Open the fake subscription."""
          self.subscribed.append(topic)
          return Stream({'num_snapshots': [1]}, rows(), unsubscribe)

        return StreamManager(connect)

      return subscribe

    fake.market_streams.mini_ticker_delta = feed('mini')
    fake.market_streams.orderbook_delta = feed('book')


async def read(shared: Shared, n: int) -> list[Book]:
  """The first `n` one-level books, none skipped."""
  market = GrvtPerpMarket(shared=shared, instrument=BTC)
  async with market.depth_stream(levels=1, queue_size=10, overflow='fail') as books:
    it = aiter(books)
    return [await anext(it) for _ in range(n)]


@pytest.mark.parametrize('cls', [GrvtPerpMarket, GrvtSpotMarket])
@pytest.mark.parametrize(
  ('levels', 'feed', 'served'),
  [(1, ('mini', BTC, 0), 1), (2, ('book', BTC, 50), 2), (None, ('book', BTC, 50), 5)],
)
async def test_one_level_reads_the_mini_ticker(
  shared: Shared,
  fake: Any,
  cls: type[OrderBookMarket],
  levels: int | None,
  feed: tuple[str, str, int],
  served: int,
):
  """`levels=1` subscribes to every mini ticker change, anything else to the book."""
  feeds = Feeds(fake, snapshot())
  async with cls(shared=shared, instrument=BTC).depth_stream(levels=levels) as books:
    book = await anext(aiter(books))
  assert feeds.subscribed == feeds.unsubscribed == [feed]
  assert (book.best_bid.price, book.best_bid.qty) == (100, 1)
  assert len(book.bids) == len(book.asks) == served
  assert book.time == T0


async def test_a_field_left_out_is_unchanged(shared: Shared, fake: Any):
  """Deltas merge into the last quote; one without a quote field yields no book."""
  Feeds(
    fake,
    snapshot(),
    ticker(1, best_bid_size='3'),
    ticker(2, mark_price='100.6', index_price='100.7'),
    ticker(3, best_ask_price='102'),
  )
  _, second, third = await read(shared, 3)
  assert second.bids == [Book.Entry(Decimal(100), Decimal(3))]
  assert second.asks == [Book.Entry(Decimal(101), Decimal(2))]
  assert second.time == T0 + timedelta(seconds=1)
  assert third.bids == second.bids
  assert third.asks == [Book.Entry(Decimal(102), Decimal(2))]
  assert third.time == T0 + timedelta(seconds=3)


async def test_an_empty_side_is_an_empty_list(shared: Shared, fake: Any):
  """GRVT sends zeros for a side without orders; it fills again with new values."""
  Feeds(
    fake,
    snapshot(best_ask_price='0.0', best_ask_size='0.0'),
    ticker(1, best_ask_price='101', best_ask_size='2'),
    ticker(2, best_bid_size='0.0'),
  )
  no_asks, both, no_bids = await read(shared, 3)
  assert (len(no_asks.bids), no_asks.asks) == (1, [])
  assert (len(both.bids), len(both.asks)) == (1, 1)
  assert (no_bids.bids, len(no_bids.asks)) == ([], 1)


async def test_only_the_latest_quote_is_kept(shared: Shared, fake: Any):
  """The default delivery skips an unread quote, whose changes the next one keeps."""
  Feeds(fake, snapshot(), ticker(1, best_bid_size='3'), ticker(2, best_ask_size='4'))
  market = GrvtPerpMarket(shared=shared, instrument=BTC)
  async with market.depth_stream(levels=1) as books:
    await asyncio.sleep(0.01)
    book = await anext(aiter(books))
    assert skipped(books) == 2
  assert (book.best_bid.qty, book.best_ask.qty) == (3, 4)


async def test_both_feeds_run_together(shared: Shared, fake: Any):
  """Two one-level consumers share a feed, beside a deeper one of the same market."""
  feeds = Feeds(fake, snapshot())
  market = GrvtPerpMarket(shared=shared, instrument=BTC)
  async with (
    market.depth_stream(levels=1) as top,
    market.depth_stream(levels=1) as again,
    market.depth_stream(levels=3) as deep,
  ):
    out = await asyncio.gather(*(anext(aiter(s)) for s in (top, again, deep)))
  assert [len(book.bids) for book in out] == [1, 1, 3]
  assert sorted(feeds.subscribed) == [('book', BTC, 50), ('mini', BTC, 0)]
