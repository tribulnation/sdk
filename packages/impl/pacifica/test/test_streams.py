"""Books, and the streams every subscriber shares."""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

from typing_extensions import Any, AsyncIterator, cast

import pytest
from typed_core.util import Stream, StreamManager
from typed_pacifica import NetworkError as ClientNetworkError
from typed_pacifica import Pacifica

from tribulnation.pacifica.core import Shared
from tribulnation.pacifica.market.markets import PacificaPerpMarket, PacificaSpotMarket
from tribulnation.sdk.core import NetworkError, skipped
from tribulnation.sdk.market import Book

T0 = datetime(2026, 12, 23, 10, tzinfo=timezone.utc)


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


def level(price: int) -> dict[str, Any]:
  """One price level."""
  return {'p': Decimal(price), 'a': Decimal(2), 'n': 1}


def book(bid: int) -> dict[str, Any]:
  """A two-level book: bids, then asks."""
  bids, asks = [level(bid), level(bid - 1)], [level(bid + 1), level(bid + 2)]
  return {'s': 'BTC', 'l': (bids, asks), 't': T0}


def fill(symbol: str, **overrides: Any) -> dict[str, Any]:
  """An `account_trades` row: a maker sell that closes a long, with a rebate."""
  row: dict[str, Any] = {
    'h': 9,
    'i': 5,
    'I': None,
    's': symbol,
    'p': Decimal(100),
    'a': Decimal(3),
    'te': 'fulfill_maker',
    'ts': 'close_long',
    'f': Decimal('-0.01'),
    't': T0,
  }
  return row | overrides


def shared(**streams: Any) -> Shared:
  """A `Shared` over a fake client with the given channels."""
  client = SimpleNamespace(
    streams=SimpleNamespace(**streams),
    markets=SimpleNamespace(
      info=AsyncMock(
        return_value=[
          {'symbol': 'BTC', 'instrument_type': 'perpetual', 'base_asset': 'BTC'},
          {'symbol': 'SOL-USDC', 'instrument_type': 'spot', 'base_asset': 'SOL'},
        ]
      ),
      orderbook=AsyncMock(return_value=book(100)),
    ),
  )
  return Shared(client=cast(Pacifica, client), address='addr')


async def test_depth_trims_to_levels():
  """`l` is bids then asks; `levels` is an upper bound."""
  market = PacificaPerpMarket(shared=shared(), symbol='BTC')
  full = await market.depth(levels=1000)
  assert [e.price for e in full.bids] == [100, 99] and full.time == T0
  assert [e.price for e in full.asks] == [101, 102] and full.asks[0].qty == 2
  assert len((await market.depth(levels=1)).asks) == 1


async def test_depth_streams_share_one_upstream():
  """Two subscribers read one subscription, each its own trimmed copy; the last to leave
  closes it."""
  feed = Feed()
  market = PacificaPerpMarket(shared=shared(orderbook=feed.manager), symbol='BTC')
  async with market.depth_stream() as full:
    async with market.depth_stream(levels=0) as none:
      feed.queue.put_nowait(book(100))
      first, trimmed = await anext(aiter(full)), await anext(aiter(none))
      assert (len(first.bids), len(trimmed.bids)) == (2, 0)
      feed.queue.put_nowait(book(200))
      assert (await anext(aiter(full))).best_bid.price == 200
    assert (feed.opened, feed.closed) == (1, 0)
  assert (feed.opened, feed.closed) == (1, 1)


def bbo(**changes: Any) -> dict[str, Any]:
  """A `bbo` message: 2 bid at 100, 3 offered at 101."""
  row: dict[str, Any] = {'s': 'BTC', 'i': 1, 'li': 2, 't': T0 + timedelta(seconds=1)}
  quote = {'b': Decimal(100), 'B': Decimal(2), 'a': Decimal(101), 'A': Decimal(3)}
  return row | quote | changes


