"""An order's size, read from answers of the shape Bit2Me sends, through the real client.
Nothing reaches the network."""

from datetime import timedelta
from decimal import Decimal
from typing_extensions import Any, cast

import httpx
import pytest
from typed_bit2me import Bit2Me
from typed_bit2me.v1.trading.markets import Entry as MarketInfo
from typed_core.http import HttpClient

from tribulnation.bit2me.market.impl.mixin import Shared
from tribulnation.bit2me.market.spot_market import SpotMarket
from tribulnation.sdk.core import ValidationError
from tribulnation.sdk.market import Order

ID = '00000000-0000-4000-8000-000000000001'
INFO = cast(MarketInfo, {'symbol': 'ETH/EUR', 'tickSize': 0.01, 'amountPrecision': 8})
SELL: Order = {'type': 'MARKET', 'qty': Decimal('-0.003'), 'price': Decimal('2000')}


def order_answer(**changes: object) -> dict[str, Any]:
  """An open sell of 0.003 ETH, a third of it filled, with every field Bit2Me sends."""
  return {
    'id': ID,
    'userId': '00000000-0000-4000-8000-000000000002',
    'side': 'sell',
    'symbol': 'ETH/EUR',
    'status': 'open',
    'orderType': 'limit',
    'createdAt': '2026-05-21T10:55:25.726Z',
    'updatedAt': '2026-05-21T10:55:25.726Z',
    'clientOrderId': None,
    'cancelReason': None,
    'postOnly': None,
    'timeInForce': 'GTC',
    'feeCurrency': None,
    'price': 5462.13,
    'orderAmount': 0.003,
    'filledAmount': 0.001,
    'cost': 5.46213,
    'stopPrice': 0,
    'feeAmount': 0,
    **changes,
  }


def market(row: dict[str, Any]) -> SpotMarket:
  """ETH/EUR on a venue whose one order is `row`."""

  def answer(request: httpx.Request) -> httpx.Response:
    """The order alone, or in the list of them."""
    listed = request.method == 'GET' and request.url.path.endswith('/trading/order')
    return httpx.Response(200, json=[row] if listed else row)

  http = HttpClient()
  http._client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
  client = Bit2Me.new('fake-key', 'fake-secret', http=http)
  return SpotMarket(shared=Shared(client=client), meta={'info': INFO})


async def test_open_orders_have_their_size():
  """Bit2Me sends it as `orderAmount`. A sell's is negative."""
  async with market(order_answer()) as eth:
    [order] = await eth.open_orders()
  assert (order.qty, order.filled_qty) == (Decimal('-0.003'), Decimal('-0.001'))


async def test_one_order_has_its_size():
  """The same for an order read by its ID."""
  async with market(order_answer(side='buy')) as eth:
    order = await eth.query_order(ID)
  assert order is not None
  assert (order.qty, order.filled_qty) == (Decimal('0.003'), Decimal('0.001'))


async def test_a_filled_reply_without_its_fill_filled_whole():
  """The size it was placed with."""
  row = order_answer(status='filled')
  del row['filledAmount']
  async with market(row) as eth:
    response = await eth.place_order(SELL, confirm=timedelta(seconds=5))
  assert response.filled_qty == Decimal('0.003')


async def test_a_missing_size_is_an_error():
  """Never an order of size zero."""
  row = order_answer()
  del row['orderAmount']
  async with market(row) as eth:
    with pytest.raises(ValidationError, match='orderAmount'):
      await eth.open_orders()
    with pytest.raises(ValidationError, match='orderAmount'):
      await eth.query_order(ID)


async def test_a_reply_without_a_size_is_still_placed():
  """The order is live, so placing it does not raise: its fill is unknown."""
  row = order_answer(status='filled')
  del row['orderAmount'], row['filledAmount']
  async with market(row) as eth:
    response = await eth.place_order(SELL)
  assert (response.id, response.filled_qty) == (ID, None)
