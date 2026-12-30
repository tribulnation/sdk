"""Binance streams `bookTicker` at one level and partial depth otherwise, keeping only the
newest snapshot for latest-only callers."""

from datetime import datetime, timezone
from decimal import Decimal

import pytest
from typed_binance.spot.streams.book_ticker import BookTicker as SpotBookTicker
from typed_binance.spot.streams.partial_depth import PartialDepth as SpotPartialDepth
from typed_binance.usdm_futures.public_streams.book_ticker import (
  BookTicker as PerpBookTicker,
)
from typed_binance.usdm_futures.public_streams.partial_depth import (
  PartialDepth as PerpPartialDepth,
)
from typed_core.util import Stream, StreamManager
from typing_extensions import Any, AsyncIterator, Literal

from tribulnation.binance.market.impl.mixin import Shared
from tribulnation.binance.market.perp_market import PerpMarket
from tribulnation.binance.market.spot_market import SpotMarket
from tribulnation.sdk.core import OverflowPolicy, skipped

Scope = Literal['spot', 'perp']
TIME_MS = 1791370594322
TIME = datetime(2026, 10, 7, 10, 56, 34, 322000, tzinfo=timezone.utc)
"""The transaction time `T`; the event time `E` is 5 ms later."""


def depth_push() -> dict[str, Any]:
  """One partial-depth push of five levels a side, in both exchanges' shapes."""
  bids = [(Decimal(100 - i), Decimal(1)) for i in range(5)]
  asks = [(Decimal(101 + i), Decimal(1)) for i in range(5)]
  times = {'E': TIME_MS + 5, 'T': TIME_MS}
  return {'bids': bids, 'asks': asks, 'b': bids, 'a': asks} | times


def ticker_push(scope: Scope, **fields: str) -> dict[str, Any]:
  """One `bookTicker` push; only perpetuals send times."""
  push = {'u': 7, 's': 'BTCUSDT', 'b': '100', 'B': '1.5', 'a': '101', 'A': '2'}
  times = {'E': TIME_MS + 5, 'T': TIME_MS} if scope == 'perp' else {}
  return push | times | fields


class Feeds:
  """Fake subscriptions, recording each one's feed and `keep_latest` flag."""

  def __init__(self, **ticker: str):
    self.feeds: list[str] = []
    self.keep_latest: list[bool] = []
    self.ticker = ticker
    """Fields overriding the fake `bookTicker` push."""

  def install(self, monkeypatch: pytest.MonkeyPatch):
    """Route both exchanges' `partial_depth` and `book_ticker` to this fake."""

    def partial_depth(
      endpoint: object, symbol: str, *, keep_latest: bool = False, **_: Any
    ) -> StreamManager:
      """Replace the typed `partial_depth`."""
      return self.subscribe('depth', depth_push(), keep_latest=keep_latest)

    monkeypatch.setattr(SpotPartialDepth, 'partial_depth', partial_depth)
    monkeypatch.setattr(PerpPartialDepth, 'partial_depth', partial_depth)

    def install_ticker(scope: Scope, endpoint: type):
      """Replace one exchange's `book_ticker`."""

      def book_ticker(
        endpoint: object, symbol: str, *, keep_latest: bool = False, **_: Any
      ) -> StreamManager:
        """Replace the typed `book_ticker`."""
        push = ticker_push(scope, **self.ticker)
        return self.subscribe('bookTicker', push, keep_latest=keep_latest)

      monkeypatch.setattr(endpoint, 'book_ticker', book_ticker)

    install_ticker('spot', SpotBookTicker)
    install_ticker('perp', PerpBookTicker)

  def subscribe(
    self, feed: str, push: dict[str, Any], *, keep_latest: bool
  ) -> StreamManager:
    """Push one snapshot, pretending 4 older ones were dropped unread."""
    skips = 0

    async def connect() -> Stream:
      """Open the fake subscription."""
      self.feeds.append(feed)
      self.keep_latest.append(keep_latest)

      async def rows() -> AsyncIterator[Any]:
        """Yield the push."""
        nonlocal skips
        skips = 4
        yield push

      async def unsubscribe():
        """Nothing to release."""

      return Stream(None, rows(), unsubscribe, skipped_count=lambda: skips)

    return StreamManager(connect=connect)


def market(scope: Scope) -> SpotMarket | PerpMarket:
  """A market over a public client, without catalogue requests."""
  shared = Shared.new(public=True)
  cls = SpotMarket if scope == 'spot' else PerpMarket
  return cls(shared=shared, symbol='BTCUSDT')


@pytest.mark.parametrize('scope', ['spot', 'perp'])
@pytest.mark.parametrize(
  ('levels', 'feed'), [(1, 'bookTicker'), (2, 'depth'), (None, 'depth'), (0, 'depth')]
)
async def test_one_level_reads_book_ticker(
  scope: Scope, levels: int | None, feed: str, monkeypatch: pytest.MonkeyPatch
):
  """`levels=1` reads `bookTicker`; the transaction time is kept where one is sent."""
  feeds = Feeds()
  feeds.install(monkeypatch)
  async with market(scope).depth_stream(levels=levels) as books:
    book = await anext(aiter(books))
  assert feeds.feeds == [feed]
  assert len(book.bids) == len(book.asks) == (5 if levels is None else levels)
  assert book.time == (TIME if scope == 'perp' else None)


@pytest.mark.parametrize('scope', ['spot', 'perp'])
async def test_book_ticker_empty_side(scope: Scope, monkeypatch: pytest.MonkeyPatch):
  """A side with a zero price or quantity is reported empty."""
  Feeds(a='0.00', A='0.000').install(monkeypatch)
  async with market(scope).depth_stream(levels=1) as books:
    book = await anext(aiter(books))
  assert [(e.price, e.qty) for e in book.bids] == [(Decimal(100), Decimal('1.5'))]
  assert book.asks == []


@pytest.mark.parametrize('scope', ['spot', 'perp'])
@pytest.mark.parametrize('levels', [1, None])
@pytest.mark.parametrize(
  ('queue_size', 'overflow', 'keep_latest'),
  [(1, 'latest', True), (5, 'latest', False), (100, 'fail', False)],
)
async def test_keep_latest_only_for_latest_only_callers(
  scope: Scope,
  queue_size: int,
  overflow: OverflowPolicy,
  keep_latest: bool,
  levels: int | None,
  monkeypatch: pytest.MonkeyPatch,
):
  """Only the default newest-book delivery conflates the typed subscription."""
  feeds = Feeds()
  feeds.install(monkeypatch)
  stream = market(scope).depth_stream(
    levels=levels, queue_size=queue_size, overflow=overflow
  )
  async with stream as books:
    book = await anext(aiter(books))
  assert feeds.keep_latest == [keep_latest]
  assert book.best_bid.price == Decimal(100)


@pytest.mark.parametrize('scope', ['spot', 'perp'])
@pytest.mark.parametrize('levels', [1, None])
async def test_skipped_reports_typed_skips(
  scope: Scope, levels: int | None, monkeypatch: pytest.MonkeyPatch
):
  """The yielded stream reports the typed subscription's skipped frames."""
  Feeds().install(monkeypatch)
  async with market(scope).depth_stream(levels=levels) as books:
    assert skipped(books) == 0
    await anext(aiter(books))
    assert skipped(books) == 4
