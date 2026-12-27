"""`place_order(..., confirm=...)`: the fill is known only once all it matched settled."""

import asyncio
from datetime import timedelta
from decimal import Decimal as D

from typing_extensions import Any

import pytest

from tribulnation.edgex.market.exchanges import EdgexPerpExchange
from tribulnation.sdk.core import BadRequest
from tribulnation.sdk.market import Order, OrderResponse

from .conftest import SAMPLES, FakeEdgex, Refused

SELL: Order = {'type': 'MARKET', 'qty': '-0.005', 'price': '46000'}
WAIT = timedelta(seconds=5)
"""Far above the fake's answers."""
SHORT = timedelta(milliseconds=150)
"""Long enough for two reads."""


def row(status: str, **sizes: str) -> dict[str, Any]:
  """The placed order, with its running sizes."""
  order: dict[str, Any] = {
    **SAMPLES['order'],
    'id': '7',
    'side': 'SELL',
    'status': status,
  }
  del order['cumFillSize']
  return {**order, **sizes}


def sizes(filled: str, matched: str, failed: str = '0') -> dict[str, str]:
  """The three running sizes."""
  return {'cumFillSize': filled, 'cumMatchSize': matched, 'cumFailSize': failed}


def reads(edgex: FakeEdgex, rows: list[dict[str, Any] | None]):
  """Accept orders, and answer lookups in turn, the last one repeated."""
  edgex.answers['createOrder'] = lambda body: {'orderId': '7'}

  def lookup(query: dict[str, Any]) -> Any:
    """The next row, or none."""
    row = rows.pop(0) if len(rows) > 1 else rows[0]
    return [] if row is None else [row]

  edgex.answers['getOrderById'] = lookup


async def test_without_confirm_nothing_is_read(
  edgex: FakeEdgex, account: EdgexPerpExchange
):
  """The acceptance is returned as it is."""
  reads(edgex, [None])
  assert (await account.place_order('BTCUSDC', SELL)).filled_qty is None
  assert edgex.asked('getOrderById') == []


async def test_a_final_status_waits_for_what_matched_to_settle(
  edgex: FakeEdgex, account: EdgexPerpExchange
):
  """Unknown, live, then final with matched above filled: only the settled total, unsigned."""
  reads(
    edgex,
    [
      None,
      row('OPEN', **sizes('0', '0')),
      row('CANCELED', **sizes('0.001', '0.003')),
      row('CANCELED', **sizes('0.003', '0.003')),
    ],
  )
  response = await account.place_order('BTCUSDC', SELL, confirm=WAIT)
  assert (response.id, response.filled_qty) == ('7', D('0.003'))
  assert len(edgex.asked('getOrderById')) == 4


@pytest.mark.parametrize(
  ('final', 'filled'),
  [
    (row('FILLED', **sizes('0.005', '0.005')), D('0.005')),
    (row('CANCELED', **sizes('0', '0')), D(0)),
    (row('CANCELED', **sizes('0.002', '0.003', '0.001')), D('0.002')),
  ],
  ids=['filled', 'nothing matched', 'part failed to settle'],
)
async def test_settled_fills(
  edgex: FakeEdgex, account: EdgexPerpExchange, final: dict[str, Any], filled: D
):
  """What failed to settle is not filled."""
  reads(edgex, [final])
  response = await account.place_order('BTCUSDC', SELL, confirm=WAIT)
  assert response.filled_qty == filled


async def test_a_batch_is_confirmed_too(edgex: FakeEdgex, account: EdgexPerpExchange):
  """`place_orders` waits for each fill as `place_order` does."""
  reads(edgex, [row('FILLED', **sizes('0.005', '0.005'))])
  market = await account.market('BTCUSDC')
  [response] = await market.place_orders([SELL], confirm=WAIT)
  assert isinstance(response, OrderResponse)
  assert response.filled_qty == D('0.005')


@pytest.mark.parametrize(
  'never',
  [
    row('OPEN', **sizes('0.005', '0.005')),
    row('FILLED', **sizes('0.001', '0.005')),
    row('FILLED', cumFillSize='0.005', cumMatchSize='0.005'),
    row('FILLED', cumFillSize='0.005', cumFailSize='0'),
    row('CANCELED', cumMatchSize='0', cumFailSize='0'),
    {**row('FILLED', **sizes('0.005', '0.005')), 'contractId': '30000002'},
  ],
  ids=['live', 'unsettled', 'no failed', 'no matched', 'no filled', 'other contract'],
)
async def test_an_unproven_fill_is_unknown(
  edgex: FakeEdgex, account: EdgexPerpExchange, never: dict[str, Any]
):
  """`None`, never a guess of 0; the placed order's id is kept."""
  reads(edgex, [never])
  response = await account.place_order('BTCUSDC', SELL, confirm=SHORT)
  assert (response.id, response.filled_qty) == ('7', None)


async def test_a_cancelled_confirm_keeps_the_placed_order_in_mind(
  edgex: FakeEdgex, account: EdgexPerpExchange
):
  """The caller never got the order's id: a refused repeat of the client id is not
  `OrderRejected`."""
  reads(edgex, [None])
  mine: Order = {**SELL, 'client_order_id': '77'}
  placing = asyncio.create_task(account.place_order('BTCUSDC', mine, confirm=WAIT))

  def cancel(query: dict[str, Any]) -> Any:
    """Cancel the caller while its first read waits for this answer."""
    placing.cancel()
    return []

  edgex.answers['getOrderById'] = cancel
  with pytest.raises(asyncio.CancelledError):
    await placing

  def refuse(body: dict[str, Any]) -> Any:
    """Refuse the repeat, for want of the margin the first order holds."""
    raise Refused('ORDER_AVAILABLE_AMOUNT_NOT_ENOUGH')

  edgex.answers['createOrder'] = refuse
  with pytest.raises(BadRequest):
    await account.place_order('BTCUSDC', mine)
