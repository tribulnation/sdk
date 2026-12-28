"""Books, and the streams every subscriber shares."""

import asyncio
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

from typing_extensions import Any, AsyncIterator, cast

import pytest
from typed_core.util import Stream, StreamManager
from typed_backpack import Backpack
from typed_backpack import NetworkError as ClientNetworkError

from tribulnation.backpack.core import Shared
from tribulnation.backpack.market.markets import BackpackPerpMarket
from tribulnation.sdk.core import MissingData, NetworkError

T0 = datetime(2026, 12, 27, 2, tzinfo=timezone.utc)
SOL, BTC = 'SOL_USDC_PERP', 'BTC_USDC_PERP'


class Feed:
  """One channel of the fake client: counts its subscriptions and pushes messages."""

  def __init__(self):
    self.opened = 0
    self.closed = 0
    self.queue = asyncio.Queue[Any]()

  def manager(self, *args: Any, **kwargs: Any) -> StreamManager[Any, Any, Any]:
    """The client's subscription; an exception pushed ends it."""

    async def messages() -> AsyncIterator[Any]:
      """What was pushed."""
      while True:
        message = await self.queue.get()
        if isinstance(message, Exception):
          raise message
        yield message

    async def unsubscribe():
      """Count the unsubscription."""
      self.closed += 1

    async def connect() -> Stream[Any, Any, Any]:
      """Count the subscription."""
      self.opened += 1
      return Stream(None, messages(), unsubscribe)

    return StreamManager(connect)


def levels(*rows: tuple[int, int]) -> list[tuple[Decimal, Decimal]]:
  """Price levels."""
  return [(Decimal(price), Decimal(qty)) for price, qty in rows]


def change(first: int, last: int, **sides: Any) -> dict[str, Any]:
  """A depth message for the updates `first` to `last`."""
  return {'U': first, 'u': last, 'b': [], 'a': [], 'T': T0, **sides}


def fill(symbol: str, **overrides: Any) -> dict[str, Any]:
  """An order event: a maker sell filled, with a rebate."""
  row: dict[str, Any] = {
    'e': 'orderFill',
    's': symbol,
    'i': '5',
    'c': 7,
    't': 9,
    'S': 'Ask',
    'L': Decimal(100),
    'l': Decimal(3),
    'm': True,
    'n': Decimal('-0.01'),
    'N': 'USDC',
    'T': T0,
  }
  return row | overrides


def client(**streams: Any) -> Any:
  """A fake client with the given channels and a book of update 10, as Backpack sends it:
  both sides ascending."""
  snapshot: dict[str, Any] = {
    'bids': levels((98, 1), (99, 2)),
    'asks': levels((101, 2), (102, 1)),
    'lastUpdateId': '10',
    'timestamp': T0,
  }
  return SimpleNamespace(
    markets=SimpleNamespace(depth=AsyncMock(return_value=snapshot)),
    streams=SimpleNamespace(
      public=SimpleNamespace(**streams), private=SimpleNamespace(**streams)
    ),
  )


def market(fake: Any, symbol: str = SOL) -> BackpackPerpMarket:
  """A market over that client."""
  return BackpackPerpMarket(shared=Shared(client=cast(Backpack, fake)), symbol=symbol)


@pytest.mark.parametrize(
  'asked,limit,served',
  [(None, None, 2), (1, '5', 1), (5, '5', 2), (6, '10', 2), (2000, None, 2)],
)
async def test_depth(asked: int | None, limit: str | None, served: int):
  """Best first, and the smallest reply that covers `levels`."""
  fake = client()
  book = await market(fake).depth(levels=asked)
  assert (book.best_bid.price, book.best_ask.price, book.time) == (99, 101, T0)
  assert len(book.bids) == len(book.asks) == served
  fake.markets.depth.assert_awaited_once_with(SOL, limit=limit)


