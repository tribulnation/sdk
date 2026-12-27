"""Ended orders, fills, funding and candles, page by page."""

from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

from typing_extensions import Any

import pytest
from typed_phoenix import BadRequest as ClientBadRequest
from tribulnation.sdk.core import AuthError, BadRequest
from tribulnation.sdk.market import ExchangeFundingPayment, ExchangeTrade

from .fake import (
  BOOK,
  HOUR,
  SECOND,
  T0,
  Row,
  Venue,
  order,
  pages,
  resting,
  subaccount,
  trade,
)

UNSEEN = ClientBadRequest(404, {'error': 'User not found'})
SIGNATURE = '5' * 88


@pytest.mark.parametrize(
  'id',
  [
    '',
    '100',
    '0:7',
    '100:0',
    '100.0:7',
    '0100:7',
    '100:07',
    f'100:{2**64}',
    '100:7 ',
    '１:7',
  ],
)
async def test_an_id_that_is_not_phoenixs(id: str):
  """Only an id exactly as this package writes it is one."""
  sol = await Venue().market().perp.market('SOL')
  with pytest.raises(ValueError, match='not a Phoenix order id'):
    await sol.query_order(id)


async def test_query_order():
  """What rests is in the state, and what ended in the history, whole: with what it filled
  on arrival. The history turns a bid's number round."""
  fake = Venue(subaccount(orders=[{'symbol': 'SOL', 'orders': [resting('100', 7)]}]))
  isolated = order(BOOK - 9, slot=2, created=T0, traderSubaccountIndex=1)
  ended = order(BOOK - 8, slot=1, created=T0)
  fake.trader.orders_v2_paged = pages([isolated], [ended])
  sol = await fake.market().perp.market('SOL')
  rests = await sol.query_order('100:7')
  assert rests is not None and rests.active and rests.filled_qty == 2
  found = await sol.query_order('100:8')
  assert found is not None and not found.active
  assert (found.id, found.qty, found.filled_qty) == ('100:8', 5, 3)
  assert await sol.query_order('100:9') is None
  with pytest.raises(AuthError, match='rpc_url'):
    await sol.query_order(SIGNATURE)


async def test_a_wallet_that_never_used_phoenix_has_no_history():
  """Its 404 is an empty history; another refusal is an error."""
  fake = Venue()
  sol = await fake.market().perp.market('SOL')
  for name in ('orders_v2_paged', 'trades_v2_paged', 'funding_history_paged'):
    setattr(fake.trader, name, pages(UNSEEN))
  assert await sol.query_order('100:8') is None
  assert await sol.trades_history(T0, T0 + HOUR) == []
  assert await sol.funding_payments(T0, T0 + HOUR) == []
  fake.trader.trades_v2_paged = pages(ClientBadRequest(400, {'error': 'no'}))
  with pytest.raises(BadRequest):
    await sol.trades_history(T0, T0 + HOUR)


async def test_trades_history():
  """Newest first, between inclusive bounds; pages end at the first one before `start`."""
  maker = trade(
    T0 + HOUR,
    slot=5,
    liquidity='maker',
    baseLotsDelta=Decimal(-2),
    price=Decimal(100),
    orderSequenceNumber=8,
  )
  fake = Venue()
  fake.trader.trades_v2_paged = pages(
    [trade(T0 + HOUR + SECOND, slot=9), maker],
    [trade(T0, slot=3), trade(T0 - SECOND, slot=2)],
    [trade(T0, slot=1)],
  )
  sol = await fake.market().perp.market('SOL')
  found = await sol.trades_history(T0, T0 + HOUR)
  assert [(t.id, t.qty, t.maker) for t in found] == [
    ('fill-5', -2, True),
    ('fill-3', 1, False),
  ]
  assert found[0].order_id == '100:8'
  assert found[1].price == Decimal('100.1')
  assert found[1].fee is not None and found[1].fee.asset == 'USDC'


async def test_a_fills_order():
  """A taker fill is of the order its instruction sent: by the id it rested under, or by
  signature when it never rested. An order that ends later is read as far back as it
  takes. One that still rests is not known yet."""
  bid: Row = {
    'liquidity': 'maker',
    'price': Decimal(100),
    'orderSequenceNumber': BOOK - 8,
  }
  fake = Venue()
  fake.trader.trades_v2_paged = pages(
    [
      trade(T0 + 2 * SECOND, slot=4),
      trade(T0 + SECOND, slot=3, **bid),
      trade(T0, slot=2),
      trade(T0, slot=1, orderSequenceNumber=77),
    ]
  )
  fake.trader.orders_v2_paged = pages(
    [order(BOOK - 8, slot=1, created=T0)], [order(None, slot=2, created=T0)]
  )
  sol = await fake.market().perp.market('SOL')
  found = await sol.trades_history(T0, T0 + HOUR)
  assert [(t.order_id, t.client_order_id) for t in found] == [
    (None, None),
    ('100:8', 'client-1'),
    ('signature-2', 'client-2'),
    ('100:8', 'client-1'),
  ]


