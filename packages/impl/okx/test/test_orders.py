"""An order's validation and the request it becomes."""

from decimal import Decimal

import pytest
from typing_extensions import Any
from tribulnation.sdk.market import Market, Order, PerpMarket, SpotMarket

from .conftest import Instruments
from .trading_fakes import Trading


async def sent(market: Market, trading: Trading, **order: Any) -> dict[str, Any]:
  """The one request that placing the order sends."""
  trading.placed.clear()
  request: Any = {'type': 'LIMIT', 'qty': 1, 'price': 50000, **order}
  await market.place_order(request)
  [[native]] = trading.placed
  return native


async def test_a_spot_order(spot: SpotMarket, trading: Trading):
  """In base units, from cash; the price is not improved and the ID is unchanged."""
  request = await sent(spot, trading, qty=-0.1, price=50000.1, client_order_id='Mine1')
  assert request == {
    'instId': 'BTC-USDC',
    'tdMode': 'cash',
    'side': 'sell',
    'ordType': 'limit',
    'sz': Decimal('0.1'),
    'px': Decimal('50000.1'),
    'clOrdId': 'Mine1',
  }


async def test_contracts(swap: PerpMarket, xperp: PerpMarket, trading: Trading):
  """The size is counted in contracts of 0.01 and of 0.0001 BTC, in cross margin."""
  request = await sent(swap, trading, qty='0.0123')
  assert (request['sz'], request['side'], request['tdMode']) == (
    Decimal('1.23'),
    'buy',
    'cross',
  )
  assert 'posSide' not in request
  request = await sent(xperp, trading, qty='-0.0123')
  assert (request['sz'], request['side']) == (Decimal('123'), 'sell')


@pytest.mark.parametrize(
  ('type', 'native'),
  [('LIMIT', 'limit'), ('POST_ONLY', 'post_only'), ('MARKET', 'ioc')],
)
async def test_types(spot: SpotMarket, trading: Trading, type: str, native: str):
  """Only `MARKET` lets OKX move the price to its own limit."""
  request = await sent(spot, trading, type=type)
  assert request['ordType'] == native
  assert request.get('pxAmendType') == ('1' if type == 'MARKET' else None)


async def test_market_price_moves_to_the_safe_side(
  spot: SpotMarket, trading: Trading, instruments: Instruments
):
  """A buy never pays more and a sell never takes less, on the tick as it is now."""
  buy: Any = {'type': 'MARKET', 'qty': 1, 'price': '50000.19'}
  assert (await sent(spot, trading, **buy))['px'] == Decimal('50000.1')
  assert (await sent(spot, trading, **{**buy, 'qty': -1}))['px'] == Decimal('50000.2')
  for row in instruments.rows:
    row['tickSz'] = Decimal('5')
  await spot.rules(refetch=True)
  assert (await sent(spot, trading, **buy))['px'] == Decimal('50000')
  assert (await sent(spot, trading, **{**buy, 'qty': -1}))['px'] == Decimal('50005')


@pytest.mark.parametrize(
  'order',
  [
    {'qty': '0.00015'},
    {'qty': 0},
    {'qty': 'NaN'},
    {'qty': 'Infinity'},
    {'qty': '0.00005'},
    {'qty': '10.0001'},
    {'price': '50000.05'},
    {'price': 0},
    {'price': -1},
    {'price': 'NaN'},
    {'price': 'Infinity'},
    {'type': 'MARKET', 'price': '0.05'},
    {'type': 'MARKET', 'qty': '0.00015'},
  ],
)
async def test_invalid_orders_are_not_sent(
  swap: PerpMarket, trading: Trading, order: Any
):
  """Off the step, out of bounds or without a price: never rounded into another order."""
  with pytest.raises(ValueError):
    await sent(swap, trading, **{'qty': '0.01', **order})
  assert trading.placed == []


async def test_the_bounds_themselves(swap: PerpMarket, trading: Trading):
  """0.01 to 1000 contracts."""
  assert (await sent(swap, trading, qty='0.0001'))['sz'] == Decimal('0.01')
  assert (await sent(swap, trading, qty='-10'))['sz'] == Decimal('1000')


async def test_the_fill_is_unknown_until_confirmed(spot: SpotMarket, trading: Trading):
  """OKX answers with an ID, which says nothing about fills."""
  order: Order = {'type': 'LIMIT', 'qty': 1, 'price': 50000, 'client_order_id': 'a'}
  response = await spot.place_order(order)
  assert (response.id, response.filled_qty) == ('id-a', None)
  assert len(spot.random_client_order_id() or '') == 32
