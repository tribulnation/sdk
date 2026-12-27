"""Account snapshots, through the public API against the fake venue."""

from decimal import Decimal

import pytest
from tribulnation.sdk.core import ApiError
from tribulnation.sdk.reporting import Position

from .conftest import Venue
from .rows import Json, MARKET, Row, TRADER, account, open_trade, user_variables


USER = f'/user-trading-variables/{TRADER}'
TRADES = f'/open-trades/{TRADER}'


def long(**changes: str | bool) -> Row:
  """A BTC/USD long of 0.5 at 70000 with 1000 USDC."""
  return {
    'pairIndex': '0',
    'long': True,
    'collateralAmount': '1000000000',
    'openPrice': '700000000000000',
    'positionSizeToken': '500000000000000000',
    **changes,
  }


async def test_the_wallet_the_trades_and_the_resting_orders(venue: Venue):
  """A trade is worth its collateral with what it realized, less the fees it owes."""
  fees: Row = {
    'realizedTradingFeesCollateral': '2500000',
    'realizedPnlCollateral': '-1000000',
  }
  resting = long(tradeType='1', collateralAmount='250000000', positionSizeToken='0')
  venue.answer('GET', USER, user_variables('100000000'))
  venue.answer(
    'GET', TRADES, [open_trade(trade=long(), fees=fees), open_trade(trade=resting)]
  )
  async with venue.report() as report:
    record = await report.snapshot()
  (account,) = record.snapshot.subaccounts
  # 100 + (1000 - 1 - 2.5) + the resting order's 250, whose realized amounts are none
  assert account.balances == {'USDC': Decimal('1346.5')}
  assert account.positions == {
    MARKET: Position(size=Decimal('0.5'), avg_price=Decimal(70000))
  }
  assert record.provenance == {
    'source': 'api',
    'service': 'gtrade',
    'id': record.snapshot.time.isoformat(),
  }


async def test_trades_on_one_market_are_netted(venue: Venue):
  """By size and price; a market with nothing left is not a position."""
  eth = {'pairIndex': '1'}
  venue.answer('GET', USER, user_variables('0'))
  venue.answer(
    'GET',
    TRADES,
    [
      open_trade(trade=long()),
      open_trade(trade=long(openPrice='720000000000000')),
      open_trade(trade=long(**eth)),
      open_trade(trade=long(**eth, long=False)),
    ],
  )
  async with venue.report() as report:
    (account,) = (await report.snapshot()).snapshot.subaccounts
  assert account.positions == {
    MARKET: Position(size=Decimal(1), avg_price=Decimal(71000))
  }


async def test_an_empty_account(venue: Venue):
  """Neither a balance nor a position."""
  venue.answer('GET', USER, user_variables('0'))
  venue.answer('GET', TRADES, [])
  async with venue.report() as report:
    (account,) = (await report.snapshot()).snapshot.subaccounts
  assert (account.balances, account.positions) == ({}, {})


@pytest.mark.parametrize(
  ('trade', 'reason'),
  [
    (long(collateralIndex='2'), 'not margined in USDC'),
    (long(pairIndex='22'), 'not quoted in USD'),
    (long(positionSizeToken='0'), 'no size'),
  ],
)
async def test_a_trade_the_snapshot_cannot_state_raises(
  venue: Venue, trade: Row, reason: str
):
  """Left out, it would be missing without a word."""
  venue.answer('GET', USER, user_variables())
  venue.answer('GET', TRADES, [open_trade(trade=trade)])
  async with venue.report() as report:
    with pytest.raises(NotImplementedError, match=reason):
      await report.snapshot()


async def test_a_pending_market_order_raises(venue: Venue):
  """Its collateral has left the wallet and is not in a trade yet."""
  trade: Json = [
    *(TRADER, '0', '47', '7000', False, True, '3', '0', '50000000', '4514100000000'),
    *('0', '4649523000000', False, '0', '0'),
  ]
  pending: Json = [trade, TRADER, '838', True, '0', '535770903', '1000']
  venue.answer('GET', USER, {**user_variables(), 'pendingMarketOrders': [pending]})
  venue.answer('GET', TRADES, [])
  async with venue.report() as report:
    with pytest.raises(ApiError, match='pending'):
      await report.snapshot()


async def test_history_is_not_supported(venue: Venue):
  """The Report history surface is being retired."""
  async with venue.report() as report:
    with pytest.raises(NotImplementedError):
      async for _ in report.history():
        pass
