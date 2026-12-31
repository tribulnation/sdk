"""REST depth, the book maintained from stream snapshots and deltas, and the best bid and
ask of one-level streams."""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from typing_extensions import Any

import pytest
from typed_extended import Extended

from tribulnation.extended.core import Shared
from tribulnation.extended.market import books
from tribulnation.extended.market.markets import ExtendedPerpMarket
from tribulnation.sdk.core import MissingData, NetworkError, skipped
from tribulnation.sdk.market import Book

T0 = datetime(2026, 10, 22, 12, tzinfo=timezone.utc)


@dataclass
class Stream:
  """A stream that pushes fixed frames, then ends."""

  frames: list[dict[str, Any]]

  def __aiter__(self):
    """Iterate the frames."""
    return self.push()

  async def push(self):
    """Each frame in turn."""
    for frame in self.frames:
      yield frame

  async def unsubscribe(self):
    """Nothing to release."""


@dataclass
class Manager:
  """What a typed stream method returns: an awaitable connection."""

  stream: Stream

  def __await__(self):
    """Connect."""
    return self.connect().__await__()

  async def connect(self) -> Stream:
    """The fixture stream."""
    return self.stream


def level(p: str, q: str, c: str | None = None) -> dict[str, Any]:
  """A stream level; `c` is the absolute size a delta carries."""
  out: dict[str, Any] = {'p': Decimal(p), 'q': Decimal(q)}
  if c is not None:
    out['c'] = Decimal(c)
  return out


def frame(
  kind: str, seq: int, bids: list[dict[str, Any]], asks: list[dict[str, Any]]
) -> dict[str, Any]:
  """An `orderbooks` frame."""
  return {
    'type': kind,
    'data': {'m': 'BTC-USD', 'b': bids, 'a': asks},
    'ts': T0 + timedelta(seconds=seq),
    'seq': seq,
  }


def snapshot(seq: int, bid: str, ask: str) -> dict[str, Any]:
  """A one-level snapshot."""
  return frame('SNAPSHOT', seq, [level(bid, '1')], [level(ask, '2')])


@pytest.fixture
async def shared():
  """A shared owner with a book market and an RFQ market cached."""
  async with Extended.new(public=True) as client:
    out = Shared(client=client)
    out.markets.update(
      {
        'BTC-USD': {'name': 'BTC-USD', 'type': 'PERPETUAL', 'isRfq': False},  # type: ignore[typeddict-item]
        'OP-USD': {'name': 'OP-USD', 'type': 'PERPETUAL', 'isRfq': True},  # type: ignore[typeddict-item]
      }
    )
    yield out


async def test_rest_depth_and_missing_book(shared: Shared):
  """The REST book has no time; a market the venue has no book for raises."""
  answers: list[Any] = [
    {
      'market': 'BTC-USD',
      'bid': [{'price': Decimal('100'), 'qty': Decimal('1')}],
      'ask': [{'price': Decimal('101'), 'qty': Decimal('2')}],
    },
    None,
  ]

  async def orderbook(market: str) -> Any:
    """The next fixture answer."""
    return answers.pop(0)

  shared.client.info.orderbook = orderbook  # type: ignore[method-assign]
  book = await books.depth(shared, 'BTC-USD')
  assert (book.best_bid.price, book.best_ask.qty, book.time) == (
    Decimal('100'),
    Decimal('2'),
    None,
  )
  with pytest.raises(MissingData) as missing:
    await books.depth(shared, 'BTC-USD')
  assert (missing.value.market_id, missing.value.field) == ('BTC-USD', 'depth')


@pytest.mark.parametrize(('levels', 'served'), [(3, 3), (10**6, 30)])
async def test_rest_depth_serves_at_most_levels(
  shared: Shared, levels: int, served: int
):
  """`levels` is an upper bound: above the venue's book the whole book is served."""

  async def orderbook(market: str) -> Any:
    """A 30-level book a side."""
    return {
      'market': market,
      'bid': [{'price': Decimal(99 - i), 'qty': Decimal(1)} for i in range(30)],
      'ask': [{'price': Decimal(101 + i), 'qty': Decimal(1)} for i in range(30)],
    }

  shared.client.info.orderbook = orderbook  # type: ignore[method-assign]
  book = await books.depth(shared, 'BTC-USD', levels=levels)
  assert len(book.bids) == len(book.asks) == served