async def test_a_streamed_book_is_the_snapshot_and_its_later_changes():
  """Changes the snapshot already holds are dropped; a zero quantity removes a level."""
  feed = Feed()
  async with market(client(depth=feed.manager)).depth_stream() as stream:
    books = aiter(stream)
    assert (await anext(books)).best_bid.price == 99
    feed.queue.put_nowait(change(8, 10, b=levels((99, 0))))
    feed.queue.put_nowait(change(10, 12, b=levels((99, 5)), a=levels((101, 0))))
    book = await anext(books)
    assert (book.best_bid.qty, book.best_ask.price) == (5, 102)
    feed.queue.put_nowait(change(13, 13, b=levels((100, 1))))
    assert (await anext(books)).best_bid.price == 100


async def test_a_missed_change_ends_the_stream():
  """The next subscriber starts over from a new snapshot."""
  feed = Feed()
  fake = client(depth=feed.manager)
  sol = market(fake)
  async with sol.depth_stream() as stream:
    books = aiter(stream)
    await anext(books)
    feed.queue.put_nowait(change(12, 12))
    with pytest.raises(NetworkError, match='out of sequence'):
      await anext(books)
  async with sol.depth_stream() as stream:
    assert (await anext(aiter(stream))).best_bid.price == 99
  assert (feed.opened, feed.closed, fake.markets.depth.await_count) == (2, 2, 2)


async def test_a_failed_snapshot_unsubscribes():
  """The channel does not stay open behind an error."""
  feed = Feed()
  fake = client(depth=feed.manager)
  fake.markets.depth.side_effect = ClientNetworkError('dropped')
  with pytest.raises(NetworkError):
    async with market(fake).depth_stream() as stream:
      await anext(aiter(stream))
  assert (feed.opened, feed.closed) == (1, 1)


async def test_books_are_shared():
  """Two subscribers read one subscription, each its own trimmed copy."""
  feed = Feed()
  sol = market(client(depth=feed.manager))
  async with sol.depth_stream() as full, sol.depth_stream(levels=1) as top:
    feed.queue.put_nowait(change(11, 11, b=levels((100, 1))))
    first, trimmed = await anext(aiter(full)), await anext(aiter(top))
    assert (len(first.asks), len(trimmed.asks)) == (2, 1)
    first.bids.clear()
    assert trimmed.bids
  assert (feed.opened, feed.closed) == (1, 1)


async def test_fills_are_shared_and_filtered():
  """Every market reads one account subscription and keeps only its own fills."""
  feed = Feed()
  sol = market(client(order_update=feed.manager))
  btc = BackpackPerpMarket(shared=sol.shared, symbol=BTC)
  async with sol.trades_stream() as s, btc.trades_stream() as b:
    feed.queue.put_nowait({'e': 'orderAccepted', 's': SOL})
    feed.queue.put_nowait(fill(SOL, A='Isolated', t=8))
    feed.queue.put_nowait(fill(SOL))
    feed.queue.put_nowait(fill(BTC, S='Bid', m=False))
    sell, buy = await anext(aiter(s)), await anext(aiter(b))
  assert (sell.id, sell.order_id, sell.client_order_id) == ('9', '5', '7')
  assert (sell.qty, sell.price, sell.maker, sell.time) == (-3, 100, True, T0)
  assert sell.fee is not None
  assert (sell.fee.amount, sell.fee.asset) == (Decimal('-0.01'), 'USDC')
  assert (buy.qty, buy.maker) == (3, False)
  assert (feed.opened, feed.closed) == (1, 1)


async def test_an_incomplete_fill_raises():
  """A fill without its quantity is never skipped in silence."""
  feed = Feed()
  event = fill(SOL)
  del event['l']
  async with market(client(order_update=feed.manager)).trades_stream() as stream:
    feed.queue.put_nowait(event)
    with pytest.raises(MissingData):
      await anext(aiter(stream))


async def test_a_dropped_stream_raises():
  """The client's error is translated."""
  feed = Feed()
  async with market(client(order_update=feed.manager)).trades_stream() as stream:
    feed.queue.put_nowait(ClientNetworkError('dropped'))
    with pytest.raises(NetworkError):
      await anext(aiter(stream))
