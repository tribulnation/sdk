"""`place_order(..., confirm=...)` over Aster's placement and order-query answers."""

from datetime import timedelta
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from typed_aster import BadRequest as ClientBadRequest
from typed_aster.futures.trade.order import Order as PerpQuery
from typed_aster.futures.trade.place_order import PlaceOrder as PerpOrders
from typed_aster.spot.trade.order import Order as SpotQuery
from typed_aster.spot.trade.place_order import PlaceOrder as SpotOrders
from tribulnation.aster import AsterMarket
from tribulnation.aster.market.markets import PerpMarket, SpotMarket
from tribulnation.sdk import OrderRejected
from tribulnation.sdk.market import Order, Settings

WAIT = timedelta(seconds=5)
"""A confirmation timeout far above the stubs' answers."""
IOC_SELL: Order = {'type': 'LIMIT', 'qty': Decimal('-3'), 'price': Decimal('0.75')}
IOC: Settings = {'aster': {'time_in_force': 'IOC'}}
NOT_FOUND = ClientBadRequest(400, {'code': -2013, 'msg': 'Order does not exist'})


def placed(status: str, executed: str) -> dict[str, object]:
  """A placement answer for order 9."""
  return {'orderId': 9, 'status': status, 'executedQty': Decimal(executed)}


def queried(status: str, executed: str) -> dict[str, object]:
  """An order-query row for the sell of 3 placed as order 9."""
  return {
    'orderId': 9,
    'symbol': 'ASTERUSDT',
    'side': 'SELL',
    'status': status,
    'price': Decimal('0.75'),
    'origQty': Decimal('3'),
    'executedQty': Decimal(executed),
  }


def perp(
  monkeypatch: pytest.MonkeyPatch, row: dict[str, object], query: AsyncMock
) -> PerpMarket:
  """A testnet perpetual market whose placement answers `row`, queries `query`."""
  monkeypatch.setattr(PerpOrders, 'place_order', AsyncMock(return_value=row))
  monkeypatch.setattr(PerpQuery, 'order', query)
  shared = AsterMarket.new(public=True, mainnet=False).shared
  return PerpMarket(shared=shared, symbol='ASTERUSDT')


@pytest.mark.parametrize(
  ('status', 'executed'),
  [('FILLED', '3'), ('EXPIRED', '1.5'), ('CANCELED', '2')],
)
async def test_final_result_confirms_without_query(
  status: str, executed: str, monkeypatch: pytest.MonkeyPatch
):
  """A `RESULT` answer in a final status is the order's total fill."""
  query = AsyncMock()
  market = perp(monkeypatch, placed(status, executed), query)

  confirmed = await market.place_order(IOC_SELL, settings=IOC, confirm=WAIT)
  assert confirmed.id == '9'
  assert confirmed.filled_qty == Decimal(executed)
  query.assert_not_awaited()


async def test_new_ack_is_not_read_as_filled(monkeypatch: pytest.MonkeyPatch):
  """A `NEW` answer with `executedQty` 0 is polled until the order is done."""
  query = AsyncMock(side_effect=[queried('NEW', '0'), queried('CANCELED', '0.5')])
  market = perp(monkeypatch, placed('NEW', '0'), query)

  confirmed = await market.place_order(IOC_SELL, settings=IOC, confirm=WAIT)

  assert confirmed.filled_qty == Decimal('0.5')
  assert query.await_count == 2
  assert query.await_args is not None
  assert query.await_args.args[0] == {'symbol': 'ASTERUSDT', 'orderId': 9}


async def test_partial_answer_is_polled(monkeypatch: pytest.MonkeyPatch):
  """`PARTIALLY_FILLED` reports what filled so far, not the final fill."""
  query = AsyncMock(side_effect=[queried('FILLED', '3')])
  market = perp(monkeypatch, placed('PARTIALLY_FILLED', '1'), query)

  confirmed = await market.place_order(IOC_SELL, settings=IOC, confirm=WAIT)

  assert confirmed.filled_qty == Decimal('3')


async def test_dead_on_arrival_still_rejects(monkeypatch: pytest.MonkeyPatch):
  """An IOC that ended `EXPIRED` with nothing filled raises `OrderRejected`."""
  query = AsyncMock()
  market = perp(monkeypatch, placed('EXPIRED', '0'), query)

  with pytest.raises(OrderRejected):
    await market.place_order(IOC_SELL, settings=IOC, confirm=WAIT)
  query.assert_not_awaited()


async def test_never_final_gives_no_fill(monkeypatch: pytest.MonkeyPatch):
  """An order still `NEW` at the timeout returns its ID and no fill."""
  query = AsyncMock(return_value=queried('NEW', '0'))
  row = placed('NEW', '0')
  market = perp(monkeypatch, row, query)

  response = await market.place_order(
    IOC_SELL, settings=IOC, confirm=timedelta(milliseconds=200)
  )

  assert response.filled_qty is None
  assert response.id == '9'
  assert response.details == row


async def test_spot_polls_past_not_found(monkeypatch: pytest.MonkeyPatch):
  """Spot answers before matching; an order the query does not know yet is polled on."""
  monkeypatch.setattr(
    SpotOrders, 'place_order', AsyncMock(return_value=placed('NEW', '0'))
  )
  query = AsyncMock(side_effect=[NOT_FOUND, queried('FILLED', '3')])
  monkeypatch.setattr(SpotQuery, 'order', query)
  shared = AsterMarket.new(public=True, mainnet=False).shared
  market = SpotMarket(shared=shared, symbol='ASTERUSDT')

  confirmed = await market.place_order(
    {'type': 'MARKET', 'qty': Decimal('-3'), 'price': Decimal('0.75')}, confirm=WAIT
  )

  assert confirmed.filled_qty == Decimal('3')
  assert query.await_count == 2


async def test_without_confirm_keeps_plain_placement(
  monkeypatch: pytest.MonkeyPatch,
):
  """Without `confirm`, a `NEW` answer is returned as before, with no query."""
  query = AsyncMock()
  market = perp(monkeypatch, placed('NEW', '0'), query)

  response = await market.place_order(IOC_SELL, settings=IOC)
  assert response.filled_qty == Decimal('0')
  query.assert_not_awaited()
