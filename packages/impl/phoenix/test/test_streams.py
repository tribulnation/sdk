"""The streams every subscriber shares."""

import asyncio
from decimal import Decimal

import pytest
from typed_phoenix import NetworkError as ClientNetworkError
from tribulnation.sdk.core import NetworkError

from .fake import T0, Row, Trading, Venue


def book(bid: int) -> Row:
  """A message of the book: the whole of it."""
  levels = [(Decimal(bid), Decimal(1)), (Decimal(bid - 1), Decimal(2))]
  return {'bids': levels, 'asks': [(Decimal(bid + 1), Decimal(3))], 'timestamp': T0}


def fill(market: str, *, before: int, after: int, **overrides: str) -> Row:
  """A maker fill of the wallet's stream."""
  row: Row = {
    'signature': 'signature',
    'fillId': f'{market}-{after}',
    'market': market,
    'timestamp': T0,
    'baseQtyBefore': Decimal(before),
    'baseQtyAfter': Decimal(after),
    'price': Decimal('676.1500000000001'),
    'fee': Decimal('0.1'),
    'liquidity': 'maker',
  }
  return row | overrides


def delta(*fills: Row, subaccount: int = 0) -> Row:
  """A change of one account."""
  change: Row = {'subaccountIndex': subaccount, 'tradeHistory': list(fills)}
  return {'messageType': 'delta', 'deltas': [change]}


async def test_the_book_is_shared():
  """Two subscribers of one market share one upstream, and each has its own copy."""
  fake = Venue()
  perp = fake.market().perp
  one, other = await perp.market('SOL'), await perp.market('SOL')
  async with one.depth_stream(levels=1) as first, other.depth_stream() as second:
    await fake.book.queue.put(book(99))
    a, b = await anext(aiter(first)), await anext(aiter(second))
  assert (len(a.bids), len(b.bids)) == (1, 2)
  assert a.time == T0
  assert (fake.book.opened, fake.book.closed) == (1, 1)


async def test_fills_of_one_market():
  """Those of the cross account, signed by the change of the position. The order of one
  sent elsewhere is not known."""
  fake = Venue()
  sol = await fake.market().perp.market('SOL')
  async with sol.trades_stream() as fills:
    await fake.updates.queue.put({'messageType': 'snapshot'})
    await fake.updates.queue.put(delta(fill('SOL', before=0, after=9), subaccount=1))
    await fake.updates.queue.put(
      {'messageType': 'delta', 'deltas': [{'subaccountIndex': 0}]}
    )
    await fake.updates.queue.put(
      delta(fill('kBONK', before=0, after=1), fill('SOL', before=3, after=1))
    )
    found = await asyncio.wait_for(anext(aiter(fills)), 5)
  assert (found.id, found.qty, found.maker) == ('SOL-1', -2, True)
  assert found.price == Decimal('676.15')
  assert found.order_id is None
  assert fake.updates.closed == 1


async def test_the_order_of_a_fill(trading: Trading):
  """Known for the taker fills of an order that this client sent, by the id it was given,
  and not for its maker fills. A fill can come before the id does."""
  trading.chain.offered = Decimal('0.4')
  sol, updates = trading.market(), trading.venue.updates
  key = sol.random_client_order_id()
  placed = await sol.place_order(
    {
      'type': 'LIMIT',
      'qty': Decimal(1),
      'price': Decimal(20),
      'client_order_id': key,
    }
  )
  signature = next(iter(trading.chain.landed))
  async with sol.trades_stream() as fills:
    for liquidity in ('taker', 'maker'):
      row = fill('SOL', before=0, after=1, signature=signature, liquidity=liquidity)
      await updates.queue.put(delta(row))
    stream = aiter(fills)
    taker, maker = await anext(stream), await anext(stream)
    assert (taker.order_id, taker.client_order_id) == (placed.id, key)
    assert (maker.order_id, maker.client_order_id) == (None, None)
    sol.shared.sender.found[signature].result = None
    row = fill('SOL', before=0, after=1, signature=signature, liquidity='taker')
    await updates.queue.put(delta(row))
    early = await anext(stream)
  assert (early.order_id, early.client_order_id) == (None, key)


async def test_a_dropped_stream_raises():
  """As an SDK error, not an end."""
  fake = Venue()
  sol = await fake.market().perp.market('SOL')
  async with sol.depth_stream() as books:
    await fake.book.queue.put(ClientNetworkError('gone'))
    with pytest.raises(NetworkError):
      await asyncio.wait_for(anext(aiter(books)), 5)
