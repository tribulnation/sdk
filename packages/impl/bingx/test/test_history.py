"""The account's fills and funding payments."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from typing_extensions import Any

import pytest

from tribulnation.sdk.core import ApiError
from tribulnation.sdk.market import (
  ExchangeFundingPayment,
  ExchangeTrade,
  FundingPayment,
  Trade,
)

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


async def test_an_older_start_begins_at_what_bingx_keeps(fake: Fake):
  """BingX has 7 days. A range that ends before them has nothing to ask for."""
  oldest = datetime.now(timezone.utc) - timedelta(days=7)
  serve(fake, [fill(1, START)])
  assert len(await fake.btc.trades_history(NOW - timedelta(days=30), NOW)) == 1
  assert fake.trade.fills.await_args.kwargs['start_time'] >= oldest - MILLISECOND
  fake.trade.fills.reset_mock()
  old = NOW - timedelta(days=20)
  assert await fake.btc.trades_history(old, old + timedelta(days=1)) == []
  fake.trade.fills.assert_not_awaited()


def perp_fill(id: int, time: datetime, **overrides: Any) -> dict[str, Any]:
  """A taker sell of a perpetual that paid its fee."""
  row: dict[str, Any] = {
    'symbol': 'BTC-USDT',
    'tradeId': str(id),
    'orderId': '5',
    'clientOrderId': '',
    'side': 'SELL',
    'role': 'taker',
    'price': Decimal(100),
    'qty': Decimal(2),
    'commission': Decimal('-0.1'),
    'commissionAsset': 'USDT',
    'filledTime': time,
  }
  return row | overrides


def serve_perp(
  fake: Fake, rows: dict[str | None, list[dict[str, Any]]], most: int = 1000
):
  """Answer the perpetual `fills` with each currency's rows in range, the first `most`."""

  async def fills(symbol: str | None, **request: Any) -> dict[str, Any]:
    """BingX leaves the start out."""
    lower, upper = request['start_ts'], request['end_ts']
    own = rows.get(request['currency'], [])
    found = [r for r in own if lower < r['filledTime'] <= upper]
    return {'fill_history_orders': found[:most], 'total': len(found)}

  fake.swap_trade.fills.side_effect = fills


async def test_a_perp_fill(fake: Fake):
  """The size is signed, a paid fee positive. Fills at both bounds are included."""
  row = perp_fill(1, START, clientOrderId='mine')
  serve_perp(fake, {'USDT': [row, perp_fill(2, NOW, side='BUY', role='maker')]})
  first, last = await fake.perp.trades_history(START, NOW)
  assert first == Trade(
    id='1',
    order_id='5',
    client_order_id='mine',
    price=Decimal(100),
    qty=Decimal(-2),
    time=START,
    maker=False,
    fee=Trade.Fee(amount=Decimal('0.1'), asset='USDT'),
    details=row,
  )
  assert (last.qty, last.maker, last.client_order_id) == (2, True, None)
  assert fake.swap_trade.fills.await_args.args == ('BTC-USDT',)


async def test_perp_fills_of_both_coins(fake: Fake, clock: Clock):
  """Without a currency BingX answers USDT only. A market asks for its own."""
  rows = [perp_fill(1, NOW)], [perp_fill(2, START, symbol='BTC-USDC')]
  serve_perp(fake, {'USDT': rows[0], 'USDC': rows[1]})
  trades = await fake.perps.trades_history(None, START, NOW)
  assert [trade.market_id for trade in trades] == ['BTC-USDT', 'BTC-USDC']
  assert clock.now >= 0.2 - 1e-9
  assert [trade.id for trade in await fake.perp_usdc.trades_history(START, NOW)] == [
    '2'
  ]
  assert [t.id for t in await fake.perps.trades_history('BTC-USDC', START, NOW)] == [
    '2'
  ]


