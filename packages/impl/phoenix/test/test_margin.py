"""`market.margin()`: what each side can open, when it is refused, and what it asks."""

import asyncio
from datetime import timedelta
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from typing_extensions import Any

from tribulnation.sdk.core import MissingData, NotSupported
from tribulnation.sdk.market import LeveragedMargin

from .fake import Row, Venue, market, resting, subaccount, ui

D = Decimal
MINUTE = timedelta(minutes=1)


def holding(size: str, **overrides: Any) -> Row:
  """An account with 1,000 free and a SOL position of signed `size`."""
  lots = int(D(size) * 100)
  margin: Row = {
    'effectiveCollateral': ui('1200'),
    'initialMargin': ui('200'),
    'maintenanceMargin': ui('100'),
    'positions': {},
  }
  row: Row = {'symbol': 'SOL', 'basePositionLots': lots, 'entryPriceUsd': D(90)}
  return subaccount(positions=[row] if lots else [], margin=margin, **overrides)


async def snapshot(*accounts: Row, **listed: Any) -> LeveragedMargin:
  """SOL's margin: a mark of 101, 20x up to 100 units, and room for 100 more under the
  open-interest cap."""
  venue = Venue(*accounts, markets=[market('SOL', **listed)])
  return await (await venue.market().perp.market('SOL')).margin()


async def test_a_flat_account():
  """1,000 free at 20x is more than the first tier takes, so its 100 units bind."""
  margin = await snapshot(holding('0'), openInterestCapBaseLots=10**9)
  assert (margin.mark, margin.leverage, margin.counted_position) == (101, 20, 0)
  assert margin.funding.collateral_id == 'phoenix:perp'
  assert margin.available_qty('buy', D(101), D(0)) == 100
  assert margin.available_qty('sell', D(101), D(0)) == 100
  # A buy at 121 takes 6.05 of margin, and loses 20 at once.
  assert margin.hold(D(2), D(121), D(0)).amount == D('52.1')
  assert margin.available_qty('buy', D(121), D(0)) < D(1000) / D('26.05')


@pytest.mark.parametrize('sign', [1, -1])
async def test_a_position(sign: int):
  """It grows up to the first tier. It can turn around: Phoenix charges what opens."""
  margin = await snapshot(holding(str(30 * sign)), openInterestCapBaseLots=10**9)
  grow, other = ('buy', 'sell') if sign > 0 else ('sell', 'buy')
  assert margin.available_qty(grow, D(101), D(30 * sign)) == 70
  assert margin.available_qty(other, D(101), D(30 * sign)) == 130


async def test_the_open_interest_cap():
  """10 units are left of it, whatever the tier allows. The public read is the same."""
  venue = Venue(holding('30'), markets=[market('SOL', openInterestCapBaseLots=91_000)])
  sol = await venue.market().perp.market('SOL')
  limits, public = (await sol.margin()).limits, await sol.remaining_position_limit()
  assert (limits.long, limits.short) == (1010, 1010)
  assert (public.long, public.short) == (1010, 1010)


@pytest.mark.parametrize(
  ('size', 'long', 'short'), [('100', 0, 10100), ('100.01', 0, 0)]
)
async def test_beyond_the_first_tier(size: str, long: int, short: int):
  """A position larger than it opens nothing, and still closes."""
  margin = await snapshot(holding(size))
  assert (margin.limits.long, margin.limits.short) == (long, short)
  assert margin.available_qty('sell', D(101), D(size)) >= D(size)
  assert margin.available_qty('buy', D(101), D(size)) == 0


@pytest.mark.parametrize(
  ('side', 'long', 'short'), [('bid', 0, 10100), ('ask', 10100, 0)]
)
@pytest.mark.parametrize('reduce_only', [True, False])
async def test_a_side_with_an_order(
  side: str, long: int, short: int, reduce_only: bool
):
  """It opens nothing: a worse price would charge the older order too. Another market's
  orders do not count."""
  rows: list[Row] = [resting('100', 7, side=side, reduceOnly=reduce_only)]
  orders: list[Row] = [
    {'symbol': 'SOL', 'orders': rows},
    {'symbol': 'kBONK', 'orders': [resting('3', 8), resting('4', 9, side='ask')]},
  ]
  limits = (await snapshot(holding('0', orders=orders))).limits
  assert (limits.long, limits.short) == (long, short)


async def test_a_wallet_without_an_account():
  """It can order nothing."""
  assert (await snapshot()).available_qty('buy', D(101), D(0)) == 0


@pytest.mark.parametrize(
  ('account', 'listed', 'match'),
  [
    ({}, {'isolatedOnly': True}, 'isolated'),
    ({}, {'marketStatus': 'paused'}, 'paused'),
    ({'splines': [{'symbol': 'SOL'}]}, {}, 'splines'),
  ],
)
async def test_refusals(account: Row, listed: Row, match: str):
  """A market of isolated positions, one that is not open, and splines."""
  with pytest.raises(NotSupported, match=match):
    await snapshot(holding('0', **account), **listed)
  await snapshot(holding('0', splines=[]))


@pytest.mark.parametrize(
  ('access', 'allowed'),
  [
    ({'immediate': True}, True),
    ({'immediate': False, 'viaColdActivation': True}, True),
    ({'immediate': False, 'viaColdActivation': False}, False),
    ({'immediate': False}, False),
  ],
)
async def test_whether_the_account_may_add_risk(access: Row, allowed: bool):
  """As the reply says of the whole account. Its next order activates a cold one."""
  venue = Venue(holding('0'))
  venue.capabilities['riskIncreasingTrade'] = access
  sol = await venue.market().perp.market('SOL')
  if allowed:
    assert (await sol.margin()).available_qty('buy', D(101), D(0)) > 0
  else:
    with pytest.raises(NotSupported, match='may not add risk'):
      await sol.margin()


async def test_a_market_without_a_mark():
  """One listed minutes ago has no snapshot yet."""
  fake = Venue(holding('0'))
  fake.exchange.latest_stats = AsyncMock(return_value={'markets': []})
  with pytest.raises(MissingData):
    await (await fake.market().perp.market('SOL')).margin()


@pytest.mark.parametrize(
  ('ttl', 'symbols', 'first', 'second'),
  [
    (None, ['SOL'], 1, 2),
    (timedelta(seconds=30), ['SOL'], 1, 1),
    (MINUTE, ['SOL', 'kBONK'], 1, 1),
    (None, ['SOL', 'kBONK'], 2, 4),
  ],
)
async def test_requests(
  ttl: timedelta | None, symbols: list[str], first: int, second: int
):
  """The account and the statistics once per snapshot, or once for all under a `ttl`; the
  market list once a minute."""
  fake = Venue(holding('0'))
  state = fake.trader.state = AsyncMock(side_effect=fake.trader.state)
  stats = fake.exchange.latest_stats = AsyncMock(side_effect=fake.exchange.latest_stats)
  listed = fake.exchange.get = AsyncMock(side_effect=fake.exchange.get)
  venue = fake.market()
  markets = [await venue.perp.market(symbol) for symbol in symbols]
  for expected in (first, second):
    await asyncio.gather(*(found.margin(ttl=ttl) for found in markets))
    assert (state.await_count, stats.await_count) == (expected, expected)
  assert listed.await_count <= 2
