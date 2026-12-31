"""What a spot order can have, from one snapshot; perpetuals have none."""

from datetime import timedelta
from decimal import Decimal

from typing_extensions import Any, Sequence

import pytest

from tribulnation.sdk.core import NotSupported

from .test_mapping import listing, order, venue

MINUTE = timedelta(minutes=1)
D = Decimal


def account(orders: Sequence[dict[str, Any]] = (), **overrides: Any) -> tuple[Any, Any]:
  """A venue whose account holds 10 SOL, one of them held back, and 1000 USDC, 900 of it
  spendable, with nothing on margin."""
  sol: dict[str, Any] = {'symbol': 'SOL', 'amount': D(10), 'pending_balance': D(1)}
  state: dict[str, Any] = {
    'spot_balances': [sol],
    'spot_collateral': D(0),
    'total_margin_used': D(0),
    'pending_interest': D(0),
  }
  v, client = venue(orders=orders, **state | overrides)
  client.markets.info.return_value += [listing('WIF-USDC', 'spot')]
  return v, client


async def test_orders_take_the_free_balances():
  """A buy has the spendable USDC; a sell the SOL less resting sells and what is held back,
  never more than the position."""
  v, _ = account([order('SOL-USDC', 'ask'), order('BTC', 'ask')])
  margin = await (await v.spot.market('SOL-USDC')).margin()
  assert margin.available_qty('buy', D(60), D(0)) == 15
  assert margin.available_qty('sell', D(60), D(10)) == 6
  assert margin.available_qty('sell', D(60), D(2)) == 2
  assert margin.hold(D(2), D(60), D(0)).collateral_id == 'pacifica:spot:USDC'
  assert (margin.base.equity, margin.quote.equity) == (10, 1000)


async def test_resting_buys_hold_usdc():
  """What is left is the USDC less resting buys, where that is below what is spendable."""
  v, _ = account([order('SOL-USDC', 'bid')])
  margin = await (await v.spot.market('SOL-USDC')).margin()
  assert margin.available_qty('buy', D(1), D(0)) == 820


async def test_no_base_is_ever_negative():
  """More held back than free is nothing to sell; an asset not held is none."""
  sol: dict[str, Any] = {'symbol': 'SOL', 'amount': D(3), 'pending_balance': D(1)}
  v, _ = account([order('SOL-USDC', 'ask')], spot_balances=[sol])
  for symbol in ('SOL-USDC', 'WIF-USDC'):
    margin = await (await v.spot.market(symbol)).margin()
    assert margin.available_qty('sell', D(60), D(10)) == 0
    assert margin.base.free_collateral == 0


@pytest.mark.parametrize(
  'orders,state',
  [
    ([], {'total_margin_used': D(1)}),
    ([], {'balance': D(-20)}),
    ([order('SOL-USDC', 'bid')], {'balance': D(170)}),
    ([], {'balance': D(1), 'pending_interest': D(2)}),
  ],
  ids=['margin', 'loan', 'resting-buys', 'interest'],
)
async def test_spot_collateral_in_use_is_refused(
  orders: Sequence[dict[str, Any]], state: dict[str, Any]
):
  """Selling what backs something else is not sized. The same account is, once its spot
  assets count for nothing."""
  v, _ = account(orders, spot_collateral=D(500), **state)
  with pytest.raises(NotSupported, match='backs'):
    await (await v.spot.market('SOL-USDC')).margin()
  v, _ = account(orders, **state)
  await (await v.spot.market('SOL-USDC')).margin()


async def test_spot_collateral_that_backs_nothing():
  """Without margin in use or a loan, an account with spot collateral is sized."""
  v, _ = account(spot_collateral=D(500))
  margin = await (await v.spot.market('SOL-USDC')).margin()
  assert margin.available_qty('sell', D(60), D(10)) == 9


def sell_three(client: Any):
  """The resting order for 3 of the 10 SOL fills."""
  sol: dict[str, Any] = {'symbol': 'SOL', 'amount': D(7), 'pending_balance': D(1)}
  client.account.info.return_value = client.account.info.return_value | {
    'spot_balances': [sol]
  }
  client.orders.open.return_value = {'data': []}


@pytest.mark.parametrize('ttl', [None, MINUTE])
async def test_a_fill_between_the_requests_frees_nothing(ttl: timedelta | None):
  """What the order held is sold, not free, whichever request it fills after."""
  v, client = account([order('SOL-USDC', 'ask')])

  def then_fill(read: Any) -> Any:
    """The answer from before the fill, which comes right after it."""

    async def answer(*args: Any) -> Any:
      """One reply."""
      reply = read.return_value
      sell_three(client)
      return reply

    return answer

  for read in (client.account.info, client.orders.open):
    read.side_effect = then_fill(read)
  margin = await (await v.spot.market('SOL-USDC')).margin(ttl=ttl)
  assert margin.available_qty('sell', D(60), D(10)) == 3


async def test_newer_orders_do_not_meet_an_older_balance():
  """`open_orders` stores its answer; a snapshot does not pair it with the balance from
  before the fill."""
  v, client = account([order('SOL-USDC', 'ask')])
  market = await v.spot.market('SOL-USDC')
  await market.balances(ttl=MINUTE)
  sell_three(client)
  assert await market.open_orders() == []
  margin = await market.margin(ttl=MINUTE)
  assert margin.available_qty('sell', D(60), D(10)) == 6


async def test_requests():
  """Two requests, whatever the number of markets under one `ttl`; without one, two per
  snapshot. The list of markets is read once."""
  v, client = account()
  reads = (client.account.info, client.orders.open)
  markets = [await v.spot.market(s) for s in ('SOL-USDC', 'WIF-USDC')]
  for market in markets:
    await market.margin(ttl=MINUTE)
  assert [r.await_count for r in reads] == [1, 1]
  for market in markets:
    await market.margin()
  assert [r.await_count for r in reads] == [3, 3]
  assert client.markets.info.await_count == 1


async def test_balances_count_what_is_held_back():
  """`balances` is unchanged, and refuses no account."""
  v, _ = account(spot_collateral=D(500), total_margin_used=D(1))
  held = await (await v.spot.market('SOL-USDC')).balances()
  assert (held.base.free, held.quote.free) == (10, 900)


async def test_perpetuals_have_no_snapshot():
  """Whether an order that closes needs margin is not known, so nothing is read."""
  v, client = account()
  with pytest.raises(NotSupported):
    await (await v.perp.market('BTC')).margin()
  client.account.positions.assert_not_awaited()
