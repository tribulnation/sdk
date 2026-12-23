"""The account's fills."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from typing_extensions import Any

import pytest

from tribulnation.sdk.core import ApiError
from tribulnation.sdk.market import ExchangeTrade

from .conftest import Clock, Fake

MILLISECOND = timedelta(milliseconds=1)
NOW = datetime.now(timezone.utc).replace(microsecond=0)
START = NOW - timedelta(days=1)


def fill(id: int, time: datetime, **overrides: Any) -> dict[str, Any]:
  """A maker buy that paid its fee in the base asset."""
  row: dict[str, Any] = {
    'symbol': 'BTC-USDT',
    'id': id,
    'orderId': 5,
    'price': Decimal(100),
    'qty': Decimal(2),
    'commission': Decimal('-0.002'),
    'commissionAsset': 'BTC',
    'time': time,
    'isBuyer': True,
    'isMaker': True,
  }
  return row | overrides


def serve(fake: Fake, rows: list[dict[str, Any]]):
  """Answer `fills` with the rows in range, at most 500, as BingX may."""

  async def fills(symbol: str | None, **request: Any) -> dict[str, Any]:
    """The first 500 rows of the inclusive range."""
    lower, upper = request['start_time'], request['end_time']
    return {'fills': [r for r in rows if lower <= r['time'] <= upper][:500]}

  fake.trade.fills.side_effect = fills


async def test_a_fill(fake: Fake):
  """Sells are negative, a paid fee is positive, and both bounds are always sent."""
  rows = [fill(1, START), fill(2, NOW, isBuyer=False, isMaker=False)]
  serve(fake, rows)
  buy, sell = await fake.btc.trades_history(START, NOW)
  assert (buy.id, buy.order_id, buy.client_order_id) == ('1', '5', None)
  assert (buy.price, buy.qty, buy.maker, buy.time) == (100, 2, True, START)
  assert buy.fee is not None
  assert (buy.fee.amount, buy.fee.asset) == (Decimal('0.002'), 'BTC')
  assert (sell.qty, sell.maker) == (-2, False)
  fake.trade.fills.assert_awaited_once_with(
    'BTC-USDT', start_time=START, end_time=NOW, limit=1000
  )


async def test_every_market_at_once(fake: Fake):
  """Exchange-wide rows name their market."""
  serve(fake, [fill(1, START), fill(2, NOW, symbol='ETH-USDT')])
  trades = await fake.exchange.trades_history(None, START, NOW)
  assert all(isinstance(trade, ExchangeTrade) for trade in trades)
  assert [trade.market_id for trade in trades] == ['BTC-USDT', 'ETH-USDT']
  assert fake.trade.fills.await_args.args == (None,)


async def test_a_reply_that_may_be_cut_is_read_in_halves(fake: Fake, clock: Clock):
  """No fill is lost or repeated, they stay in order, and at most 5 reads go out a
  second."""
  rows = [fill(i, START + i * MILLISECOND) for i in range(1700)]
  serve(fake, rows)
  end = START + 1699 * MILLISECOND
  trades = await fake.btc.trades_history(START, end)
  assert [trade.id for trade in trades] == [str(i) for i in range(1700)]
  assert fake.trade.fills.await_count == 7
  assert clock.now >= 6 * 0.2 - 1e-9


async def test_a_full_millisecond_raises(fake: Fake, clock: Clock):
  """It cannot be split, so some fills would be missing."""
  serve(fake, [fill(i, START) for i in range(500)])
  with pytest.raises(ApiError, match='more fills'):
    await fake.btc.trades_history(START, START + 3 * MILLISECOND)


async def test_bounds_finer_than_a_millisecond(fake: Fake):
  """BingX counts milliseconds, so the bounds are applied again here."""
  serve(fake, [fill(1, START), fill(2, START + MILLISECOND)])
  start = START + timedelta(microseconds=500)
  trades = await fake.btc.trades_history(start, NOW)
  assert [trade.id for trade in trades] == ['2']


async def test_the_last_7_days_in_full(fake: Fake):
  """A start computed just before the call is not too old."""
  start = datetime.now(timezone.utc) - timedelta(days=7)
  assert await fake.btc.trades_history(start, NOW) == []
  assert fake.trade.fills.await_args.kwargs['start_time'] >= start - MILLISECOND


async def test_older_fills_raise(fake: Fake):
  """BingX has 7 days, so a longer history would be cut without a sign."""
  with pytest.raises(ValueError, match='7 days'):
    await fake.btc.trades_history(NOW - timedelta(days=8), NOW)
  fake.trade.fills.assert_not_awaited()
