"""`place_order(..., confirm=...)` on Hyperliquid: a `filled` status answers at once,
a `resting` one is confirmed through `orderStatus`. Answered by stub endpoints: nothing
reaches the network."""

from datetime import timedelta
from decimal import Decimal
from functools import partial
from types import SimpleNamespace
from typing_extensions import Any, cast
from unittest.mock import AsyncMock

import pytest
from typed_hyperliquid import Hyperliquid

from tribulnation.hyperliquid.market import perps_market, spot_market
from tribulnation.hyperliquid.market.impl.mixin import PerpMeta, Shared, SpotMeta
from tribulnation.hyperliquid.market.perps_market import PerpMarket
from tribulnation.hyperliquid.market.spot_market import SpotMarket
from tribulnation.sdk.core import OrderRejected
from tribulnation.sdk.market import Order, Settings
from tribulnation.sdk.market._confirm import wait_final

WAIT = timedelta(seconds=5)
"""A confirmation timeout far above the stubs' answers."""
ADDRESS = '0x' + '1' * 40
SELL_IOC: Order = {'qty': Decimal('-2'), 'price': Decimal('10'), 'type': 'LIMIT'}
GTC: Order = {'qty': Decimal('2'), 'price': Decimal('10'), 'type': 'LIMIT'}
IOC: Settings = {'hyperliquid': {'limit_tif': 'Ioc'}}
SHORT = timedelta(milliseconds=300)
IOC_NO_MATCH = 'Order could not immediately match against any resting orders. asset=3'


@pytest.fixture(autouse=True)
def fast_polls(monkeypatch: pytest.MonkeyPatch):
  """Poll without the production backoff."""
  fast = partial(wait_final, first=timedelta(0), cap=timedelta(milliseconds=10))
  for module in (perps_market, spot_market):
    monkeypatch.setattr(module, 'wait_final', fast)


def placed(*statuses: Any) -> dict[str, Any]:
  """An accepted order action carrying the given per-order statuses."""
  return {
    'status': 'ok',
    'response': {'type': 'order', 'data': {'statuses': list(statuses)}},
  }


def status(
  coin: str, *, status: str, orig: str = '2', remaining: str = '2'
) -> dict[str, Any]:
  """An `orderStatus` answer for order 77 of `coin`."""
  return {
    'status': 'order',
    'order': {
      'order': {
        'coin': coin,
        'side': 'B',
        'limitPx': '10',
        'sz': remaining,
        'oid': 77,
        'timestamp': 1764000000000,
        'triggerCondition': 'N/A',
        'isTrigger': False,
        'triggerPx': '0.0',
        'children': [],
        'isPositionTpsl': False,
        'reduceOnly': False,
        'orderType': 'Limit',
        'origSz': orig,
        'tif': 'Gtc',
        'cloid': None,
      },
      'status': status,
      'statusTimestamp': 1764000000100,
    },
  }


UNKNOWN: dict[str, Any] = {'status': 'unknownOid'}


def client(order: AsyncMock, order_status: AsyncMock) -> Hyperliquid:
  """A client whose `exchange.order` and `info.order_status` are the given stubs."""
  return cast(
    Hyperliquid,
    SimpleNamespace(
      exchange=SimpleNamespace(order=order),
      info=SimpleNamespace(order_status=order_status),
    ),
  )


def perp(order: AsyncMock, order_status: AsyncMock) -> PerpMarket:
  """The SAGA perpetual (asset 3)."""
  asset: dict[str, Any] = {
    'name': 'SAGA',
    'maxLeverage': 10,
    'szDecimals': 1,
    'marginTableId': 10,
  }
  meta = cast(
    PerpMeta, {'asset_idx': 3, 'asset_meta': asset, 'collateral_meta': {'index': 0}}
  )
  shared = Shared(client=client(order, order_status), maybe_address=ADDRESS)
  return PerpMarket(shared=shared, dex=None, meta=meta)


