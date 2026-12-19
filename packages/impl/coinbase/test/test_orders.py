"""`MARKET` is a protected limit IOC, and `confirm` reads the finished order back."""

from typing_extensions import Any, cast
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from typed_coinbase import Coinbase
from typed_coinbase.schemas import Order as PlacedOrder

from tribulnation.coinbase.core.mixin import Shared
from tribulnation.coinbase.market import SpotMarket
from tribulnation.coinbase.market.impl.orders import order_configuration
from tribulnation.sdk.market import Order

TICK = Decimal('0.01')


def placed(status: str, filled: str, *, product_id: str = 'BTC-USD') -> PlacedOrder:
  """An Advanced Trade sell of 2 BTC in `status`, `filled` of it filled."""
  return cast(
    PlacedOrder,
    {
      'order_id': 'o-1',
      'product_id': product_id,
      'side': 'SELL',
      'status': status,
      'completion_percentage': Decimal(filled) * 50,
      'average_filled_price': Decimal('100'),
      'filled_size': Decimal(filled),
    },
  )


def spot_market(reads: list[PlacedOrder | None]) -> tuple[SpotMarket, AsyncMock]:
  """A `BTC-USD` market whose order reads answer `reads` in turn."""
  create = AsyncMock(
    return_value={
      'success': True,
      'success_response': {'order_id': 'o-1', 'client_order_id': 'c-1'},
    }
  )
  get = AsyncMock(
    side_effect=[{} if read is None else {'order': read} for read in reads]
  )
  orders = SimpleNamespace(create=create, historical=SimpleNamespace(get=get))
  client = SimpleNamespace(
    app=SimpleNamespace(
      advanced_trade=SimpleNamespace(http=SimpleNamespace(orders=orders))
    )
  )
  shared = Shared(client=cast(Coinbase, client))
  shared.products['BTC-USD'] = cast(Any, {'quote_increment': TICK})
  market = SpotMarket(shared=shared, product_id='BTC-USD')
  object.__setattr__(market, 'CONFIRM_FIRST_POLL', timedelta(0))
  return market, create


@pytest.mark.parametrize(
  ('qty', 'price', 'limit_price'),
  [(1, '100.019', Decimal('100.01')), (-1, '100.011', Decimal('100.02'))],
)
def test_market_is_an_ioc_limit_rounded_protectively(
  qty: int, price: str, limit_price: Decimal
):
  """Buys round down and sells up, so the bound is never looser than asked."""
  order: Order = {'type': 'MARKET', 'qty': qty, 'price': Decimal(price)}
  config = order_configuration(order, TICK)
  assert config == {
    'sor_limit_ioc': {'base_size': Decimal(1), 'limit_price': limit_price}
  }


@pytest.mark.parametrize(('qty', 'price'), [(1, '87000.004'), (-1, '86999.996')])
def test_market_price_rounded_to_zeros_stays_plain(qty: int, price: str):
  """A rounded price ending in zeros goes out as `87000`, never `8.7E+4`, whatever
  typed-coinbase version serializes it."""
  order: Order = {'type': 'MARKET', 'qty': qty, 'price': Decimal(price)}
  config = order_configuration(order, TICK)
  assert 'sor_limit_ioc' in config
  assert str(config['sor_limit_ioc']['limit_price']) == '87000'


def test_limit_orders_keep_their_price():
  """Only `MARKET` is rounded; `LIMIT` still rests GTC at the price given."""
  order: Order = {'type': 'LIMIT', 'qty': 1, 'price': Decimal('100.019')}
  config = order_configuration(order, TICK)
  assert config == {
    'limit_limit_gtc': {'base_size': Decimal(1), 'limit_price': Decimal('100.019')}
  }


async def test_place_order_sends_market_with_the_price_increment():
  """The product's `price_increment` wins over `quote_increment` as the tick."""
  market, create = spot_market([])
  market.shared.products['BTC-USD'] = cast(
    Any, {'quote_increment': TICK, 'price_increment': Decimal('0.1')}
  )
  order: Order = {'type': 'MARKET', 'qty': -2, 'price': Decimal('100.01')}
  response = await market.place_order(order)
  assert response.filled_qty is None
  assert create.await_args is not None
  assert create.await_args.kwargs['order_configuration'] == {
    'sor_limit_ioc': {'base_size': Decimal(2), 'limit_price': Decimal('100.1')}
  }


async def test_confirm_polls_until_the_order_is_done():
  """Unknown and open reads are not final; the done order's fill is, unsigned."""
  market, _ = spot_market([None, placed('OPEN', '0'), placed('CANCELLED', '1.5')])
  order: Order = {'type': 'MARKET', 'qty': -2, 'price': Decimal('100')}
  response = await market.place_order(order, confirm=timedelta(seconds=5))
  assert response.filled_qty == Decimal('1.5')


async def test_confirm_times_out_to_an_unknown_fill():
  """A queued cancel may still fill, so it is not final, and the fill stays unknown."""
  market, _ = spot_market([placed('CANCEL_QUEUED', '1')] * 100)
  order: Order = {'type': 'MARKET', 'qty': -2, 'price': Decimal('100')}
  response = await market.place_order(order, confirm=timedelta(milliseconds=50))
  assert response.filled_qty is None


async def test_query_order_sees_finished_orders_of_its_product_only():
  """A filled order reads back inactive with its signed fill; another product's is `None`."""
  market, _ = spot_market(
    [placed('FILLED', '2'), placed('FILLED', '2', product_id='ETH-USD')]
  )
  state = await market.query_order('o-1')
  assert state is not None
  assert (state.active, state.filled_qty, state.qty) == (
    False,
    Decimal(-2),
    Decimal(-2),
  )
  assert await market.query_order('o-1') is None


def test_market_confirms_orders():
  """`place_order` takes `confirm` and `query_order` is overridden."""
  assert object.__new__(SpotMarket).confirms_orders()
