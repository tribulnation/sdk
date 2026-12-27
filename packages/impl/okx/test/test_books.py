"""Order books, fetched and streamed."""

from datetime import datetime, timezone
from decimal import Decimal
import asyncio

import pytest
from typing_extensions import Any
from typed_core import exceptions as typed
from typed_okx import OKX
from tribulnation.sdk.core import NetworkError, ValidationError
from tribulnation.sdk.market import Book, Market, PerpMarket

from .trading_fakes import Answers, Channel

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def level(price: int, size: int) -> tuple[Decimal, Decimal, str, int]:
  """A level as OKX sends it, in contracts."""
  return (Decimal(price), Decimal(size), '0', 1)


def push(
  seq: int,
  prev: int,
  *,
  bids: list[Any] = [],
  asks: list[Any] = [],
  first: bool = False,
) -> Any:
  """A message of the book channel."""
  row: Any = {'bids': bids, 'asks': asks, 'ts': NOW, 'seqId': seq, 'prevSeqId': prev}
  return {
    'arg': {'channel': 'books', 'instId': 'BTC-USDT-SWAP'},
    'action': 'snapshot' if first else 'update',
    'data': [row],
  }


SNAPSHOT = push(
  5, -1, bids=[level(100, 3), level(99, 1)], asks=[level(101, 2)], first=True
)


async def read(market: Market, count: int, **kwargs: Any) -> list[Book]:
  """The next books of a new reader."""
  books: list[Book] = []
  async with asyncio.timeout(2):
    async with market.depth_stream(queue_size=100, overflow='fail', **kwargs) as stream:
      async for book in stream:
        books.append(book)
        if len(books) == count:
          break
  return books


def sides(book: Book) -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
  """Prices and sizes."""
  return (
    [(int(e.price), f'{e.qty:f}') for e in book.bids],
    [(int(e.price), f'{e.qty:f}') for e in book.asks],
  )


async def test_a_fetched_book(
  client: OKX, monkeypatch: pytest.MonkeyPatch, swap: PerpMarket
):
  """In base units, with 400 levels unless fewer are asked."""
  books = Answers([{'bids': [level(100, 3)], 'asks': [level(101, 2)], 'ts': NOW}])
  monkeypatch.setattr(client.market, 'books', books)
  book = await swap.depth()
  assert sides(book) == ([(100, '0.03')], [(101, '0.02')])
  assert book.time == NOW
  await swap.depth(levels=5)
  await swap.depth(levels=1000)
  assert [call['sz'] for call in books.calls] == [400, 5, 400]
  with pytest.raises(ValueError):
    await swap.depth(levels=0)
  with pytest.raises(ValueError):
    swap.depth_stream(levels=0)


async def test_updates_change_the_book(
  client: OKX, monkeypatch: pytest.MonkeyPatch, swap: PerpMarket
):
  """A size of 0 removes a level. OKX repeats a sequence number when nothing changed, and
  can restart it lower: what counts is that each follows the previous."""
  channel = Channel(
    [
      [
        SNAPSHOT,
        push(8, 5, bids=[level(100, 0)], asks=[level(102, 4)]),
        push(8, 8),
        push(3, 8, asks=[level(101, 7)]),
        push(4, 3, bids=[level(98, 1)]),
      ]
    ]
  )
  monkeypatch.setattr(client.streams.market, 'books', channel)
  first, second, same, lower, last = await read(swap, 5)
  assert sides(first) == ([(100, '0.03'), (99, '0.01')], [(101, '0.02')])
  assert sides(second) == ([(99, '0.01')], [(101, '0.02'), (102, '0.04')])
  assert sides(same) == sides(second)
  assert sides(lower) == ([(99, '0.01')], [(101, '0.07'), (102, '0.04')])
  assert sides(last)[0] == [(99, '0.01'), (98, '0.01')]
  assert channel.subscribed == [('books', 'BTC-USDT-SWAP')]
  assert channel.unsubscribed == 1


@pytest.mark.parametrize(
  ('messages', 'error'),
  [
    ([SNAPSHOT, push(9, 7)], NetworkError),
    ([push(9, 5)], NetworkError),
    ([SNAPSHOT, typed.ValidationError('unreadable')], ValidationError),
    ([SNAPSHOT, typed.NetworkError('dropped')], NetworkError),
  ],
)
async def test_a_broken_stream_ends_and_can_start_again(
  client: OKX,
  monkeypatch: pytest.MonkeyPatch,
  swap: PerpMarket,
  messages: list[Any],
  error: type[Exception],
):
  """A lost or unreadable message never leaves a wrong book. A new subscription works."""
  channel = Channel([messages, [SNAPSHOT]])
  monkeypatch.setattr(client.streams.market, 'books', channel)
  with pytest.raises(error):
    await read(swap, 9)
  [book] = await read(swap, 1)
  assert len(book.bids) == 2
  assert len(channel.subscribed) == 2


async def test_readers_share_one_subscription(
  client: OKX, monkeypatch: pytest.MonkeyPatch, swap: PerpMarket
):
  """The client refuses a second one; each reader has its own number of levels."""
  channel = Channel([[SNAPSHOT]])
  monkeypatch.setattr(client.streams.market, 'books', channel)
  [whole], [top] = await asyncio.gather(read(swap, 1), read(swap, 1, levels=1))
  assert (len(whole.bids), len(top.bids)) == (2, 1)
  assert len(channel.subscribed) == 1
