"""KuCoin streams its best bid/offer feeds at one level, and 50 levels otherwise."""

import asyncio
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from typed_core.util import Stream
from typing_extensions import Any, AsyncIterator, Literal, cast
from typed_kucoin import KuCoin

from tribulnation.kucoin.market.common import Shared
from tribulnation.kucoin.market.perp import LinearPerpMarket
from tribulnation.kucoin.market.spot import SpotMarket
from tribulnation.sdk.core import skipped

Scope = Literal['spot', 'perp']
TIME = datetime(2026, 9, 1, tzinfo=timezone.utc)
D = Decimal


def spot_quote(bid: int, bid_size: int = 2) -> dict[str, Any]:
  """One `level1` push."""
  return {'bids': (D(bid), D(bid_size)), 'asks': (D(101), D(3)), 'timestamp': TIME}


def perp_quote(bid: int, bid_size: int = 2) -> dict[str, Any]:
  """One `tickerV2` push, in contracts."""
  return {
    'symbol': 'XBTUSDTM',
    'sequence': 1,
    'bestBidPrice': D(bid),
    'bestBidSize': bid_size,
    'bestAskPrice': D(101),
    'bestAskSize': 3,
    'ts': TIME,
  }


DEEP: dict[str, Any] = {
  'bids': [(D(99 - i), 2) for i in range(50)],
  'asks': [(D(101 + i), 3) for i in range(50)],
  'timestamp': TIME,
}


class Feeds:
  """Fake public streams, recording each topic's lifetime."""

  def __init__(self, scope: Scope, *quotes: dict[str, Any]):
    self.subscribed: list[tuple[str, str]] = []
    self.unsubscribed: list[tuple[str, str]] = []
    best = 'orderbook_level1' if scope == 'spot' else 'ticker_v2'
    feeds = {
      best: self.feed('best', quotes),
      'orderbook_level50': self.feed('deep', [DEEP]),
    }
    group = 'spot_margin_public' if scope == 'spot' else 'futures_public'
    streams = SimpleNamespace(**{group: SimpleNamespace(**feeds)})
    shared = Shared(client=cast(KuCoin, SimpleNamespace(streams=streams)))
    self.market = (
      SpotMarket(shared=shared, symbol='BTC-USDT')
      if scope == 'spot'
      else LinearPerpMarket(
        shared=shared, symbol='XBTUSDTM', contract_multiplier=D('.001')
      )
    )

  def feed(self, name: str, pushes: Any) -> Any:
    """One stream method: sends the pushes, then idles."""

    async def subscribe(symbol: str) -> Stream[Any, Any, Any]:
      """Open the fake subscription."""
      self.subscribed.append((name, symbol))

      async def rows() -> AsyncIterator[Any]:
        """The pushes, then nothing."""
        for push in pushes:
          yield push
        await asyncio.Event().wait()

      async def unsubscribe():
        """Record the release."""
        self.unsubscribed.append((name, symbol))

      return Stream(None, rows(), unsubscribe)

    return subscribe


@pytest.mark.parametrize(
  ('scope', 'quote'), [('spot', spot_quote), ('perp', perp_quote)]
)
@pytest.mark.parametrize(
  ('levels', 'feed'), [(1, 'best'), (2, 'deep'), (None, 'deep'), (500, 'deep')]
)
async def test_one_level_reads_the_best_quote(
  scope: Scope, quote: Any, levels: int | None, feed: str
):
  """Books of both feeds are in base units, with KuCoin's time."""
  feeds = Feeds(scope, quote(99))
  async with asyncio.timeout(2), feeds.market.depth_stream(levels=levels) as books:
    book = await anext(aiter(books))
  assert [name for name, _ in feeds.subscribed] == [feed]
  assert len(book.bids) == len(book.asks) == min(levels or 50, 50)
  unit = 1 if scope == 'spot' else D('.001')
  assert (book.bids[0].price, book.bids[0].qty) == (99, 2 * unit)
  assert (book.asks[0].price, book.asks[0].qty) == (101, 3 * unit)
  assert book.time == TIME


@pytest.mark.parametrize(
  ('scope', 'quote'), [('spot', spot_quote), ('perp', perp_quote)]
)
async def test_an_empty_side_has_no_entry(scope: Scope, quote: Any):
  """KuCoin sends a price and a size of 0 for a contract's empty side."""
  async with (
    asyncio.timeout(2),
    Feeds(scope, quote(0, 0)).market.depth_stream(levels=1) as books,
  ):
    book = await anext(aiter(books))
  assert book.bids == []
  assert [e.price for e in book.asks] == [101]


@pytest.mark.parametrize(
  ('scope', 'quote'), [('spot', spot_quote), ('perp', perp_quote)]
)
async def test_one_level_runs_beside_the_deep_feed(scope: Scope, quote: Any):
  """Two readers of one level share an upstream of their own, and get the newest."""
  feeds = Feeds(scope, quote(97), quote(98), quote(99))
  market = feeds.market
  async with (
    asyncio.timeout(2),
    market.depth_stream() as deep,
    market.depth_stream(levels=1) as top,
  ):
    async with market.depth_stream(levels=1) as again:
      await asyncio.sleep(0.01)
      for stream in (top, again):
        assert (await anext(aiter(stream))).bids[0].price == 99
        assert skipped(stream) == 2
    assert feeds.unsubscribed == []
    assert len((await anext(aiter(deep))).bids) == 50
  assert [name for name, _ in feeds.subscribed] == ['deep', 'best']
  assert sorted(feeds.unsubscribed) == sorted(feeds.subscribed)
