"""MEXC spot streams its `bookTicker` batch feed at one level and the full book otherwise."""

import asyncio
from decimal import Decimal
from types import SimpleNamespace

import pytest
from typed_core.util import Stream, StreamManager
from typed_mexc import MEXC
from typed_mexc.spot.streams.core.proto import (
  PublicAggreDepthsV3Api,
  PublicBookTickerBatchV3Api,
  PublicBookTickerV3Api,
)
from typing_extensions import Any, AsyncIterator, Sequence, cast

from tribulnation.mexc.market.impl.mixin import Shared
from tribulnation.mexc.market.spot_market import SpotMarket
from tribulnation.sdk.core import skipped

SNAPSHOT: dict[str, Any] = {
  'lastUpdateId': 2,
  'bids': [[str(100 - i), '3'] for i in range(30)],
  'asks': [[str(101 + i), '3'] for i in range(30)],
}


def batch(*quotes: tuple[str, str, str, str]) -> PublicBookTickerBatchV3Api:
  """One batch of `(bid price, bid size, ask price, ask size)` quotes."""
  return PublicBookTickerBatchV3Api(
    items=[
      PublicBookTickerV3Api(
        bid_price=bid, bid_quantity=bid_qty, ask_price=ask, ask_quantity=ask_qty
      )
      for bid, bid_qty, ask, ask_qty in quotes
    ]
  )


class Feeds:
  """A stand-in client: pushes fixed messages and records each feed's lifetime."""

  def __init__(self, *batches: PublicBookTickerBatchV3Api):
    self.subscribed: list[tuple[str, ...]] = []
    self.unsubscribed: list[tuple[str, ...]] = []
    self.batches = batches or (batch(('100', '1.5', '101', '2')),)
    market = SimpleNamespace(
      book_ticker_batch=self.book_ticker_batch, depth_updates=self.depth_updates
    )
    http = SimpleNamespace(market=SimpleNamespace(depth=self.depth))
    spot = SimpleNamespace(http=http, streams=SimpleNamespace(market=market))
    shared = Shared(client=cast(MEXC, SimpleNamespace(spot=spot)))
    self.market = SpotMarket(shared=shared, meta={'info': cast(Any, {'symbol': 'BTC'})})

  def book_ticker_batch(self, symbol: str) -> StreamManager[Any, Any, Any]:
    """The best bid/offer feed."""
    return self.feed(('ticker', symbol), self.batches)

  def depth_updates(self, rate: str, symbol: str) -> StreamManager[Any, Any, Any]:
    """The depth diffs: one that the snapshot already has."""
    update = PublicAggreDepthsV3Api(from_version='2', to_version='2')
    return self.feed(('depth', rate, symbol), [update])

  async def depth(self, **_: Any) -> dict[str, Any]:
    """The REST snapshot the full book starts from."""
    return SNAPSHOT

  def feed(
    self, topic: tuple[str, ...], messages: Sequence[Any]
  ) -> StreamManager[Any, Any, Any]:
    """Send the messages, then idle until unsubscribed."""

    async def rows() -> AsyncIterator[Any]:
      """The messages, then nothing."""
      for message in messages:
        yield message
      await asyncio.Event().wait()

    async def unsubscribe():
      """Record the release."""
      self.unsubscribed.append(topic)

    async def connect() -> Stream[Any, Any, Any]:
      """Open the fake subscription."""
      self.subscribed.append(topic)
      return Stream(None, rows(), unsubscribe)

    return StreamManager(connect)


@pytest.mark.parametrize(
  ('levels', 'topic', 'qty', 'served'),
  [
    (1, ('ticker', 'BTC'), '1.5', 1),
    (2, ('depth', '10ms', 'BTC'), '3', 2),
    (None, ('depth', '10ms', 'BTC'), '3', 30),
  ],
)
async def test_one_level_reads_the_ticker(
  levels: int | None, topic: tuple[str, ...], qty: str, served: int
):
  """`levels=1` subscribes to the batch ticker, anything else to the depth diffs; sizes
  are in base units and neither feed has a time."""
  feeds = Feeds()
  async with feeds.market.depth_stream(levels=levels) as books:
    book = await anext(aiter(books))
  assert feeds.subscribed == feeds.unsubscribed == [topic]
  assert (book.best_bid.price, book.best_bid.qty) == (100, Decimal(qty))
  assert len(book.bids) == len(book.asks) == served
  assert book.time is None


@pytest.mark.parametrize('empty', [('', ''), ('0', '0'), ('101', '0'), ('0', '2')])
async def test_an_empty_side_is_an_empty_list(empty: tuple[str, str]):
  """A missing or zero price or size is no level."""
  feeds = Feeds(batch(('100', '1', *empty)), batch((*empty, '101', '1')))
  stream = feeds.market.depth_stream(levels=1, queue_size=10, overflow='fail')
  async with stream as books:
    it = aiter(books)
    no_asks, no_bids = await anext(it), await anext(it)
  assert (len(no_asks.bids), no_asks.asks) == (1, [])
  assert (no_bids.bids, len(no_bids.asks)) == ([], 1)


async def test_only_the_latest_quote_is_kept():
  """The default delivery skips an unread quote for a newer one, also of one batch."""
  feeds = Feeds(
    batch(('98', '1', '101', '1')),
    batch(('99', '1', '101', '1'), ('100', '1', '101', '1')),
  )
  async with feeds.market.depth_stream(levels=1) as books:
    await asyncio.sleep(0.01)
    book = await anext(aiter(books))
    assert skipped(books) == 2
  assert book.best_bid.price == 100


async def test_both_feeds_run_together():
  """Two one-level consumers share a feed, beside a deeper one of the same market."""
  feeds = Feeds()
  async with (
    feeds.market.depth_stream(levels=1) as top,
    feeds.market.depth_stream(levels=1) as again,
    feeds.market.depth_stream(levels=20) as deep,
  ):
    out = await asyncio.gather(*(anext(aiter(s)) for s in (top, again, deep)))
  assert [len(book.bids) for book in out] == [1, 1, 20]
  assert sorted(feeds.subscribed) == [('depth', '10ms', 'BTC'), ('ticker', 'BTC')]