def spot(order: AsyncMock, order_status: AsyncMock) -> SpotMarket:
  """The `@107` spot pair, named as Hyperliquid names it on orders."""
  meta = cast(
    SpotMeta,
    {
      'asset_meta': {'name': '@107', 'tokens': [150, 0], 'index': 107},
      'base_meta': {'name': 'HYPE', 'szDecimals': 2, 'index': 150},
      'quote_meta': {'name': 'USDC', 'szDecimals': 8, 'index': 0},
    },
  )
  shared = Shared(client=client(order, order_status), maybe_address=ADDRESS)
  return SpotMarket(shared=shared, meta=meta)


async def test_filled_ioc_is_final_without_a_query():
  """A partial IOC's `filled` status is its final fill: no `orderStatus` request."""
  order_status = AsyncMock()
  filled: dict[str, Any] = {'filled': {'oid': 77, 'avgPx': '10', 'totalSz': '1.5'}}
  m = perp(AsyncMock(return_value=placed(filled)), order_status)

  response = await m.place_order(SELL_IOC, settings=IOC, confirm=WAIT)
  assert (response.id, response.filled_qty) == ('77', Decimal('1.5'))
  order_status.assert_not_awaited()


async def test_unmatched_ioc_stays_rejected():
  """An IOC that matched nothing is still `OrderRejected` under `confirm`."""
  order_status = AsyncMock()
  m = perp(AsyncMock(return_value=placed({'error': IOC_NO_MATCH})), order_status)

  with pytest.raises(OrderRejected):
    await m.place_order(SELL_IOC, settings=IOC, confirm=WAIT)
  order_status.assert_not_awaited()


async def test_resting_is_polled_until_done():
  """A `resting` reply can still fill: `orderStatus` is read until it is no longer open."""
  order_status = AsyncMock(
    side_effect=[
      UNKNOWN,
      status('SAGA', status='open', remaining='2'),
      status('SAGA', status='canceled', remaining='0.5'),
    ]
  )
  m = perp(AsyncMock(return_value=placed({'resting': {'oid': 77}})), order_status)

  response = await m.place_order(GTC, confirm=WAIT)

  assert response.filled_qty == Decimal('1.5')
  assert order_status.await_count == 3
  order_status.assert_awaited_with(user=ADDRESS, oid=77)


async def test_resting_never_done_gives_no_fill():
  """An order still open at the timeout returns its ID and no fill."""
  order_status = AsyncMock(return_value=status('SAGA', status='open'))
  m = perp(AsyncMock(return_value=placed({'resting': {'oid': 77}})), order_status)

  response = await m.place_order(GTC, confirm=SHORT)

  assert response.filled_qty is None
  assert response.id == '77'


async def test_spot_coin_name_round_trips():
  """A spot order's `orderStatus` names the pair as the market does (`@107`)."""
  order_status = AsyncMock(
    return_value=status('@107', status='filled', orig='2', remaining='0')
  )
  m = spot(AsyncMock(return_value=placed({'resting': {'oid': 77}})), order_status)

  response = await m.place_order(GTC, confirm=WAIT)

  assert response.filled_qty == Decimal('2')


async def test_filled_spot_is_final_without_a_query():
  """Spot shares the placement code: a `filled` status needs no request either."""
  order_status = AsyncMock()
  filled: dict[str, Any] = {'filled': {'oid': 77, 'avgPx': '10', 'totalSz': '2'}}
  m = spot(AsyncMock(return_value=placed(filled)), order_status)

  response = await m.place_order(GTC, confirm=WAIT)

  assert response.filled_qty == Decimal('2')
  order_status.assert_not_awaited()


async def test_without_confirm_returns_plain_response():
  """Without `confirm`, the reply is returned as before."""
  m = perp(AsyncMock(return_value=placed({'resting': {'oid': 77}})), AsyncMock())

  response = await m.place_order(GTC)
  assert response.filled_qty is None
