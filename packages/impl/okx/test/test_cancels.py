"""Cancelling, and the timer that cancels."""

from datetime import timedelta
from decimal import Decimal

import pytest
from typing_extensions import Any
from typed_core import exceptions as typed
from typed_okx import OKX
from tribulnation.sdk.core import (
  ApiError,
  BadRequest,
  Context,
  NetworkError,
  OrderNotFound,
  ValidationError,
)
from tribulnation.sdk.market import SpotMarket

from .trading_fakes import Trading, codes, refused_whole

GONE = ['51400', '51401', '51402', '51603']
UNSURE = ['51410', '51412', '51509', '50013', '51000']


async def test_cancelling_one(spot: SpotMarket, trading: Trading):
  """OKX's answer is given back; an order that is gone is `OrderNotFound`."""
  result: Any = await spot.cancel_order('7')
  assert result['ordId'] == '7'
  assert trading.canceled == [[{'instId': 'BTC-USDC', 'ordId': '7'}]]
  for code in GONE:
    trading.replies = [codes(code)]
    with pytest.raises(OrderNotFound):
      await spot.cancel_order('7')
  for code in UNSURE:
    trading.replies = [codes(code)]
    with pytest.raises(Exception) as caught:
      await spot.cancel_order('7')
    assert not isinstance(caught.value, OrderNotFound)


async def test_a_cancel_can_be_retried(spot: SpotMarket, trading: Trading):
  """Unlike an order, it does the same twice."""
  trading.replies = [typed.NetworkError('lost', sent=True)]
  with Context().retried(NetworkError, max_retries=1, base_delay=0).use():
    await spot.cancel_order('7')
  assert len(trading.canceled) == 2


async def test_cancelling_several(spot: SpotMarket, trading: Trading):
  """20 per request, each with its answer or its error."""
  trading.replies = [codes(*['0'] * 18, '51400', '51410'), refused_whole('50004')]
  results = await spot.cancel_orders([str(i) for i in range(21)])
  assert [len(request) for request in trading.canceled] == [20, 1]
  assert not any(isinstance(r, Exception) for r in results[:18])
  assert isinstance(results[18], OrderNotFound)
  assert [type(r) for r in results[19:]] == [ApiError, ApiError]
  assert await spot.cancel_orders([]) == []


async def test_answers_of_other_orders(spot: SpotMarket, trading: Trading):
  """They are not taken for those of the orders asked."""
  trading.replies = [lambda sent: codes('0', '0')(sent[::-1])]
  results = await spot.cancel_orders(['1', '2'])
  assert [type(r) for r in results] == [ValidationError, ValidationError]


async def test_cancelling_what_is_open(
  client: OKX, monkeypatch: pytest.MonkeyPatch, spot: SpotMarket, trading: Trading
):
  """An order that ended meanwhile is no failure; one that may be open is."""
  ids: list[str] = []

  async def orders_pending(*args: Any, **kwargs: Any) -> list[Any]:
    """Resting buys."""
    assert kwargs['inst_id'] == 'BTC-USDC'
    return [
      {
        'ordId': id,
        'px': Decimal(1),
        'sz': Decimal(1),
        'accFillSz': Decimal(0),
        'side': 'buy',
        'state': 'live',
        'tgtCcy': '',
      }
      for id in ids
    ]

  monkeypatch.setattr(client.trade, 'orders_pending', orders_pending)
  assert await spot.cancel_open_orders() == []
  assert trading.canceled == []
  ids[:] = ['1', '2']
  trading.replies = [codes('0', '51400')]
  assert len(await spot.cancel_open_orders()) == 1
  trading.replies = [codes('51410', '0')]
  with pytest.raises(ApiError):
    await spot.cancel_open_orders()


async def test_the_timer(
  client: OKX, monkeypatch: pytest.MonkeyPatch, spot: SpotMarket
):
  """10 to 120 whole seconds for the whole account, or 0 to stop it."""
  sent: list[Decimal] = []

  async def cancel_all_after(seconds: Decimal) -> list[Any]:
    """Records the time."""
    sent.append(seconds)
    return [{}]

  monkeypatch.setattr(client.trade, 'cancel_all_after', cancel_all_after)
  for seconds in (0, 10, 120):
    timer = await spot.cancel_all_after(timedelta(seconds=seconds))
    assert timer.scope == 'account'
  assert sent == [0, 10, 120]
  for seconds in (9, 121, 10.5, -1):
    with pytest.raises(BadRequest):
      await spot.cancel_all_after(timedelta(seconds=seconds))
  assert len(sent) == 3
