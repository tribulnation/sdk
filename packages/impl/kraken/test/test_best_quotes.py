"""Kraken Spot streams `ticker` at one level, and `book` otherwise."""

import asyncio
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from typed_core.util import Stream
from typed_kraken import Kraken
from typing_extensions import Any, AsyncIterator, cast

from tribulnation.kraken.market.impl.mixin import Shared
from tribulnation.kraken.market.spot_market import SpotMarket
from tribulnation.sdk.core import skipped

TIME = datetime(2026, 8, 27, 14, 6, 15, 177869, tzinfo=timezone.utc)


def quote(bid: float, bid_qty: float = 0.5) -> dict[str, Any]:
  """One `ticker` push."""
  sides = {'bid': bid, 'bid_qty': bid_qty, 'ask': 79700.3, 'ask_qty': 1.04058879}
  row: dict[str, Any] = {'symbol': 'BTC/USD', **sides, 'timestamp': TIME}
  return {'channel': 'ticker', 'type': 'update', 'data': [row]}


def snapshot() -> dict[str, Any]:
  """The first `book` push, of ten levels."""
  row: dict[str, Any] = {
    'symbol': 'BTC/USD',
    'bids': [{'price': 79700.0 - i, 'qty': 0.5} for i in range(10)],
    'asks': [{'price': 79700.3 + i, 'qty': 1.04058879} for i in range(10)],
    'checksum': 0,
    'timestamp': TIME,
  }
  return {'channel': 'book', 'type': 'snapshot', 'data': [row]}


class Feeds:
  """Fake `ticker` and `book` channels, recording each subscription's lifetime."""

  def __init__(self, *quotes: dict[str, Any]):
    self.subscribed: list[tuple[str, dict[str, Any]]] = []
    self.unsubscribed: list[str] = []
    data = SimpleNamespace(
      ticker=self.feed('ticker', list(quotes)), book=self.feed('book', [snapshot()])
    )
    client = SimpleNamespace(streams=SimpleNamespace(market_data=data))
    self.market = SpotMarket(
      shared=Shared(client=cast(Kraken, client)),
      meta={'pair': {'key': 'XXBTZUSD', 'symbol': 'BTC/USD', 'info': {}}},
    )

  def feed(self, channel: str, pushes: list[dict[str, Any]]) -> Any:
    """One stream method: sends the pushes, then idles."""

    async def subscribe(**params: Any) -> Stream[Any, Any, Any]:
      """Open the fake subscription."""
      self.subscribed.append((channel, params))

      async def rows() -> AsyncIterator[Any]:
        """The pushes, then nothing."""
        for push in pushes:
          yield push
        await asyncio.Event().wait()

      async def unsubscribe():
        """Record the release."""
        self.unsubscribed.append(channel)

      return Stream(None, rows(), unsubscribe)

    return subscribe


@pytest.mark.parametrize(
  ('levels', 'channel', 'params'),
  [
    (1, 'ticker', {'event_trigger': 'bbo'}),
    (2, 'book', {'depth': 10}),
    (None, 'book', {'depth': 10}),
    (0, 'book', {'depth': 10}),
  ],
)
async def test_one_level_reads_the_ticker(
  levels: int | None, channel: str, params: dict[str, Any]
):
  """Without `event_trigger`, `ticker` only sends trades. Both feeds are timed."""
  feeds = Feeds(quote(79700.0))
  async with asyncio.timeout(2), feeds.market.depth_stream(levels=levels) as books:
    book = await anext(aiter(books))
  assert feeds.subscribed == [(channel, {'symbol': ['BTC/USD'], **params})]
  assert len(book.bids) == len(book.asks) == (10 if levels is None else levels)
  assert book.time == TIME
  if levels:
    assert (book.bids[0].price, book.bids[0].qty) == (79700, Decimal('0.5'))
    assert book.asks[0].price == Decimal('79700.3')
    assert book.asks[0].qty == Decimal('1.04058879')


async def test_an_empty_side_has_no_entry():
  """Kraken sends a price and a quantity of 0 for an empty side."""
  async with (
    asyncio.timeout(2),
    Feeds(quote(0.0, 0.0)).market.depth_stream(levels=1) as books,
  ):
    book = await anext(aiter(books))
  assert book.bids == []
  assert [e.price for e in book.asks] == [Decimal('79700.3')]


async def test_one_level_runs_beside_the_book():
  """Two readers of one level share a subscription of its own, and get the newest."""
  feeds = Feeds(quote(79697.0), quote(79698.0), quote(79699.0))
  market = feeds.market
  async with (
    asyncio.timeout(2),
    market.depth_stream() as deep,
    market.depth_stream(levels=1) as top,
  ):
    async with market.depth_stream(levels=1) as again:
      await asyncio.sleep(0.01)
      for stream in (top, again):
        assert (await anext(aiter(stream))).bids[0].price == 79699
        assert skipped(stream) == 2
    assert feeds.unsubscribed == []
    assert len((await anext(aiter(deep))).bids) == 10
  assert [channel for channel, _ in feeds.subscribed] == ['book', 'ticker']
  assert sorted(feeds.unsubscribed) == ['book', 'ticker']
