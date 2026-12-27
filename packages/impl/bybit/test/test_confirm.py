"""`MARKET` is a protective `IOC` limit, and `confirm` reads the order until it is done."""

from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from typing_extensions import Any, Literal, cast

import pytest
from typed_bybit import Bybit
from typed_bybit.market.instruments import ContractInstrument, SpotInstrument
from typed_bybit.trade.create_order import CreateLimitOrderRequest, CreateOrderResult
from typed_bybit.trade.open_orders import OpenOrder, OpenOrdersResult
from typed_bybit.trade.order_history import OrderHistoryResult

from tribulnation.bybit.market import PerpMarket, SpotMarket
from tribulnation.bybit.market.impl import Cache, order_request
from tribulnation.sdk.market import Order

ORDER_ID = '1f1a8b6c'


def row(status: str, *, side: str = 'Sell', filled: str = '0.3') -> OpenOrder:
  """One order as either order endpoint reports it, with the fields mapped."""
  return cast(
    OpenOrder,
    {
      'orderId': ORDER_ID,
      'side': side,
      'price': Decimal('64999.9'),
      'qty': Decimal('0.5'),
      'cumExecQty': Decimal(filled),
      'orderStatus': status,
    },
  )


@dataclass
class FakeTrade:
  """A `trade` endpoint serving scripted live and history reads, one per call."""

  live: list[list[OpenOrder]] = field(default_factory=list[list[OpenOrder]])
  history: list[list[OpenOrder]] = field(default_factory=list[list[OpenOrder]])
  requests: list[CreateLimitOrderRequest] = field(
    default_factory=list[CreateLimitOrderRequest]
  )
  reads: list[tuple[str, dict[str, Any]]] = field(
    default_factory=list[tuple[str, dict[str, Any]]]
  )

  async def create_order(
    self, request: CreateLimitOrderRequest, **_: Any
  ) -> CreateOrderResult:
    """Record the request and acknowledge it."""
    self.requests.append(request)
    return {'orderId': ORDER_ID, 'orderLinkId': ''}

  async def open_orders(self, category: str, **kwargs: Any) -> OpenOrdersResult:
    """Serve the next live read; the last one repeats."""
    self.reads.append(('live', kwargs))
    rows = self.live.pop(0) if len(self.live) > 1 else (self.live or [[]])[0]
    return cast(OpenOrdersResult, {'category': category, 'list': rows})

  async def order_history(self, category: str, **kwargs: Any) -> OrderHistoryResult:
    """Serve the next history read; the last one repeats."""
    self.reads.append(('history', kwargs))
    rows = self.history.pop(0) if len(self.history) > 1 else (self.history or [[]])[0]
    return cast(OrderHistoryResult, {'category': category, 'list': rows})


@dataclass
class FakeClient:
  """Just enough of `Bybit` for placement and order reads."""

  trade: FakeTrade = field(default_factory=FakeTrade)


def market(
  trade: FakeTrade, category: Literal['spot', 'linear'] = 'linear'
) -> PerpMarket | SpotMarket:
  """A market over `trade`, its catalogue cached with a 0.1 tick."""
  tick = {'priceFilter': {'tickSize': Decimal('0.1')}}
  cache = Cache(
    spot={'BTCUSDT': cast(SpotInstrument, tick)},
    perp={'BTCUSDT': cast(ContractInstrument, tick)},
  )
  cls = SpotMarket if category == 'spot' else PerpMarket
  return cls(client=cast(Bybit, FakeClient(trade)), cache=cache, symbol='BTCUSDT')


@pytest.mark.parametrize(
  ('qty', 'price', 'expected'),
  [
    ('0.5', '65000.07', '65000'),
    ('-0.5', '64999.91', '65000'),
    ('0.5', '65000', '65000'),
    ('-0.5', '64999.9', '64999.9'),
  ],
)
def test_market_is_an_ioc_limit_rounded_protectively(
  qty: str, price: str, expected: str
):
  """Buys round down and sells up, so the order never fills worse than `price`."""
  order: Order = {'type': 'MARKET', 'qty': Decimal(qty), 'price': Decimal(price)}
  request = order_request('linear', 'BTCUSDT', order, tick_size=Decimal('0.1'))
  assert (request['orderType'], request.get('timeInForce'), request['price']) == (
    'Limit',
    'IOC',
    expected,
  )
  assert request['side'] == ('Buy' if Decimal(qty) > 0 else 'Sell')
  assert request['qty'] == '0.5'


def test_market_without_tick_size_refuses():
  """A `MARKET` body cannot be built without the tick to round to."""
  order: Order = {'type': 'MARKET', 'qty': Decimal('1'), 'price': Decimal('1')}
  with pytest.raises(ValueError):
    order_request('linear', 'BTCUSDT', order)


