"""`MARKET` is a price-protected IOC limit, and `place_order(..., confirm=...)` returns
its final fill. Answered by stub endpoints: nothing reaches the network."""

from datetime import timedelta
from decimal import Decimal
from typing_extensions import Any, cast
from unittest.mock import AsyncMock, Mock

import pytest
from typed_bit2me.v1.trading.markets import Entry as MarketInfo

from tribulnation.bit2me.market.impl.mixin import Shared
from tribulnation.bit2me.market.impl.orders import dump_order
from tribulnation.bit2me.market.impl.rules import parse_rules
from tribulnation.bit2me.market.spot_market import SpotMarket
from tribulnation.sdk.market import Order

WAIT = timedelta(seconds=5)
"""A confirmation timeout far above the stubs' answers."""
INFO = cast(MarketInfo, {'symbol': 'BTC/EUR', 'tickSize': 0.5, 'amountPrecision': 5})
BUY: Order = {'type': 'MARKET', 'qty': Decimal('0.2'), 'price': Decimal('100.7')}
SELL: Order = {'type': 'MARKET', 'qty': Decimal('-0.2'), 'price': Decimal('100.2')}


@pytest.fixture(autouse=True)
def fast_polls(monkeypatch: pytest.MonkeyPatch):
  """Poll without the production backoff."""
  monkeypatch.setattr(SpotMarket, 'CONFIRM_FIRST_POLL', timedelta(0))
  monkeypatch.setattr(SpotMarket, 'CONFIRM_MAX_POLL', timedelta(milliseconds=10))


def order_row(status: str, filled: float, side: str = 'buy') -> dict[str, Any]:
  """A Bit2Me order row for order `o-1`."""
  return {
    'id': 'o-1',
    'side': side,
    'symbol': 'BTC/EUR',
    'price': 100.5,
    'amount': Decimal('0.2'),
    'filledAmount': filled,
    'status': status,
    'orderType': 'limit',
    'timeInForce': 'IOC',
  }


def market(create: AsyncMock, get: AsyncMock) -> SpotMarket:
  """The BTC/EUR market over a client whose order endpoints are the given stubs."""
  client = Mock()
  client.v1.trading.orders.create = create
  client.v1.trading.orders.get = get
  return SpotMarket(shared=Shared(client=client), meta={'info': INFO})


@pytest.mark.parametrize(
  'order,side,price', [(BUY, 'buy', '100.5'), (SELL, 'sell', '100.5')]
)
def test_market_is_an_ioc_limit_rounded_protectively(
  order: Order, side: str, price: str
):
  """Buys round down and sells up to the tick, so the bound never loosens."""
  request = dump_order('BTC/EUR', order, parse_rules(INFO))
  assert request == {
    'side': side,
    'symbol': 'BTC/EUR',
    'amount': '0.2',
    'orderType': 'limit',
    'price': price,
    'timeInForce': 'IOC',
  }


def test_market_without_a_tick_size_keeps_its_price():
  """A market config without `tickSize` sends the caller's bound unchanged."""
  rules = parse_rules(cast(MarketInfo, {'symbol': 'BTC/EUR'}))
  request = dump_order('BTC/EUR', BUY, rules)
  assert (request.get('price'), request.get('timeInForce')) == ('100.7', 'IOC')


@pytest.mark.parametrize(
  'tick,qty,price,expected',
  [
    (1, '0.2', '61000.4', '61000'),
    (0.5, '0.2', '100.2', '100'),
    (0.01, '0.2', '61000', '61000'),
    (0.01, '1E+1', '61000.00', '61000'),
  ],
)
def test_round_prices_are_sent_without_an_exponent(
  tick: float, qty: str, price: str, expected: str
):
  """A price on a power of ten goes out as plain decimals, never as `6.1E+4`."""
  info = cast(MarketInfo, {'symbol': 'BTC/EUR', 'tickSize': tick})
  order: Order = {'type': 'MARKET', 'qty': Decimal(qty), 'price': Decimal(price)}
  request = dump_order('BTC/EUR', order, parse_rules(info))
  assert request.get('price') == expected
  assert 'E' not in request.get('amount', '')


def test_limit_and_post_only_rest_without_a_time_in_force():
  """Only `MARKET` is immediate; the resting types are sent as before."""
  rules = parse_rules(INFO)
  limit: Order = {'type': 'LIMIT', 'qty': Decimal('0.2'), 'price': Decimal('100.7')}
  post: Order = {**limit, 'type': 'POST_ONLY'}
  assert 'timeInForce' not in dump_order('BTC/EUR', limit, rules)
  assert dump_order('BTC/EUR', limit, rules).get('price') == '100.7'
  assert dump_order('BTC/EUR', post, rules).get('postOnly') is True


