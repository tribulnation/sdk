"""Tests for exporting SDK orders to dYdX order parameters."""

from decimal import Decimal
from types import SimpleNamespace
from typing_extensions import cast
from unittest.mock import AsyncMock

import pytest

from typed_dydx.indexer.schemas import PerpetualMarket
from typed_dydx.node.orders.types import Flags, TimeInForce

from tribulnation.dydx.market.impl.mixin import MarketMixin
from tribulnation.dydx.market.impl.order_params import export_order
from tribulnation.dydx.market.impl.orders import place_order
from tribulnation.sdk.market import Order

MARKET = cast(PerpetualMarket, {'tickSize': '0.5'})


def test_dydx_market_orders_default_to_short_term_ioc():
  order = export_order(
    {'type': 'MARKET', 'qty': Decimal('1'), 'price': Decimal('100')}, {}, MARKET
  )

  assert 'time_in_force' in order
  assert order['time_in_force'] == 'IMMEDIATE_OR_CANCEL'
  assert order['flags'] == 'SHORT_TERM'


@pytest.mark.parametrize('tif', ['GOOD_TIL_TIME', 'POST_ONLY', 'FILL_OR_KILL'])
def test_dydx_market_refuses_a_tif_other_than_ioc(tif: TimeInForce):
  with pytest.raises(ValueError, match='MARKET'):
    export_order(
      {'type': 'MARKET', 'qty': Decimal('1'), 'price': Decimal('100')},
      {'tif': tif},
      MARKET,
    )


@pytest.mark.parametrize('flags', ['LONG_TERM', 'CONDITIONAL'])
def test_dydx_market_refuses_stateful_flags(flags: Flags):
  with pytest.raises(ValueError, match='MARKET'):
    export_order(
      {'type': 'MARKET', 'qty': Decimal('1'), 'price': Decimal('100')},
      {'flags': flags},
      MARKET,
    )


@pytest.mark.parametrize(
  ('qty', 'price'), [(Decimal('1'), Decimal('100')), (Decimal('-1'), Decimal('100.5'))]
)
def test_dydx_market_price_rounds_to_never_fill_worse(qty: Decimal, price: Decimal):
  """A buy's bound rounds down to the tick, a sell's up."""
  order = export_order(
    {'type': 'MARKET', 'qty': qty, 'price': Decimal('100.3')}, {}, MARKET
  )

  assert order['price'] == price


def test_dydx_limit_orders_keep_good_til_time_default():
  order = export_order(
    {'type': 'LIMIT', 'qty': Decimal('1'), 'price': Decimal('100')}, {}, MARKET
  )

  assert 'time_in_force' in order
  assert order['time_in_force'] == 'GOOD_TIL_TIME'


async def test_dydx_place_order_refuses_a_resting_market_before_sending():
  place = AsyncMock()
  market = cast(
    MarketMixin,
    SimpleNamespace(
      client=SimpleNamespace(node=SimpleNamespace(place_order=place)),
      perpetual_market=MARKET,
      subaccount=0,
    ),
  )
  order: Order = {'type': 'MARKET', 'qty': Decimal('1'), 'price': Decimal('100')}

  with pytest.raises(ValueError, match='MARKET'):
    await place_order(market, order, settings={'dydx': {'tif': 'GOOD_TIL_TIME'}})
  place.assert_not_awaited()
