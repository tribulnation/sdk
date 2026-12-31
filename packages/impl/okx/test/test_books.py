"""Order books, fetched and streamed."""

from datetime import datetime, timezone
from decimal import Decimal
import asyncio

import pytest
from typing_extensions import Any
from typed_core import exceptions as typed
from typed_okx import OKX
from tribulnation.sdk.core import NetworkError, ValidationError, skipped
from tribulnation.sdk.market import Book, Market, PerpMarket, SpotMarket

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


def quote(price: int, *, asks: list[Any]) -> Any:
  """A message of `bbo-tbt`: no action, and no previous sequence number."""
  row: Any = {'bids': [level(price, 3)], 'asks': asks, 'ts': NOW, 'seqId': 7}
  return {'arg': {'channel': 'bbo-tbt', 'instId': 'BTC-USDT-SWAP'}, 'data': [row]}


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
  bids = [level(100, 3), level(99, 1), level(98, 1)]
  channel = Channel([[push(5, -1, bids=bids, first=True)]])
  monkeypatch.setattr(client.streams.market, 'books', channel)
  [whole], [top] = await asyncio.gather(read(swap, 1), read(swap, 1, levels=2))
  assert (len(whole.bids), len(top.bids)) == (3, 2)
  assert len(channel.subscribed) == 1


@pytest.mark.parametrize(
  ('levels', 'channel'), [(1, 'bbo-tbt'), (2, 'books'), (None, 'books')]
)
async def test_one_level_reads_the_best_bid_and_ask(
  client: OKX,
  monkeypatch: pytest.MonkeyPatch,
  spot: SpotMarket,
  swap: PerpMarket,
  xperp: PerpMarket,
  levels: int | None,
  channel: str,
):
  """Any other number reads the 400 levels. Contracts are in BTC."""
  message = quote(100, asks=[level(101, 2)]) if levels == 1 else SNAPSHOT
  books = Channel([[message], [message], [message]])
  monkeypatch.setattr(client.streams.market, 'books', books)
  for market, bid, ask in (
    (spot, '3', '2'),
    (swap, '0.03', '0.02'),
    (xperp, '0.0003', '0.0002'),
  ):
    [book] = await read(market, 1, levels=levels)
    assert (sides(book)[0][0], sides(book)[1]) == ((100, bid), [(101, ask)])
    assert len(book.bids) == (1 if levels == 1 else 2)
    assert book.time == NOW
  assert books.subscribed == [
    (channel, id) for id in ('BTC-USDC', 'BTC-USDT-SWAP', 'BTC-USD_UM_XPERP-310404')
  ]


async def test_a_best_bid_without_an_ask(
  client: OKX, monkeypatch: pytest.MonkeyPatch, swap: PerpMarket
):
  """OKX sends an empty list for an empty side."""
  monkeypatch.setattr(client.streams.market, 'books', Channel([[quote(100, asks=[])]]))
  [book] = await read(swap, 1, levels=1)
  assert sides(book) == ([(100, '0.03')], [])


async def test_one_level_runs_beside_the_whole_book(
  client: OKX, monkeypatch: pytest.MonkeyPatch, swap: PerpMarket
):
  """Two readers of one level share a subscription of its own, and get the newest."""
  quotes = [quote(price, asks=[level(101, 2)]) for price in (97, 98, 99)]
  channel = Channel([[SNAPSHOT], quotes])
  monkeypatch.setattr(client.streams.market, 'books', channel)
  async with (
    asyncio.timeout(2),
    swap.depth_stream() as deep,
    swap.depth_stream(levels=1) as top,
  ):
    async with swap.depth_stream(levels=1) as again:
      await asyncio.sleep(0.01)
      for stream in (top, again):
        assert (await anext(aiter(stream))).bids[0].price == 99
        assert skipped(stream) == 2
    assert channel.unsubscribed == 0
    assert len((await anext(aiter(deep))).bids) == 2
  assert channel.subscribed == [
    ('books', 'BTC-USDT-SWAP'),
    ('bbo-tbt', 'BTC-USDT-SWAP'),
  ]
  assert channel.unsubscribed == 2
