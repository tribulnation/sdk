"""Bybit streams `orderbook.1` at one level, the 200-level feed above 50 and the 50-level one otherwise, and times every book."""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from typed_bybit import Bybit
from typed_bybit.linear.orderbook import Orderbook as LinearOrderbook
from typed_bybit.market.orderbook import OrderbookEndpoint
from typed_bybit.spot.orderbook import Orderbook as SpotOrderbook
from typed_core.util import Stream, StreamManager
from typing_extensions import Any, AsyncIterator, Literal

from tribulnation.bybit.market.impl.mixin import Cache
from tribulnation.bybit.market.perp_market import PerpMarket
from tribulnation.bybit.market.spot_market import SpotMarket
from tribulnation.sdk.core import skipped

Scope = Literal['spot', 'linear']

MATCHED = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)
"""Every push's `cts`."""
PUSHED = MATCHED + timedelta(seconds=3)
"""Every push's `ts`."""


def push(*bids: tuple[int, str], ask: str = '1') -> dict[str, Any]:
  """One order book push: `(price, size)` bids, and one ask at 101."""
  levels = [(Decimal(price), Decimal(size)) for price, size in bids]
  asks = [(Decimal(101), Decimal(ask))] if ask else []
  return {
    'type': 'snapshot',
    'ts': PUSHED,
    'cts': MATCHED,
    's': 'BTCUSDT',
    'b': levels,
    'a': asks,
    'u': 2,
    'seq': 1,
  }


class Feeds:
  """Fake `orderbook` subscriptions, recording each topic's lifetime."""

  def __init__(self, monkeypatch: pytest.MonkeyPatch):
    self.subscribed: list[str] = []
    self.unsubscribed: list[str] = []
    self.pushes: dict[int, list[dict[str, Any]]] = {
      1: [push((100, '1')), push((99, '2'))],
      50: [push(*((100 - i, '1') for i in range(50)))],
      200: [push(*((1000 - i, '1') for i in range(200)))],
    }
    self.install('spot', SpotOrderbook, monkeypatch)
    self.install('linear', LinearOrderbook, monkeypatch)

  def install(self, scope: Scope, endpoint: type, monkeypatch: pytest.MonkeyPatch):
    """Route one category's `orderbook` to this fake."""

    def orderbook(self_: object, depth: int, *, symbol: str, **_: Any) -> StreamManager:
      """Replace the typed `orderbook`."""
      return self.subscribe(f'{scope}:orderbook.{depth}.{symbol}', self.pushes[depth])

    monkeypatch.setattr(endpoint, 'orderbook', orderbook)

  def subscribe(self, topic: str, pushes: list[dict[str, Any]]) -> StreamManager:
    """Send the pushes, then idle until unsubscribed."""

    async def connect() -> Stream:
      """Open the fake subscription."""
      self.subscribed.append(topic)

      async def rows() -> AsyncIterator[Any]:
        """Yield the pushes, then wait."""
        for row in pushes:
          yield row
        await asyncio.Event().wait()

      async def unsubscribe():
        """Record the release."""
        self.unsubscribed.append(topic)

      return Stream(None, rows(), unsubscribe)

    return StreamManager(connect=connect)


def market(scope: Scope) -> SpotMarket | PerpMarket:
  """A public market, without catalogue requests."""
  cls = SpotMarket if scope == 'spot' else PerpMarket
  return cls(client=Bybit.new(public=True), cache=Cache(), symbol='BTCUSDT')


@pytest.mark.parametrize('scope', ['spot', 'linear'])
@pytest.mark.parametrize(
  ('levels', 'depth', 'served'),
  [
    (1, 1, 1),
    (2, 50, 2),
    (50, 50, 50),
    (51, 200, 51),
    (10**6, 200, 200),
    (None, 50, 50),
    (0, 50, 0),
  ],
)
async def test_levels_choose_the_feed(
  scope: Scope,
  levels: int | None,
  depth: int,
  served: int,
  monkeypatch: pytest.MonkeyPatch,
):
  """One level reads `orderbook.1`, more than 50 `orderbook.200`, the rest `orderbook.50`."""
  feeds = Feeds(monkeypatch)
  async with market(scope).depth_stream(levels=levels) as books:
    book = await anext(aiter(books))
  assert (
    feeds.subscribed == feeds.unsubscribed == [f'{scope}:orderbook.{depth}.BTCUSDT']
  )
  assert len(book.bids) == served
  assert book.time == (PUSHED if levels == 1 else MATCHED)