async def test_demo_perp_history_names_no_coin(demo: Fake):
  """BingX's calls do not take `VST`."""
  serve_perp(demo, {None: [perp_fill(1, START)]})
  assert len(await demo.perps.trades_history(None, START, NOW)) == 1
  await demo.perps.funding_payments(None, START, NOW)
  assert demo.swap_trade.fills.await_count == demo.swap_account.income.await_count == 1
  assert demo.swap_account.income.await_args.kwargs['currency'] is None


@pytest.mark.parametrize('most', [1000, 700])
async def test_perp_fills_that_may_be_cut_are_read_in_halves(
  fake: Fake, clock: Clock, most: int
):
  """A full reply, or one with fewer rows than its `total`, is not used."""
  serve_perp(
    fake, {'USDT': [perp_fill(i, START + i * MILLISECOND) for i in range(1700)]}, most
  )
  trades = await fake.perp.trades_history(START, NOW)
  assert [trade.id for trade in trades] == [str(i) for i in range(1700)]


async def test_older_perp_history_begins_at_what_bingx_keeps(fake: Fake):
  """7 days of fills, 93 days of funding."""
  now = datetime.now(timezone.utc)
  await fake.perp.trades_history(NOW - timedelta(days=30), NOW)
  start = fake.swap_trade.fills.await_args.kwargs['start_ts']
  assert abs(start - (now - timedelta(days=7))) < timedelta(seconds=5)
  await fake.perp.funding_payments(NOW - timedelta(days=300), NOW)
  start = fake.swap_account.income.await_args.kwargs['start_time']
  assert abs(start - (now - timedelta(days=93))) < timedelta(seconds=5)


def serve_income(fake: Fake, rows: dict[str, list[dict[str, Any]]]):
  """Answer `income` with each currency's rows in range, the first 1000 or `None`."""

  async def income(symbol: str | None, **request: Any) -> list[dict[str, Any]] | None:
    """BingX leaves the end out."""
    lower, upper = request['start_time'], request['end_time']
    assert not lower.microsecond and not upper.microsecond
    assert request['income_type'] == 'FUNDING_FEE' and request['limit'] == 1000
    own = rows.get(request['currency'], [])
    return [r for r in own if lower <= r['time'] < upper][:1000] or None

  fake.swap_account.income.side_effect = income


def payment(time: datetime, amount: int, symbol: str = 'BTC-USDT') -> dict[str, Any]:
  """A funding payment, negative when paid."""
  return {'symbol': symbol, 'income': Decimal(amount), 'time': time}


async def test_funding_payments(fake: Fake):
  """Both bounds are included, newest-first replies are turned around, and no payment is
  no error."""
  assert await fake.perp.funding_payments(START, NOW) == []
  serve_income(fake, {'USDT': [payment(NOW, 2), payment(START, -1)]})
  payments = await fake.perp.funding_payments(START, NOW)
  assert payments == [
    FundingPayment(amount=Decimal(-1), time=START),
    FundingPayment(amount=Decimal(2), time=NOW),
  ]
  late = await fake.perp.funding_payments(START + timedelta(microseconds=1), NOW)
  assert [p.amount for p in late] == [2]


async def test_funding_payments_of_every_contract(fake: Fake, clock: Clock):
  """Rows of both coins name their market, and a full reply is read in halves."""
  second = timedelta(seconds=1)
  serve_income(
    fake,
    {
      'USDT': [payment(START + i * second, i) for i in range(1500)],
      'USDC': [payment(START, 7, 'BTC-USDC')],
    },
  )
  payments = await fake.perps.funding_payments(None, START, NOW)
  assert all(isinstance(payment, ExchangeFundingPayment) for payment in payments)
  assert [p.amount for p in payments] == [*range(1500), 7]
  assert payments[-1].market_id == 'BTC-USDC'


async def test_a_full_second_of_funding_raises(fake: Fake, clock: Clock):
  """It cannot be split."""
  serve_income(fake, {'USDT': [payment(START, 1) for _ in range(1000)]})
  with pytest.raises(ApiError, match='more fills or payments'):
    await fake.perp.funding_payments(START, START + timedelta(seconds=3))
