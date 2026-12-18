"""Spot `MARKET` orders are price-protected IOC limits, and placement can confirm."""

from datetime import timedelta
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from typing_extensions import Any, cast
from typed_core import exceptions
from typed_mexc.spot.http.market.exchange_info import SymbolInfo

from tribulnation.mexc import MexcMarket
from tribulnation.mexc.market.spot_market import SpotMarket
from tribulnation.sdk.core import BadRequest
from tribulnation.sdk.market import Order


def market(venue: MexcMarket) -> SpotMarket:
  """A `BTCUSDT` spot market with a 0.01 tick, built without discovery calls."""
  return SpotMarket(
    shared=venue.shared,
    meta={
      'info': cast(
        SymbolInfo,
        {
          'symbol': 'BTCUSDT',
          'baseAsset': 'BTC',
          'quoteAsset': 'USDT',
          'quotePrecision': 2,
          'baseSizePrecision': '0.00001',
          'makerCommission': Decimal(0),
          'takerCommission': Decimal('0.0005'),
          'isSpotTradingAllowed': True,
        },
      )
    },
  )


def status(status: str, executed: str) -> dict[str, Any]:
  """An `account.order` row of a 0.5 BTC buy at 100.01."""
  return {
    'orderId': 'o-1',
    'side': 'BUY',
    'price': Decimal('100.01'),
    'origQty': Decimal('0.5'),
    'executedQty': Decimal(executed),
    'status': status,
  }


PLACED: dict[str, Any] = {'symbol': 'BTCUSDT', 'orderId': 'o-1', 'orderListId': -1}


@pytest.mark.parametrize(
  ('qty', 'price', 'side', 'sent'),
  [
    ('0.5', '100.019', 'BUY', Decimal('100.01')),
    ('-0.5', '100.011', 'SELL', Decimal('100.02')),
    ('0.5', '100.01', 'BUY', Decimal('100.01')),
  ],
)
async def test_market_is_an_ioc_limit_rounded_protectively(
  monkeypatch: pytest.MonkeyPatch, qty: str, price: str, side: str, sent: Decimal
):
  """`MARKET` sends `IMMEDIATE_OR_CANCEL` at its price: buys round down, sells up."""
  async with MexcMarket.public() as venue:
    place = AsyncMock(return_value=PLACED)
    monkeypatch.setattr(venue.client.spot.http.trade, 'place_order', place)
    order = cast(Order, {'type': 'MARKET', 'qty': qty, 'price': price})
    response = await market(venue).place_order(order)
  request = place.call_args.args[0]
  assert request['type'] == 'IMMEDIATE_OR_CANCEL'
  assert (request['side'], request['price']) == (side, sent)
  assert request['quantity'] == Decimal('0.5')
  assert (response.id, response.filled_qty) == ('o-1', None)


async def test_confirm_polls_until_the_order_is_done(monkeypatch: pytest.MonkeyPatch):
  """Unknown, then active, then partially cancelled: the final fill, unsigned."""
  async with MexcMarket.public() as venue:
    monkeypatch.setattr(
      venue.client.spot.http.trade, 'place_order', AsyncMock(return_value=PLACED)
    )
    reads = AsyncMock(
      side_effect=[
        exceptions.BadRequest(400, {'code': -2013, 'msg': 'Order does not exist.'}),
        status('PARTIALLY_FILLED', '0.2'),
        status('PARTIALLY_CANCELED', '0.3'),
      ]
    )
    monkeypatch.setattr(venue.client.spot.http.account, 'order', reads)
    spot = market(venue)
    order = cast(Order, {'type': 'MARKET', 'qty': '0.5', 'price': '100.01'})
    response = await spot.place_order(order, confirm=timedelta(seconds=5))
  assert spot.confirms_orders()
  assert response.filled_qty == Decimal('0.3')
  assert reads.await_count == 3


async def test_confirm_reads_an_unmatched_ioc_as_zero(monkeypatch: pytest.MonkeyPatch):
  """An IOC that matched nothing reads `CANCELED` with `executedQty` 0: confirms 0."""
  async with MexcMarket.public() as venue:
    monkeypatch.setattr(
      venue.client.spot.http.trade, 'place_order', AsyncMock(return_value=PLACED)
    )
    monkeypatch.setattr(
      venue.client.spot.http.account,
      'order',
      AsyncMock(return_value=status('CANCELED', '0')),
    )
    order = cast(Order, {'type': 'MARKET', 'qty': '0.5', 'price': '100.01'})
    response = await market(venue).place_order(order, confirm=timedelta(seconds=5))
  assert response.filled_qty == Decimal(0)


async def test_confirm_ends_unknown_while_the_order_is_not_found(
  monkeypatch: pytest.MonkeyPatch,
):
  """Not found until the deadline is not a fill of 0: `filled_qty` stays `None`."""
  monkeypatch.setattr(SpotMarket, 'CONFIRM_FIRST_POLL', timedelta(0))
  monkeypatch.setattr(SpotMarket, 'CONFIRM_MAX_POLL', timedelta(milliseconds=10))
  async with MexcMarket.public() as venue:
    monkeypatch.setattr(
      venue.client.spot.http.trade, 'place_order', AsyncMock(return_value=PLACED)
    )
    error = exceptions.BadRequest(400, {'code': -2013, 'msg': 'Order does not exist.'})
    reads = AsyncMock(side_effect=error)
    monkeypatch.setattr(venue.client.spot.http.account, 'order', reads)
    order = cast(Order, {'type': 'MARKET', 'qty': '0.5', 'price': '100.01'})
    response = await market(venue).place_order(
      order, confirm=timedelta(milliseconds=50)
    )
  assert response.filled_qty is None
  assert reads.await_count >= 2


@pytest.mark.parametrize(
  'error',
  [
    exceptions.BadRequest(400, {'code': -2013, 'msg': 'Order does not exist.'}),
    exceptions.ApiError(
      -2011, 'Unknown order sent', {'code': -2011, 'msg': 'Unknown order sent'}
    ),
  ],
)
async def test_query_order_returns_none_for_unknown_orders(
  monkeypatch: pytest.MonkeyPatch, error: Exception
):
  """MEXC's not-found answers read as `None`, under a 4xx or a success status."""
  async with MexcMarket.public() as venue:
    monkeypatch.setattr(
      venue.client.spot.http.account, 'order', AsyncMock(side_effect=error)
    )
    assert await market(venue).query_order('o-1') is None


async def test_query_order_raises_other_errors(monkeypatch: pytest.MonkeyPatch):
  """Any other error still raises, as the SDK's `BadRequest`."""
  async with MexcMarket.public() as venue:
    error = exceptions.BadRequest(400, {'code': 700004, 'msg': 'Param missing'})
    monkeypatch.setattr(
      venue.client.spot.http.account, 'order', AsyncMock(side_effect=error)
    )
    with pytest.raises(BadRequest):
      await market(venue).query_order('o-1')