async def test_rfq_depth_is_the_indicative_book(shared: Shared):
  """An RFQ market's depth is the REST book, like any other market's."""

  async def orderbook(market: str) -> Any:
    """The indicative book."""
    return {
      'market': market,
      'bid': [{'price': Decimal('0.12'), 'qty': Decimal(1)}],
      'ask': [{'price': Decimal('0.13'), 'qty': Decimal(1)}],
    }

  shared.client.info.orderbook = orderbook  # type: ignore[method-assign]
  book = await ExtendedPerpMarket(shared=shared, name='OP-USD').depth()
  assert (book.best_bid.price, book.best_ask.price) == (
    Decimal('0.12'),
    Decimal('0.13'),
  )


async def read(shared: Shared, market: str, n: int) -> list[Book]:
  """The first `n` books of the market's depth stream."""
  out: list[Book] = []
  async with books.depth_stream(
    shared, market, queue_size=100, overflow='fail'
  ) as stream:
    async for book in stream:
      out.append(book)
      if len(out) == n:
        break
  return out


async def test_deltas_apply_absolute_sizes_and_snapshots_replace(shared: Shared):
  """A delta sets each level to its absolute size `c` (`0` removes it), and a later
  snapshot replaces the book."""
  stream = Stream(
    [
      snapshot(1, '100', '101'),
      frame('DELTA', 2, [level('100', '-1', '0'), level('99', '3', '3')], []),
      snapshot(3, '98', '102'),
    ]
  )
  shared.client.streams.orderbooks = lambda market, **kw: Manager(stream)  # type: ignore[method-assign]
  first, second, third = await read(shared, 'BTC-USD', 3)
  assert [(e.price, e.qty) for e in first.bids] == [(Decimal('100'), Decimal('1'))]
  assert [(e.price, e.qty) for e in second.bids] == [(Decimal('99'), Decimal('3'))]
  assert second.time == T0 + timedelta(seconds=2)
  assert [(e.price, e.qty) for e in third.bids] == [(Decimal('98'), Decimal('1'))]


async def test_a_sequence_gap_fails_the_stream(shared: Shared):
  """A skipped `seq` means a missed delta: the stream fails instead of drifting."""
  stream = Stream([snapshot(1, '100', '101'), frame('DELTA', 3, [], [])])
  shared.client.streams.orderbooks = lambda market, **kw: Manager(stream)  # type: ignore[method-assign]
  with pytest.raises(NetworkError, match='skipped'):
    await read(shared, 'BTC-USD', 3)


async def test_rfq_streams_maintain_the_indicative_book(shared: Shared):
  """An RFQ market's depth stream reads the `orderbooks` stream, trimmed to
  `levels`."""
  bids = [level('0.12', '5'), level('0.11', '6')]
  stream = Stream([frame('SNAPSHOT', 1, bids, [level('0.13', '1')])])
  shared.client.streams.orderbooks = lambda market, **kw: Manager(stream)  # type: ignore[method-assign]
  market = ExtendedPerpMarket(shared=shared, name='OP-USD')
  async with market.depth_stream(levels=1) as updates:
    book = await anext(aiter(updates))
  assert [(e.price, e.qty) for e in book.bids] == [(Decimal('0.12'), Decimal('5'))]


class Feeds:
  """Both `orderbooks` feeds of the client, recording the depth of each connection."""

  def __init__(self, shared: Shared, *tops: dict[str, Any]):
    self.opened: list[tuple[str, str | None]] = []
    bids = [level(str(100 - i), '1') for i in range(5)]
    asks = [level(str(101 + i), '1') for i in range(5)]
    deep = [frame('SNAPSHOT', 1, bids, asks)]

    def orderbooks(market: str, *, depth: str | None = None) -> Manager:
      """Open a connection."""
      self.opened.append((market, depth))
      return Manager(Stream(list(tops) if depth == '1' else deep))

    shared.client.streams.orderbooks = orderbooks  # type: ignore[method-assign]


