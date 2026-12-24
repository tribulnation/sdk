"""Funding: predicted, charged and paid."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from typing_extensions import Any
from typed_okx import OKX
from tribulnation.sdk.core import ApiError, MissingData
from tribulnation.sdk.market import PerpMarket
from tribulnation.okx import OkxMarket

from .trading_fakes import Answers

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
MILLISECOND = timedelta(milliseconds=1)
ID = 'BTC-USDT-SWAP'


async def test_the_next_settlement(
  client: OKX, monkeypatch: pytest.MonkeyPatch, swap: PerpMarket
):
  """It is at OKX's `fundingTime`; `nextFundingTime` is the one after it."""
  row: dict[str, Any] = {
    'instId': ID,
    'fundingRate': Decimal('0.0001'),
    'fundingTime': NOW,
    'nextFundingTime': NOW + timedelta(hours=4),
    'premium': '',
  }
  monkeypatch.setattr(client.public, 'funding_rate', Answers([row]))
  funding = await swap.next_funding()
  assert (funding.rate, funding.time) == (Decimal('0.0001'), NOW)
  assert (funding.interval, funding.premium) == (timedelta(hours=4), None)
  for field in ('fundingRate', 'fundingTime', 'nextFundingTime'):
    monkeypatch.setattr(client.public, 'funding_rate', Answers([{**row, field: ''}]))
    with pytest.raises(MissingData, match=field):
      await swap.next_funding()


async def test_past_rates(
  client: OKX, monkeypatch: pytest.MonkeyPatch, swap: PerpMarket
):
  """The rate that was charged. OKX's bounds are exclusive, so each moves by 1 ms."""
  start = NOW - timedelta(hours=8)
  rows: list[Any] = [
    {
      'instId': ID,
      'fundingRate': Decimal(9),
      'realizedRate': Decimal(hours),
      'fundingTime': NOW - timedelta(hours=hours),
    }
    for hours in (0, 8, 16)
  ]
  history = Answers(rows)
  monkeypatch.setattr(client.public, 'funding_rate_history', history)
  rates = await swap.funding_rates(start, NOW)
  assert [(r.rate, r.time) for r in rates] == [(0, NOW), (8, start)]
  assert history.calls[0]['before'] == start - MILLISECOND
  assert history.calls[0]['after'] == NOW + MILLISECOND
  assert len(await swap.funding_rates()) == 3


def bill(id: str, subtype: str, amount: Any, **fields: Any) -> dict[str, Any]:
  """A funding bill."""
  return {
    'billId': id,
    'instId': ID,
    'subType': subtype,
    'pnl': amount,
    'ts': NOW,
    **fields,
  }


async def test_payments(client: OKX, monkeypatch: pytest.MonkeyPatch, swap: PerpMarket):
  """Negative when paid. An amount against its kind is an error, never a wrong sign."""
  rows = [bill('2', '173', Decimal('-1.5')), bill('1', '174', Decimal(2))]
  bills = Answers(rows)
  monkeypatch.setattr(client.account, 'bills_archive', bills)
  payments = await swap.funding_payments(NOW, NOW)
  assert [p.amount for p in payments] == [Decimal('-1.5'), 2]
  [call] = bills.calls
  assert (call['args'], call['inst_id'], call['type']) == (('SWAP',), ID, '8')
  wrong = [('173', Decimal(1)), ('174', Decimal(-1)), ('999', Decimal(1))]
  for subtype, amount in wrong:
    rows[:] = [bill('1', subtype, amount)]
    with pytest.raises(ApiError, match='subtype'):
      await swap.funding_payments(NOW, NOW)
  rows[:] = [bill('1', '173', '')]
  with pytest.raises(MissingData):
    await swap.funding_payments(NOW, NOW)


async def test_payments_of_every_market(
  client: OKX, monkeypatch: pytest.MonkeyPatch, venue: OkxMarket
):
  """Of the linear contracts, delisted ones too, in one walk per type."""
  rows = {
    'SWAP': [
      bill('3', '174', Decimal(1)),
      bill('2', '174', Decimal(1), instId='GONE-USDT-SWAP'),
    ],
    'FUTURES': [bill('1', '173', Decimal(-1), instId='BTC-USD_UM_XPERP-310404')],
  }

  def answer(kind: str, **_: Any) -> list[Any]:
    """Those of one type."""
    return rows[kind]

  bills = Answers(answer)
  monkeypatch.setattr(client.account, 'bills_archive', bills)
  exchange = await venue.perp_exchange('perp')
  payments = await exchange.funding_payments(None, NOW, NOW)
  assert [(p.market_id, p.amount) for p in payments] == [
    (ID, 1),
    ('GONE-USDT-SWAP', 1),
    ('BTC-USD_UM_XPERP-310404', -1),
  ]
  assert [call['ct_type'] for call in bills.calls] == ['linear', 'linear']
