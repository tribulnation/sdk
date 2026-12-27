"""REST depth, and the book maintained from edgeX's snapshot and updates."""

import asyncio
from decimal import Decimal as D

import pytest

from tribulnation.edgex.market.exchanges import EdgexPerpExchange
from tribulnation.sdk.core import MissingData, NetworkError
from tribulnation.sdk.market import Book

from .conftest import FakeEdgex, book

CHANNEL = 'depth.30000001.200'
SNAPSHOT = book(1, 5, bids={'100': '1', '99': '2'}, asks={'101': '3'})


def levels(entries: list[Book.Entry]) -> list[tuple[D, D]]:
  """Each level's price and size."""
  return [(e.price, e.qty) for e in entries]


@pytest.mark.parametrize(
  ('asked', 'level', 'served'),
  [(None, '200', 30), (1, '15', 1), (15, '15', 15), (16, '200', 16), (999, '200', 30)],
)
async def test_rest_depth_uses_the_smallest_covering_level(
  edgex: FakeEdgex,
  exchange: EdgexPerpExchange,
  asked: int | None,
  level: str,
  served: int,
):
  """edgeX serves 15 or 200 levels; the book is trimmed to `levels`, best first."""
  bids = {str(100 - i): '1' for i in range(30)}
  asks = {str(101 + i): '2' for i in range(30)}
  edgex.answers['getDepth'] = lambda query: [book(1, 2, bids=bids, asks=asks)]
  got = await exchange.depth('BTCUSDC', levels=asked)
  assert edgex.asked('getDepth') == [{'contractId': '30000001', 'level': level}]
  assert (got.best_bid.price, got.best_ask.price, got.time) == (100, 101, None)
  assert len(got.bids) == len(got.asks) == served


async def test_an_empty_answer_is_not_an_empty_book(
  edgex: FakeEdgex, exchange: EdgexPerpExchange
):
  """edgeX answers an unknown contract with no row; a book without levels is a book."""
  edgex.answers['getDepth'] = lambda query: []
  with pytest.raises(MissingData) as missing:
    await exchange.depth('BTCUSDC')
  assert (missing.value.market_id, missing.value.field) == ('BTCUSDC', 'depth')
  edgex.answers['getDepth'] = lambda query: [book(1, 1, bids={}, asks={})]
  assert (await exchange.depth('BTCUSDC')).bids == []


async def test_updates_set_absolute_sizes_and_snapshots_replace(
  edgex: FakeEdgex, exchange: EdgexPerpExchange
):
  """An update starts at the version the last message ended at; `0` removes a level."""
  update = book(5, 6, bids={'100': '0', '99': '7'}, asks={'102': '4'})
  another = book(6, 8, bids={'98': '1'}, asks={})
  replaced = book(8, 9, bids={'90': '1'}, asks={'91': '1'})
  edgex.channels[CHANNEL] = [
    ('Snapshot', [SNAPSHOT]),
    ('changed', [update]),
    ('changed', [another]),
    ('Snapshot', [replaced]),
  ]
  async with exchange.depth_stream('BTCUSDC', queue_size=9, overflow='fail') as books:
    first, second, third, fourth = [await anext(aiter(books)) for _ in range(4)]
  assert levels(first.bids) == [(100, 1), (99, 2)] and first.time is None
  assert levels(second.bids) == [(99, 7)]
  assert levels(second.asks) == [(101, 3), (102, 4)]
  assert levels(third.bids) == [(99, 7), (98, 1)]
  assert levels(fourth.bids) == [(90, 1)]


@pytest.mark.parametrize(
  'messages',
  [
    [('Snapshot', [SNAPSHOT]), ('changed', [book(6, 7, bids={}, asks={})])],
    [('changed', [SNAPSHOT])],
  ],
  ids=['gap', 'update before the snapshot'],
)
async def test_a_missed_update_fails_the_stream(
  edgex: FakeEdgex,
  exchange: EdgexPerpExchange,
  messages: list[tuple[str, list[dict[str, object]]]],
):
  """The stream never serves a book it cannot vouch for; a new one starts afresh."""
  edgex.channels[CHANNEL] = messages
  with pytest.raises(NetworkError, match='skipped'):
    async with exchange.depth_stream('BTCUSDC', queue_size=9, overflow='fail') as books:
      async for _ in books:
        pass
  edgex.channels[CHANNEL] = [('Snapshot', [SNAPSHOT])]
  async with exchange.depth_stream('BTCUSDC') as books:
    assert levels((await anext(aiter(books))).asks) == [(101, 3)]
  assert edgex.frames == [('subscribe', CHANNEL), ('unsubscribe', CHANNEL)] * 2


async def test_a_dropped_connection_fails_every_stream(
  edgex: FakeEdgex, exchange: EdgexPerpExchange
):
  """Nothing reconnects by itself; subscribing again reads a new snapshot."""
  eth = 'depth.30000002.200'
  edgex.channels |= {
    CHANNEL: [('Snapshot', [SNAPSHOT])],
    eth: [('Snapshot', [SNAPSHOT])],
  }

  async def drain(market: str, ready: asyncio.Event):
    """Read a market's books until its stream ends."""
    async with exchange.depth_stream(market) as books:
      async for _ in books:
        ready.set()

  ready = [asyncio.Event(), asyncio.Event()]
  tasks = [
    asyncio.create_task(drain(market, event))
    for market, event in zip(['BTCUSDC', 'ETHUSDC'], ready)
  ]
  await asyncio.gather(*(event.wait() for event in ready))
  await edgex.sockets[0].close()
  for task in tasks:
    with pytest.raises(NetworkError):
      await task
  async with exchange.depth_stream('BTCUSDC') as books:
    assert (await anext(aiter(books))).best_bid.price == 100
  assert len(edgex.sockets) == 2


async def test_subscribers_share_an_upstream_but_not_their_books(
  edgex: FakeEdgex, exchange: EdgexPerpExchange
):
  """Subscribers of one level share its channel, each with its own trimmed copy; the
  15-level book is another channel."""
  small = 'depth.30000001.15'
  edgex.channels |= {
    CHANNEL: [('Snapshot', [SNAPSHOT])],
    small: [('Snapshot', [SNAPSHOT])],
  }
  async with (
    exchange.depth_stream('BTCUSDC') as whole,
    exchange.depth_stream('BTCUSDC', levels=20) as wide,
    exchange.depth_stream('BTCUSDC', levels=1) as top,
  ):
    await edgex.push(CHANNEL, 'changed', [book(5, 6, bids={'98': '1'}, asks={})])
    mine, theirs = await anext(aiter(whole)), await anext(aiter(wide))
    mine.bids.clear()
    assert len(theirs.bids) > 0
    assert levels((await anext(aiter(top))).bids) == [(100, 1)]
  subscribed = [channel for kind, channel in edgex.frames if kind == 'subscribe']
  assert subscribed == [CHANNEL, small]