@pytest.mark.parametrize('scope', ['spot', 'linear'])
@pytest.mark.parametrize('raw', [False, True])
async def test_rest_books_have_the_snapshot_time(
  scope: Scope, raw: bool, monkeypatch: pytest.MonkeyPatch
):
  """REST `depth` is timed by `ts`, decoded or, unvalidated, in milliseconds."""

  async def orderbook(self_: object, *_: Any, **kwargs: Any) -> dict[str, Any]:
    """Replace the typed `orderbook`."""
    ts = int(PUSHED.timestamp() * 1000) if raw else PUSHED
    return {**push((100, '1')), 'ts': ts}

  monkeypatch.setattr(OrderbookEndpoint, 'orderbook', orderbook)
  assert (await market(scope).depth()).time == PUSHED


@pytest.mark.parametrize('scope', ['spot', 'linear'])
async def test_an_estimate_reads_the_three_feeds(
  scope: Scope, monkeypatch: pytest.MonkeyPatch
):
  """`orderbook.1`, `orderbook.50` and `orderbook.200`."""
  feeds = Feeds(monkeypatch)
  async with market(scope).estimated_depth_stream() as depths:
    await anext(aiter(depths))
    await asyncio.sleep(0.01)
  assert feeds.subscribed == [f'{scope}:orderbook.{n}.BTCUSDT' for n in (1, 50, 200)]


async def test_one_level_pushes_replace_each_other(monkeypatch: pytest.MonkeyPatch):
  """`orderbook.1` sends only snapshots: a new best bid leaves no old level behind."""
  Feeds(monkeypatch)
  stream = market('linear').depth_stream(levels=1, queue_size=10, overflow='fail')
  async with stream as books:
    it = aiter(books)
    prices = [[e.price for e in (await anext(it)).bids] for _ in range(2)]
  assert prices == [[Decimal(100)], [Decimal(99)]]


async def test_a_repeated_quote_has_a_new_time(monkeypatch: pytest.MonkeyPatch):
  """Bybit repeats an unchanged `orderbook.1`: its book is as recent as the push."""
  feeds = Feeds(monkeypatch)
  later = PUSHED + timedelta(seconds=3)
  feeds.pushes[1] = [push((100, '1')), {**push((100, '1')), 'ts': later}]
  stream = market('linear').depth_stream(levels=1, queue_size=10, overflow='fail')
  async with stream as books:
    it = aiter(books)
    assert [(await anext(it)).time for _ in range(2)] == [PUSHED, later]


async def test_a_delta_moves_the_time(monkeypatch: pytest.MonkeyPatch):
  """A 50-level book has its last change's `cts`, decoded or, unvalidated, in ms."""
  feeds = Feeds(monkeypatch)
  later = MATCHED + timedelta(milliseconds=20)
  delta = push((100, '2'))
  delta.update(type='delta', cts=int(later.timestamp() * 1000))
  feeds.pushes[50].append(delta)
  stream = market('linear').depth_stream(queue_size=10, overflow='fail')
  async with stream as books:
    it = aiter(books)
    assert [(await anext(it)).time for _ in range(2)] == [MATCHED, later]


async def test_one_level_keeps_only_the_latest(monkeypatch: pytest.MonkeyPatch):
  """The default delivery skips an unread book for a newer one, and counts it."""
  Feeds(monkeypatch)
  async with market('linear').depth_stream(levels=1) as books:
    await asyncio.sleep(0.01)
    book = await anext(aiter(books))
    assert skipped(books) == 1
  assert book.best_bid.price == Decimal(99)


async def test_one_level_empty_side(monkeypatch: pytest.MonkeyPatch):
  """A side Bybit sends empty is empty."""
  feeds = Feeds(monkeypatch)
  feeds.pushes[1] = [push((100, '1'), ask='')]
  async with market('linear').depth_stream(levels=1) as books:
    book = await anext(aiter(books))
  assert len(book.bids) == 1 and book.asks == []


async def test_both_feeds_run_together(monkeypatch: pytest.MonkeyPatch):
  """Two one-level consumers share a feed, beside a deep one of the same symbol."""
  feeds = Feeds(monkeypatch)
  m = market('linear')
  async with (
    m.depth_stream(levels=1) as top,
    m.depth_stream(levels=1) as top_again,
    m.depth_stream(levels=20) as deep,
  ):
    out = await asyncio.gather(*(anext(aiter(s)) for s in (top, top_again, deep)))
  assert [len(b.bids) for b in out] == [1, 1, 20]
  assert sorted(feeds.subscribed) == [
    'linear:orderbook.1.BTCUSDT',
    'linear:orderbook.50.BTCUSDT',
  ]