@pytest.mark.parametrize(
  ('levels', 'depth', 'served'), [(1, '1', 1), (2, None, 2), (None, None, 5)]
)
async def test_one_level_reads_the_best_bid_and_ask(
  shared: Shared, levels: int | None, depth: str | None, served: int
):
  """`levels=1` asks the venue for depth 1, anything else for the full book."""
  feeds = Feeds(shared, snapshot(1, '100', '101'))
  market = ExtendedPerpMarket(shared=shared, name='BTC-USD')
  async with market.depth_stream(levels=levels) as updates:
    book = await anext(aiter(updates))
  assert feeds.opened == [('BTC-USD', depth)]
  assert (book.best_bid.price, book.best_bid.qty) == (100, 1)
  assert len(book.bids) == len(book.asks) == served
  assert book.time == T0 + timedelta(seconds=1)


async def test_one_level_snapshots_replace_each_other(shared: Shared):
  """No old quote stays behind, and a missing or zero-size side is an empty list."""
  Feeds(
    shared,
    snapshot(1, '100', '101'),
    frame('SNAPSHOT', 2, [level('99', '3')], []),
    frame('SNAPSHOT', 3, [level('0', '0')], [level('102', '4')]),
  )
  market = ExtendedPerpMarket(shared=shared, name='BTC-USD')
  async with market.depth_stream(levels=1, queue_size=10, overflow='fail') as updates:
    it = aiter(updates)
    _, no_asks, no_bids = [await anext(it) for _ in range(3)]
  assert no_asks.bids == [Book.Entry(Decimal(99), Decimal(3))] and no_asks.asks == []
  assert no_bids.asks == [Book.Entry(Decimal(102), Decimal(4))] and no_bids.bids == []


async def test_one_level_keeps_only_the_latest(shared: Shared):
  """The default delivery skips an unread quote for a newer one, and counts it."""
  Feeds(shared, snapshot(1, '100', '101'), snapshot(2, '99', '101'))
  market = ExtendedPerpMarket(shared=shared, name='BTC-USD')
  async with market.depth_stream(levels=1) as updates:
    await asyncio.sleep(0.01)
    book = await anext(aiter(updates))
    assert skipped(updates) == 1
  assert book.best_bid.price == 99


async def test_both_feeds_run_together(shared: Shared):
  """Two one-level consumers share a connection, beside a deeper one's."""
  feeds = Feeds(shared, snapshot(1, '100', '101'))
  market = ExtendedPerpMarket(shared=shared, name='BTC-USD')
  async with (
    market.depth_stream(levels=1) as top,
    market.depth_stream(levels=1) as again,
    market.depth_stream(levels=3) as deep,
  ):
    out = await asyncio.gather(*(anext(aiter(s)) for s in (top, again, deep)))
  assert [len(book.bids) for book in out] == [1, 1, 3]
  assert feeds.opened == [('BTC-USD', '1'), ('BTC-USD', None)]


async def test_only_rfq_markets_refuse_an_estimate(shared: Shared):
  """An RFQ market's book is indicative; an order book's best levels are estimated."""
  stream = Stream([snapshot(1, '100', '101')])
  shared.client.streams.orderbooks = lambda market, **kw: Manager(stream)  # type: ignore[method-assign]
  async with ExtendedPerpMarket(
    shared=shared, name='BTC-USD'
  ).estimated_depth_stream() as depths:
    depth = await anext(aiter(depths))
  assert (depth.bids[0].price, depth.asks[0].price) == (100, 101)
  with pytest.raises(NotImplementedError, match='indicative'):
    async with ExtendedPerpMarket(
      shared=shared, name='OP-USD'
    ).estimated_depth_stream():
      pass


def test_snapshots_are_isolated_without_deep_copies():
  """A frame's book survives later deltas, and a subscriber's entries are its own."""
  book = Book(
    bids=[Book.Entry(Decimal('100'), Decimal('1'))],
    asks=[Book.Entry(Decimal('101'), Decimal('2'))],
  )
  frame_book = book.frozen()
  book.update(Book(bids=[Book.Entry(Decimal('100'), Decimal('0'))]))
  assert [e.price for e in frame_book.bids] == [Decimal('100')] and book.bids == []
  mine, theirs = frame_book.copy(), frame_book.limit(1).copy()
  mine.asks[0].qty = Decimal('9')
  assert theirs.asks[0].qty == frame_book.asks[0].qty == Decimal('2')
