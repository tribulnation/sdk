"""`place_order(..., confirm=...)` over margin.trade's order statuses, without network
calls."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from typed_margin_trade.exchange.order import Order as OrderEndpoint
from typed_margin_trade.info.order_status import OrderStatus
from typed_margin_trade.schemas import FilledOrder, PerpUniverseItem
from tribulnation.margin_trade import MarginTradeMarket
from tribulnation.margin_trade.market.markets import PerpMarket
from tribulnation.sdk.core import OrderRejected
from tribulnation.sdk.market import Order, Settings

WAIT = timedelta(seconds=5)
"""A confirmation timeout far above the stubs' answers."""
BTC: PerpUniverseItem = {
  'name': 'BTC',
  'szDecimals': 5,
  'maxLeverage': 20,
  'takerFee': Decimal('0.0001'),
  'makerFee': Decimal('0.0002'),
  'category': 'Crypto',
  'index': 0,
}
ADDRESS = '0x' + '1' * 40
IOC: Settings = {'margin-trade': {'limit_tif': 'Ioc'}}
SELL: Order = {'type': 'LIMIT', 'qty': Decimal('-0.001'), 'price': Decimal('84000')}
NOT_FOUND = {'status': 'not found'}


def found(status: str, *, sz: str) -> dict[str, object]:
  """`orderStatus` for the 0.001 BTC sell placed as order 9, `sz` of it left."""
  return {
    'status': 'order',
    'order': {
      'order': {
        'coin': 'BTC',
        'side': 'A',
        'limitPx': Decimal('84000'),
        'sz': Decimal(sz),
        'oid': 9,
        'timestamp': datetime(2026, 10, 21, tzinfo=timezone.utc),
        'origSz': Decimal('0.001'),
        'orderType': 'Limit',
        'reduceOnly': False,
        'isTrigger': False,
        'isPositionTpsl': False,
        'triggerCondition': 'N/A',
        'triggerPx': None,
      },
      'status': status,
      'statusTimestamp': datetime(2026, 10, 21, tzinfo=timezone.utc),
    },
  }


def market(
  monkeypatch: pytest.MonkeyPatch, status: dict[str, object], query: AsyncMock
) -> PerpMarket:
  """A testnet BTC perpetual reading `ADDRESS`, whose order answers `status`."""
  place = AsyncMock(return_value={'statuses': [status]})
  monkeypatch.setattr(OrderEndpoint, 'order', place)
  monkeypatch.setattr(OrderStatus, 'order_status', query)
  shared = MarginTradeMarket.new(mainnet=False, address=ADDRESS).shared
  return PerpMarket(shared=shared, meta=BTC)


async def test_filled_ioc_confirms_from_the_reply(monkeypatch: pytest.MonkeyPatch):
  """An `Ioc`'s `filled` status is final: its `totalSz` with no `orderStatus` read."""
  filled: FilledOrder = {
    'oid': 9,
    'totalSz': Decimal('0.0006'),
    'origSz': Decimal('0.001'),
    'avgPx': Decimal('84010'),
  }
  query = AsyncMock()
  m = market(monkeypatch, {'filled': filled}, query)

  confirmed = await m.place_order(SELL, settings=IOC, confirm=WAIT)
  assert confirmed.id == '9' and confirmed.filled_qty == Decimal('0.0006')
  query.assert_not_awaited()


async def test_unmatched_ioc_still_rejects(monkeypatch: pytest.MonkeyPatch):
  """An `Ioc` that matched nothing answers an error status: `OrderRejected`."""
  query = AsyncMock()
  error: dict[str, object] = {
    'error': 'Order could not immediately match against any resting orders.'
  }
  m = market(monkeypatch, error, query)

  with pytest.raises(OrderRejected):
    await m.place_order(SELL, settings=IOC, confirm=WAIT)
  query.assert_not_awaited()


async def test_resting_order_is_polled_until_done(monkeypatch: pytest.MonkeyPatch):
  """A `resting` order is polled past `orderStatus`'s lag (`not found`, then the
  stale `open`) until it reads done; its fill comes back unsigned."""
  query = AsyncMock(
    side_effect=[
      NOT_FOUND,
      found('open', sz='0.001'),
      found('canceled', sz='0.0004'),
    ]
  )
  m = market(monkeypatch, {'resting': {'oid': 9}}, query)

  confirmed = await m.place_order(SELL, confirm=WAIT)

  assert confirmed.filled_qty == Decimal('0.0006')
  assert query.await_count == 3


async def test_resting_order_waits_out_the_timeout(monkeypatch: pytest.MonkeyPatch):
  """An order still `open` at the timeout returns its ID and no fill."""
  query = AsyncMock(return_value=found('open', sz='0.001'))
  m = market(monkeypatch, {'resting': {'oid': 9}}, query)

  response = await m.place_order(SELL, confirm=timedelta(milliseconds=200))

  assert response.filled_qty is None
  assert response.id == '9'
  assert response.details == {'resting': {'oid': 9}}
