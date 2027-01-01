"""What a spot order can have, from one snapshot; perpetuals have none."""

from datetime import timedelta
from decimal import Decimal

from typing_extensions import Any

import pytest

from tribulnation.sdk.core import NotSupported

from .test_mapping import listing, venue

MINUTE = timedelta(minutes=1)
D = Decimal


def account(**overrides: Any) -> tuple[Any, Any]:
  """A venue whose account holds 5 SOL, 3 of them free, and 500 USDC, 400 free, next to a
  futures position. SOL counts for 90% of its 100 USDC mark."""
  v, client = venue()
  client.markets.list.return_value += [listing('BTC_USDC')]
  client.capital.balances.return_value = {
    'SOL': {'available': D(3), 'locked': D(2), 'staked': D(0)},
    'USDC': {'available': D(400), 'locked': D(100), 'staked': D(0)},
  }
  client.capital.collateral.return_value |= {
    'collateral': [
      {'symbol': 'SOL', 'assetMarkPrice': D(100), 'collateralWeight': D('0.9')},
      {'symbol': 'USDC', 'assetMarkPrice': D(1), 'collateralWeight': D(1)},
    ],
    **overrides,
  }
  return v, client


async def test_orders_take_the_free_balances():
  """With equity to spare, a buy has the free USDC and a sell the free SOL, never more than
  the position."""
  v, _ = account()
  margin = await (await v.spot.market('SOL_USDC')).margin()
  assert margin.available_qty('buy', D(80), D(0)) == 5
  assert margin.available_qty('sell', D(80), D(5)) == 3
  assert margin.available_qty('sell', D(80), D(1)) == 1
  assert margin.hold(D(2), D(80), D(0)).collateral_id == 'backpack:spot:USDC'
  assert (margin.base.equity, margin.quote.equity) == (5, 500)


@pytest.mark.parametrize(
  'available,buy,sell', [('150', '1.5', '1.5'), ('0', '0', '0'), ('-20', '0', '0')]
)
async def test_equity_in_use_bounds_both_sides(available: str, buy: str, sell: str):
  """A buy costs at most the available equity, a sell takes at most its worth in SOL."""
  v, _ = account(netEquityAvailable=D(available))
  margin = await (await v.spot.market('SOL_USDC')).margin()
  assert margin.available_qty('buy', D(100), D(0)) == D(buy)
  assert min(margin.base.free_collateral, margin.quote.free_collateral) >= 0
  assert margin.available_qty('sell', D(100), D(5)) == D(sell)


async def test_a_debt_bounds_sells_without_a_position():
  """A borrow needs the equity as much as a position does."""
  v, _ = account(netEquityAvailable=D(150), netEquityLocked=D(0), borrowLiability=D(50))
  margin = await (await v.spot.market('SOL_USDC')).margin()
  assert margin.available_qty('sell', D(100), D(5)) == D('1.5')


NOT_COLLATERAL: dict[str, Any] = {
  'collateral': [{'symbol': 'SOL', 'assetMarkPrice': D(100), 'collateralWeight': D(0)}]
}


@pytest.mark.parametrize(
  'account_state',
  [{'netEquityLocked': D(0)}, NOT_COLLATERAL],
  ids=['no-equity-in-use', 'not-collateral'],
)
async def test_sells_that_need_no_equity(account_state: dict[str, Any]):
  """Nothing depends on the asset sold: every free unit can go."""
  v, _ = account(netEquityAvailable=D(150), **account_state)
  margin = await (await v.spot.market('SOL_USDC')).margin()
  assert margin.available_qty('sell', D(100), D(5)) == 3


async def test_requests():
  """Three requests, whatever the number of markets under one `ttl`; without one, three per
  snapshot. The list of markets is read once."""
  v, client = account()
  reads = (
    client.capital.balances,
    client.borrow_lend.positions,
    client.capital.collateral,
  )
  markets = [await v.spot.market(s) for s in ('SOL_USDC', 'BTC_USDC')]
  for market in markets:
    await market.margin(ttl=MINUTE)
  assert [r.await_count for r in reads] == [1, 1, 1]
  for market in markets:
    await market.margin()
  assert [r.await_count for r in reads] == [3, 3, 3]
  assert client.markets.list.await_count == 1
  client.position.list.assert_not_awaited()


async def test_balances_are_not_bounded():
  """`balances` still says what the wallet has, from its own two requests."""
  v, client = account(netEquityAvailable=D(150))
  held = await (await v.spot.market('SOL_USDC')).balances()
  assert (held.base.free, held.quote.free) == (3, 400)
  client.capital.collateral.assert_not_awaited()


async def test_perpetuals_have_no_snapshot():
  """An isolated position looks like a cross one, so nothing is read."""
  v, client = account()
  with pytest.raises(NotSupported):
    await (await v.perp.market('SOL_USDC_PERP')).margin()
  client.position.list.assert_not_awaited()