async def test_final_reply_confirms_without_a_query():
  """A reply already `cancelled` with a partial fill is the order's final fill."""
  get = AsyncMock()
  m = market(AsyncMock(return_value=order_row('cancelled', 0.15)), get)
  response = await m.place_order(BUY, confirm=WAIT)
  assert (response.id, response.filled_qty) == ('o-1', Decimal('0.15'))
  get.assert_not_awaited()


async def test_filled_reply_without_filled_amount_is_its_whole_amount():
  """A `filled` reply that omits `filledAmount` filled its whole `amount`, not zero."""
  row = order_row('filled', 0.0)
  del row['filledAmount']
  get = AsyncMock()
  m = market(AsyncMock(return_value=row), get)
  response = await m.place_order(BUY, confirm=WAIT)
  assert response.filled_qty == Decimal('0.2')
  get.assert_not_awaited()


async def test_cancelled_reply_without_filled_amount_is_read_back():
  """A `cancelled` reply that omits `filledAmount` is not taken as unfilled: it polls."""
  row = order_row('cancelled', 0.0)
  del row['filledAmount']
  get = AsyncMock(return_value=order_row('cancelled', 0.1))
  m = market(AsyncMock(return_value=row), get)
  response = await m.place_order(BUY, confirm=WAIT)
  assert response.filled_qty == Decimal('0.1')
  get.assert_awaited_once()


@pytest.mark.parametrize('missing', ['filledAmount', 'status'])
async def test_read_without_a_known_final_fill_is_read_again(missing: str):
  """A read `cancelled` without `filledAmount`, or without a status, is not a final
  zero fill: confirming reads the order again."""
  partial = order_row('cancelled', 0.0)
  del partial[missing]
  get = AsyncMock(side_effect=[partial, order_row('cancelled', 0.1)])
  m = market(AsyncMock(return_value=order_row('open', 0.0)), get)
  response = await m.place_order(BUY, confirm=WAIT)
  assert response.filled_qty == Decimal('0.1')
  assert get.await_count == 2


async def test_reads_never_showing_the_fill_give_no_fill():
  """An order read only as `cancelled` without `filledAmount` confirms as unknown."""
  row = order_row('cancelled', 0.0)
  del row['filledAmount']
  m = market(
    AsyncMock(return_value=order_row('open', 0.0)), AsyncMock(return_value=row)
  )
  response = await m.place_order(BUY, confirm=timedelta(milliseconds=100))
  assert response.filled_qty is None


async def test_filled_read_without_filled_amount_is_its_whole_amount():
  """A `filled` read that omits `filledAmount` filled its whole `amount`."""
  row = order_row('filled', 0.0)
  del row['filledAmount']
  m = market(
    AsyncMock(return_value=order_row('open', 0.0)), AsyncMock(return_value=row)
  )
  response = await m.place_order(BUY, confirm=WAIT)
  assert response.filled_qty == Decimal('0.2')


async def test_open_reply_is_polled_until_finished():
  """An `open` reply is read back until the order is done; the fill is unsigned."""
  get = AsyncMock(
    side_effect=[
      order_row('open', 0.0, 'sell'),
      order_row('cancelled', 0.05, 'sell'),
    ]
  )
  m = market(AsyncMock(return_value=order_row('open', 0.0, 'sell')), get)
  response = await m.place_order(SELL, confirm=WAIT)
  assert response.filled_qty == Decimal('0.05')
  assert get.await_count == 2


async def test_never_finished_gives_no_fill():
  """An order still open at the deadline confirms as unknown, not as zero."""
  get = AsyncMock(return_value=order_row('open', 0.0))
  m = market(AsyncMock(return_value=order_row('open', 0.0)), get)
  response = await m.place_order(BUY, confirm=timedelta(milliseconds=100))
  assert (response.id, response.filled_qty) == ('o-1', None)


async def test_unconfirmed_open_reply_reports_no_fill():
  """Without `confirm` an `open` reply is returned as is, its fill unknown."""
  get = AsyncMock()
  m = market(AsyncMock(return_value=order_row('open', 0.1)), get)
  response = await m.place_order(BUY)
  assert response.filled_qty is None
  get.assert_not_awaited()


def test_market_confirms_orders():
  """`place_order` takes `confirm` and `query_order` reads finished orders."""
  m = market(AsyncMock(), AsyncMock())
  assert m.confirms_orders()