@pytest.mark.parametrize(
  ('cls', 'symbol'), [(PacificaPerpMarket, 'BTC'), (PacificaSpotMarket, 'SOL-USDC')]
)
async def test_one_level_reads_the_bbo(
  cls: type[PacificaPerpMarket | PacificaSpotMarket], symbol: str
):
  """`levels=1` subscribers share the `bbo` channel, each with its own copy, beside the
  `book` channel every other `levels` reads."""
  quotes, books = Feed(), Feed()
  ctx = shared(bbo=quotes.manager, orderbook=books.manager)
  market = cls(shared=ctx, symbol=symbol)
  async with (
    market.depth_stream(levels=1) as top,
    market.depth_stream(levels=1) as top_again,
    market.depth_stream(levels=2) as two,
    market.depth_stream() as full,
  ):
    quotes.queue.put_nowait(bbo())
    books.queue.put_nowait(book(90))
    found = [await anext(aiter(s)) for s in (top, top_again, two, full)]
    found[0].bids.clear()
    assert (quotes.opened, books.opened) == (1, 1)
  assert (quotes.closed, books.closed) == (1, 1)
  assert found[1].bids == [Book.Entry(Decimal(100), Decimal(2))]
  assert found[1].asks == [Book.Entry(Decimal(101), Decimal(3))]
  assert found[1].time == T0 + timedelta(seconds=1)
  assert [(len(b.bids), b.best_bid.price) for b in found[2:]] == [(2, 90), (2, 90)]


async def test_one_level_empty_side():
  """A side without an amount is empty."""
  feed = Feed()
  market = PacificaPerpMarket(shared=shared(bbo=feed.manager), symbol='BTC')
  async with market.depth_stream(levels=1) as stream:
    feed.queue.put_nowait(bbo(a=Decimal(0), A=Decimal(0)))
    found = await anext(aiter(stream))
  assert len(found.bids) == 1 and found.asks == []


async def test_one_level_keeps_only_the_latest():
  """An unread quote is skipped for a newer one, and counted."""
  feed = Feed()
  market = PacificaPerpMarket(shared=shared(bbo=feed.manager), symbol='BTC')
  async with market.depth_stream(levels=1) as stream:
    feed.queue.put_nowait(bbo())
    feed.queue.put_nowait(bbo(b=Decimal(99)))
    await asyncio.sleep(0.01)
    assert (await anext(aiter(stream))).best_bid.price == 99
    assert skipped(stream) == 1


async def test_fills_are_shared_and_filtered():
  """Every market reads one account subscription and keeps only its own fills."""
  feed = Feed()
  ctx = shared(account_trades=feed.manager)
  btc = PacificaPerpMarket(shared=ctx, symbol='BTC')
  eth = PacificaPerpMarket(shared=ctx, symbol='ETH')
  async with btc.trades_stream() as b, eth.trades_stream() as e:
    feed.queue.put_nowait(
      [fill('ETH'), fill('BTC', ts='close_short', te='fulfill_taker', i=None)]
    )
    sell, buy = await anext(aiter(e)), await anext(aiter(b))
  assert (sell.id, sell.order_id, sell.qty, sell.maker) == ('9', '5', -3, True)
  assert sell.fee is not None
  assert (sell.fee.amount, sell.fee.asset) == (Decimal('-0.01'), 'USDC')
  assert (buy.order_id, buy.qty, buy.maker) == (None, 3, False)
  assert (feed.opened, feed.closed) == (1, 1)


async def test_spot_fills_pay_their_fee_in_the_asset_received():
  """The stream sends every fee in USD: a buy's is turned into SOL at the fill's price."""
  feed = Feed()
  market = PacificaSpotMarket(
    shared=shared(account_trades=feed.manager), symbol='SOL-USDC'
  )
  async with market.trades_stream() as stream:
    feed.queue.put_nowait(
      [fill('SOL-USDC', ts=side, f=Decimal(3)) for side in ('open_long', 'open_short')]
    )
    trades = aiter(stream)
    buy, sell = await anext(trades), await anext(trades)
  assert buy.fee is not None and sell.fee is not None
  assert (buy.qty, buy.fee.amount, buy.fee.asset) == (3, Decimal('0.03'), 'SOL')
  assert (sell.qty, sell.fee.amount, sell.fee.asset) == (-3, 3, 'USDC')


async def test_a_dropped_stream_raises_and_can_be_reopened():
  """The client's error is translated, and the next subscriber subscribes again."""
  feed = Feed()
  market = PacificaPerpMarket(shared=shared(orderbook=feed.manager), symbol='BTC')
  async with market.depth_stream() as stream:
    feed.queue.put_nowait(ClientNetworkError('dropped'))
    with pytest.raises(NetworkError):
      await anext(aiter(stream))
  async with market.depth_stream() as stream:
    feed.queue.put_nowait(book(100))
    assert (await anext(aiter(stream))).best_bid.price == 100
  assert feed.opened == 2
