"""Books, and the streams every subscriber shares."""

from datetime import timedelta
from decimal import Decimal

from typing_extensions import Any

import pytest
from typed_bingx import NetworkError as ClientNetworkError

from tribulnation.sdk.core import MissingData, NetworkError

from .conftest import T0, Fake

D = Decimal
SIDES: dict[str, Any] = {
  'lastUpdateId': 1,
  'bids': [(D(99), D(1)), (D(98), D(2))],
  'asks': [(D(102), D(4)), (D(101), D(3))],  # BingX sends the best last.
}
MESSAGE: dict[str, Any] = {
  'code': 0,
  'dataType': 'BTC-USDT@depth5',
  'success': True,
  'timestamp': T0,
  'data': SIDES,
}


def event(symbol: str = 'BTC-USDT', **overrides: Any) -> dict[str, Any]:
  """An order event: a taker sell that filled, with a fee."""
  row: dict[str, Any] = {
    's': symbol,
    'i': 5,
    'C': 'mine',
    'S': 'SELL',
    'x': 'TRADE',
    'X': 'FILLED',
    'l': D(3),
    'L': D(100),
    't': 9,
    'T': T0,
    'm': False,
    'n': D('-0.3'),
    'N': 'USDT',
  }
  return {'code': 0, 'dataType': 'spot.executionReport', 'data': row | overrides}


@pytest.mark.parametrize(
  ('levels', 'limit'), [(None, 1000), (1, 1), (7, 7), (5000, 1000)]
)
async def test_depth(fake: Fake, levels: int | None, limit: int):
  """More levels than BingX serves ask for its maximum; both sides come out best first."""
  fake.market.depth.return_value = {'ts': T0, **SIDES}
  book = await fake.btc.depth(levels=levels)
  fake.market.depth.assert_awaited_once_with('BTC-USDT', limit=limit)
  assert (book.best_bid.price, book.best_ask.price, book.time) == (99, 101, T0)


async def test_no_levels_are_refused(fake: Fake):
  """Nothing is requested for a book without levels."""
  with pytest.raises(ValueError, match='levels'):
    await fake.btc.depth(levels=0)
  with pytest.raises(ValueError, match='levels'):
    async with fake.btc.depth_stream(levels=0):
      pass
  assert fake.books.requests == []


@pytest.mark.parametrize(
  ('levels', 'level'), [(None, 1000), (1, 5), (5, 5), (6, 10), (101, 500), (5000, 1000)]
)
async def test_the_stream_is_the_smallest_that_covers_the_levels(
  fake: Fake, levels: int | None, level: int
):
  """BingX streams a book at fixed depths."""
  async with fake.btc.depth_stream(levels=levels):
    pass
  assert fake.books.requests == [(('BTC-USDT',), {'level': level})]


async def test_book_subscribers_share_one_upstream(fake: Fake):
  """Each gets its own copy, trimmed; the last one out unsubscribes."""
  async with (
    fake.btc.depth_stream(levels=1) as one,
    fake.btc.depth_stream(levels=5) as all,
  ):
    await fake.books.queue.put(MESSAGE)
    first, second = await anext(aiter(one)), await anext(aiter(all))
  assert [entry.price for entry in first.asks] == [101]
  assert [entry.price for entry in second.asks] == [101, 102]
  assert first.time == T0
  assert len(fake.books.requests) == fake.books.closed == 1


async def test_a_dropped_stream_raises(fake: Fake):
  """The SDK's own error reaches the subscriber."""
  async with fake.btc.depth_stream() as stream:
    await fake.books.queue.put(ClientNetworkError('closed'))
    with pytest.raises(NetworkError):
      await anext(aiter(stream))


async def test_trades_stream(fake: Fake):
  """Only this market's events with a fill are trades; a paid fee is positive."""
  async with fake.btc.trades_stream() as stream:
    for message in (
      event('ETH-USDT'),
      event(x='NEW', l=D(0)),
      event(l=D(0)),
      event(),
    ):
      await fake.orders.queue.put(message)
    trade = await anext(aiter(stream))
  assert (trade.id, trade.order_id, trade.client_order_id) == ('9', '5', 'mine')
  assert (trade.price, trade.qty, trade.maker, trade.time) == (100, -3, False, T0)
  assert trade.fee is not None
  assert (trade.fee.amount, trade.fee.asset) == (D('0.3'), 'USDT')


async def test_a_fill_without_its_maker_flag_raises(fake: Fake):
  """It is never guessed."""
  message = event()
  del message['data']['m']
  async with fake.btc.trades_stream() as stream:
    await fake.orders.queue.put(message)
    with pytest.raises(MissingData):
      await anext(aiter(stream))


async def test_markets_share_the_account_stream(fake: Fake):
  """One subscription serves every market of the account."""
  eth = type(fake.btc)(shared=fake.shared, symbol='ETH-USDT')
  async with fake.btc.trades_stream() as btc, eth.trades_stream() as other:
    await fake.orders.queue.put(event('ETH-USDT', T=T0 + timedelta(seconds=1)))
    await fake.orders.queue.put(event())
    assert (await anext(aiter(btc))).time == T0
    assert (await anext(aiter(other))).time == T0 + timedelta(seconds=1)
  assert len(fake.orders.requests) == fake.orders.closed == 1