@pytest.mark.parametrize('category', ['spot', 'linear'])
@pytest.mark.parametrize(
  ('kind', 'price', 'sent'),
  [
    ('LIMIT', '1E-7', '0.0000001'),
    ('POST_ONLY', '6.5E+4', '65000'),
    ('MARKET', '6.5E+4', '65000'),
  ],
)
@pytest.mark.parametrize('qty', ['2E+2', '-2E+2'])
async def test_numbers_are_sent_as_plain_digits(
  category: Literal['spot', 'linear'],
  kind: Literal['MARKET', 'LIMIT', 'POST_ONLY'],
  price: str,
  sent: str,
  qty: str,
):
  """The SDK's rounding helpers normalize 200 to `2E+2`, and a small price prints as
  `1E-7`: no order sends an exponent."""
  trade = FakeTrade()
  order: Order = {'type': kind, 'qty': Decimal(qty), 'price': Decimal(price)}
  await market(trade, category).place_order(order)
  [request] = trade.requests
  assert (request['qty'], request['price']) == ('200', sent)


@pytest.mark.parametrize('category', ['spot', 'linear'])
async def test_confirm_returns_the_final_fill(category: Literal['spot', 'linear']):
  """Live reads poll past an active state; a finished order read from history ends it."""
  trade = FakeTrade(
    live=[[row('New')], [row('PartiallyFilled')], []],
    history=[[row('Cancelled')]],
  )
  order: Order = {
    'type': 'MARKET',
    'qty': Decimal('-0.5'),
    'price': Decimal('64999.91'),
  }
  response = await market(trade, category).place_order(
    order, confirm=timedelta(seconds=5)
  )
  assert response.id == ORDER_ID
  assert response.filled_qty == Decimal('0.3')
  assert trade.requests[0]['price'] == '65000'
  assert {k: trade.reads[0][1][k] for k in ('symbol', 'order_id')} == {
    'symbol': 'BTCUSDT',
    'order_id': ORDER_ID,
  }
  assert [kind for kind, _ in trade.reads] == ['live', 'live', 'live', 'history']


async def test_confirm_reads_a_finished_order_still_listed_live():
  """A finished order the live endpoint still lists needs no history read."""
  trade = FakeTrade(live=[[row('Filled', side='Buy', filled='0.5')]])
  order: Order = {'type': 'MARKET', 'qty': Decimal('0.5'), 'price': Decimal('65000')}
  response = await market(trade).place_order(order, confirm=timedelta(seconds=5))
  assert response.filled_qty == Decimal('0.5')
  assert [kind for kind, _ in trade.reads] == ['live']


async def test_confirm_times_out_unknown():
  """An order neither endpoint shows in time is placed with its fill unknown."""
  trade = FakeTrade()
  order: Order = {'type': 'MARKET', 'qty': Decimal('0.5'), 'price': Decimal('65000')}
  response = await market(trade).place_order(order, confirm=timedelta(milliseconds=50))
  assert response.id == ORDER_ID
  assert response.filled_qty is None


async def test_without_confirm_nothing_is_read():
  """Unconfirmed placement only acknowledges, as before."""
  trade = FakeTrade()
  order: Order = {'type': 'LIMIT', 'qty': Decimal('0.5'), 'price': Decimal('65000')}
  response = await market(trade).place_order(order)
  assert (response.id, response.filled_qty, trade.reads) == (ORDER_ID, None, [])


async def test_query_order_maps_signed_quantities():
  """A sell reads back with negative quantities and inactive once finished."""
  trade = FakeTrade(history=[[row('PartiallyFilledCanceled')]])
  state = await market(trade).query_order(ORDER_ID)
  assert state is not None
  assert (state.qty, state.filled_qty, state.active) == (
    Decimal('-0.5'),
    Decimal('-0.3'),
    False,
  )


@pytest.mark.parametrize(
  ('status', 'active'),
  [
    ('New', True),
    ('PartiallyFilled', True),
    ('Untriggered', True),
    ('Triggered', True),
    ('Created', True),
    ('Active', True),
    ('Rejected', False),
    ('PartiallyFilledCanceled', False),
    ('Filled', False),
    ('Cancelled', False),
    ('Deactivated', False),
  ],
)
async def test_only_final_statuses_read_inactive(status: str, active: bool):
  """A status outside Bybit's final ones, unknown ones included, is still working."""
  state = await market(FakeTrade(live=[[row(status)]])).query_order(ORDER_ID)
  assert state is not None and state.active is active