async def test_maker_fills_need_no_orders(monkeypatch: pytest.MonkeyPatch):
  """They have their order's id, and a wallet that quotes has thousands of orders between
  two. Their client order id is known for the orders of this client."""
  fake = Venue()
  fills = [
    trade(T0, slot=n, liquidity='maker', price=Decimal(100), orderSequenceNumber=n)
    for n in (BOOK - 8, BOOK - 7)
  ]
  fake.trader.trades_v2_paged = pages(fills)
  fake.trader.orders_v2_paged = pages(AssertionError('No order is read'))
  sol = await fake.market().perp.market('SOL')
  sent = SimpleNamespace(client_order_id='mine')
  monkeypatch.setitem(sol.shared.sender.found, '100:7', sent)
  found = await sol.trades_history(T0, T0)
  assert [(t.order_id, t.client_order_id) for t in found] == [
    ('100:8', None),
    ('100:7', 'mine'),
  ]


async def test_exchange_wide_history_names_the_market():
  """The same rows, each with its market."""
  fake = Venue()
  fake.trader.trades_v2_paged = pages([trade(T0, slot=1, marketSymbol='kBONK')])
  fake.trader.funding_history_paged = pages([payment(T0, symbol='kBONK')])
  perp = fake.market().perp
  fills = await perp.trades_history(None, T0, T0)
  assert isinstance(fills[0], ExchangeTrade) and fills[0].market_id == 'kBONK'
  paid = await perp.funding_payments(None, T0, T0)
  assert isinstance(paid[0], ExchangeFundingPayment) and paid[0].market_id == 'kBONK'


def payment(time: datetime, *, symbol: str = 'SOL', subaccount: int = 0) -> Row:
  """2 USDC received."""
  return {
    'fundingPayment': Decimal(2),
    'timestamp': time,
    'symbol': symbol,
    'subaccountIndex': subaccount,
  }


async def test_funding_payments():
  """Those of the cross account between inclusive bounds."""
  fake = Venue()
  fake.trader.funding_history_paged = pages(
    [payment(T0 + 2 * HOUR), payment(T0 + HOUR), payment(T0 + HOUR, subaccount=1)],
    [payment(T0), payment(T0 - HOUR)],
    [payment(T0)],
  )
  sol = await fake.market().perp.market('SOL')
  found = await sol.funding_payments(T0, T0 + HOUR)
  assert [(p.time, p.amount) for p in found] == [(T0 + HOUR, 2), (T0, 2)]


class Rates:
  """Hourly rates since `first`, both bounds inclusive, oldest first."""

  def __init__(self, first: datetime):
    self.first = first
    self.asked = list[timedelta]()

  async def history(
    self, symbol: str, *, start_time: datetime, end_time: datetime, limit: int
  ) -> Row:
    """The rates of a window, 1 percent each."""
    self.asked.append(end_time - start_time)
    hours = range(int((end_time - self.first) / HOUR) + 1)
    times = [self.first + n * HOUR for n in hours]
    rates: list[Row] = [
      {'fundingRatePercentage': Decimal(1), 'timestamp': time}
      for time in times
      if time >= start_time
    ]
    assert len(rates) <= limit
    return {'rates': rates}


@pytest.mark.parametrize('bounded', [True, False])
async def test_funding_rates_in_windows(bounded: bool):
  """Each hour once, newest first, across windows; without a start, until one is empty."""
  rates = Rates(T0)
  fake = Venue()
  fake.exchange.funding_rate_history = rates.history
  sol = await fake.market().perp.market('SOL')
  end = T0 + 1200 * HOUR
  found = await sol.funding_rates(T0 if bounded else None, end)
  assert [r.time for r in found] == [end - n * HOUR for n in range(1201)]
  assert found[0].rate == Decimal('0.01')
  assert len(rates.asked) == (3 if bounded else 4)


async def test_funding_rates_at_one_instant():
  """Equal bounds are one rate, and reversed ones none."""
  fake = Venue()
  fake.exchange.funding_rate_history = Rates(T0).history
  sol = await fake.market().perp.market('SOL')
  assert [r.time for r in await sol.funding_rates(T0, T0)] == [T0]
  assert await sol.funding_rates(T0 + HOUR, T0) == []


async def test_candles():
  """Every page, with the volume of each candle where Phoenix has it. Those without a trade,
  of another exchange or at the mark price, are left out."""
  prices = {name: Decimal(1) for name in ('open', 'high', 'low', 'close')}
  asked = Mock()

  def candles(**kwargs: Any) -> object:
    """Two pages, whatever was asked."""
    asked(**kwargs)
    empty: Row = {**prices, 'volume': Decimal(0), 'tradeCount': 0}
    other: Row = {'time': T0 - HOUR, **empty, 'externalSource': 'binance'}
    first: Row = {'time': T0, **prices, 'volume': Decimal(5), 'tradeCount': 3}
    forming: Row = {'time': T0 + 2 * HOUR, **empty}
    return pages([other], [other, first], [{'time': T0 + HOUR, **prices}, forming])()

  fake = Venue()
  fake.exchange.candles_v2_paged = candles
  sol = await fake.market().perp.market('SOL')
  assert await sol.candles('1h', T0, T0) == []
  asked.assert_not_called()
  read = [page async for page in sol.candles('1h', T0, T0 + 2 * HOUR)]
  assert len(read) == 2
  found = [candle for page in read for candle in page]
  assert [(c.time, c.volume, c.trades) for c in found] == [
    (T0, 5, 3),
    (T0 + HOUR, None, None),
  ]
