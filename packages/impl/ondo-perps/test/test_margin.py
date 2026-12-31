"""`market.margin()`: what each side can open, when it is refused, and what it asks."""

import asyncio
from datetime import timedelta
from decimal import Decimal

import pytest
from typing_extensions import Any

from tribulnation.ondo_perps import OndoPerpsMarket
from tribulnation.sdk.core import MissingData, NotSupported
from tribulnation.sdk.market import LeveragedMargin

from .conftest import Fake, result
from .test_account import BTC, MARGIN, position

D = Decimal
MINUTE = timedelta(minutes=1)
AAVE, BNB = 'AAVE-USD.P', 'BNB-USD.P'
NOTHING = {
  f'{side}{field}': '0'
  for side in ('bids', 'asks')
  for field in ('InitialMargin', 'OpenLoss', 'BaseSize', 'MaintenanceMargin')
}
"""A side summary with nothing in it."""


def summary(market: str, **resting: str) -> dict[str, Any]:
  """A market's orders, as recorded on the sandbox on 2026-12-27."""
  return {
    'market': market,
    'restingOrdersSummary': NOTHING | resting,
    'positionSummary': NOTHING,
  }


def held(size: str, **changes: Any) -> dict[str, Any]:
  """An AAVE position of signed `size` at a mark of 100."""
  row = position(
    market=AAVE,
    direction='short' if D(size) < 0 else 'long',
    netQuantity=str(abs(D(size))),
    notionalValue=str(abs(D(size)) * 100),
  )
  return row | changes


@pytest.fixture
def account(fake: Fake) -> Fake:
  """1,000 of margin, all free, AAVE at 100 with a leverage of 5, and nothing open."""
  prices = fake.replies['/v1/perps/mark_prices']['result']
  prices[AAVE]['markPrice'] = '100'
  for other in (BNB, BTC):
    prices[other] = prices[AAVE] | {'market': other}
  fake.replies['/v1/perps/positions'] = result([])
  fund(fake, '1000')
  rest(fake)
  return fake


def fund(fake: Fake, free: str, *, balance: str = '1000'):
  """Set what the wallet has, and what of it is free."""
  fake.replies['/v1/perps/balance'] = result(
    MARGIN | {'marginBalance': balance, 'availableMargin': free}
  )


def rest(fake: Fake, **resting: str):
  """Set what rests in AAVE."""
  fake.replies['/v1/perps/orders_summaries'] = result(
    [summary(AAVE, **resting), summary(BNB), summary(BTC)]
  )


def hold(fake: Fake, *rows: dict[str, Any]):
  """Set the open positions."""
  fake.replies['/v1/perps/positions'] = result(list(rows))


def listing(fake: Fake, **changes: Any):
  """Change AAVE's listing."""
  for row in fake.replies['/v1/markets']['result']['perps']['tradingPairs']:
    if row['market'] == AAVE:
      row.update(changes)


async def snapshot(venue: OndoPerpsMarket) -> LeveragedMargin:
  """AAVE's margin, read afresh."""
  return await (await venue.perp.market(AAVE)).margin()


async def test_a_flat_account(venue: OndoPerpsMarket, account: Fake):
  """1,000 free at 5x opens 50 at a mark of 100, on both sides."""
  margin = await snapshot(venue)
  assert (margin.mark, margin.leverage, margin.counted_position) == (100, 5, 0)
  assert margin.funding.collateral_id == 'ondo-perps:perp'
  assert margin.available_qty('buy', D(100), D(0)) == 50
  assert margin.available_qty('sell', D(100), D(0)) == 50
  # A buy at 110 takes 22 of margin, and loses 10 at once.
  assert margin.available_qty('buy', D(110), D(0)) == D(1000) / 32
  assert margin.hold(D(2), D(110), D(0)).amount == 64


@pytest.mark.parametrize('sign', [1, -1])
async def test_a_position(venue: OndoPerpsMarket, account: Fake, sign: int):
  """It grows with what is free. The other way, only what it holds can go."""
  fund(account, '800')
  hold(account, held(str(10 * sign)))
  margin = await snapshot(venue)
  grow, close = ('buy', 'sell') if sign > 0 else ('sell', 'buy')
  assert margin.available_qty(grow, D(100), D(10 * sign)) == 40
  assert margin.available_qty(close, D(100), D(10 * sign)) == 10
  assert margin.limits.long == (999_000 if sign > 0 else 1_000_000)
  assert margin.limits.short == (999_000 if sign < 0 else 1_000_000)


async def test_the_leverage_of_the_account(venue: OndoPerpsMarket, account: Fake):
  """30,000 of BTC at 40x leaves 250 of 1,000 free, but the account is at 30x: nothing opens
  where the leverage is 5. At 3x, 2,000 of notional are left of the 5,000, if that much is
  free."""
  hold(account, position(notionalValue='30000'))
  fund(account, '250')
  assert (await snapshot(venue)).available_qty('buy', D(100), D(0)) == 0
  hold(account, position(notionalValue='3000'))
  fund(account, '925')
  margin = await snapshot(venue)
  assert margin.funding.free_collateral == 400
  assert margin.available_qty('buy', D(100), D(0)) == 20
  fund(account, '300')
  assert (await snapshot(venue)).funding.free_collateral == 300


async def test_a_position_that_the_free_margin_does_not_cover(
  venue: OndoPerpsMarket, account: Fake
):
  """10 AAVE take 200: with less than that free, even closing could be refused."""
  hold(account, held('10'))
  fund(account, '200')
  assert (await snapshot(venue)).available_qty('sell', D(100), D(10)) == 10
  fund(account, '199.99')
  with pytest.raises(NotSupported, match='closing order'):
    await snapshot(venue)


@pytest.mark.parametrize(
  ('listed', 'resting', 'long', 'short'),
  [
    ({'maxPositionBaseSize': '30'}, {}, 3000, 3000),
    ({'maxPositionBaseSize': '30'}, {'bidsBaseSize': '4'}, 2600, 3000),
    ({'maxPositionBaseSize': '30'}, {'asksBaseSize': '4'}, 3000, 2600),
    ({'maxPositionBaseSize': '30'}, {'asksBaseSize': '-4'}, 3000, 2600),
    ({'maxPositionBaseSize': '30'}, {'asksBaseSize': '31'}, 3000, 0),
    ({}, {}, 1_000_000, 1_000_000),
  ],
)
async def test_the_largest_position(
  venue: OndoPerpsMarket,
  account: Fake,
  listed: dict[str, Any],
  resting: dict[str, str],
  long: int,
  short: int,
):
  """The market's, or its bracket's, less what rests on each side."""
  listing(account, **listed)
  rest(account, **resting)
  limits = (await snapshot(venue)).limits
  assert (limits.long, limits.short) == (long, short)


async def test_what_is_held_counts_towards_the_largest_position(
  venue: OndoPerpsMarket, account: Fake
):
  """With 4 more bids."""
  listing(account, maxPositionBaseSize='30')
  hold(account, held('10'))
  rest(account, bidsBaseSize='4')
  assert (await snapshot(venue)).limits.long == 1600


async def test_the_bracket_of_the_leverage(venue: OndoPerpsMarket, account: Fake):
  """The largest whose leverage is at least the account's; none allows nothing."""
  brackets = [('100', '10'), ('700', '5'), ('9000', '2')]
  listing(
    account,
    marginInfo=[
      {
        'positionBracketUsd': size,
        'maxLeverage': leverage,
        'maintenanceMarginRate': '0.1',
        'maintenanceAmount': '0',
      }
      for size, leverage in brackets
    ],
  )
  assert (await snapshot(venue)).limits.long == 700
  account.replies['/v1/perps/leverage'] = result([{'market': AAVE, 'leverage': '20'}])
  assert (await snapshot(venue)).limits.long == 0


@pytest.mark.parametrize('listed', [{'tradingState': 'HALTED'}, {'disabled': True}])
async def test_a_market_that_does_not_trade(
  venue: OndoPerpsMarket, account: Fake, listed: dict[str, Any]
):
  """It would refuse the order."""
  listing(account, **listed)
  with pytest.raises(NotSupported, match='not trading'):
    await snapshot(venue)


async def test_an_open_interest_cap(venue: OndoPerpsMarket, account: Fake):
  """What is left of it bounds both sides. At the cap, closing is refused too."""
  listing(account, maxOpenInterestBaseSize='113.08')
  limits = (await snapshot(venue)).limits
  assert (limits.long, limits.short) == (300, 300)
  assert len(account.asked('/v1/perps/contracts')) == 1
  market = await venue.perp.market(AAVE)
  [row] = [
    row
    for row in account.replies['/v1/perps/contracts']['result']
    if row['market'] == AAVE
  ]
  row['openInterest'] = '113.08'
  with pytest.raises(NotSupported, match='open interest'):
    await market.margin()
  account.replies['/v1/perps/contracts'] = result([])
  with pytest.raises(MissingData):
    await market.margin()


@pytest.mark.parametrize(
  ('name', 'rows'), [('orders_summaries', []), ('mark_prices', {}), ('leverage', [])]
)
async def test_a_market_left_out(
  venue: OndoPerpsMarket, account: Fake, name: str, rows: Any
):
  """It is missing data, not zero."""
  account.replies[f'/v1/perps/{name}'] = result(rows)
  with pytest.raises(MissingData):
    await snapshot(venue)


READS = ['balance', 'leverage', 'mark_prices', 'orders_summaries', 'positions']


@pytest.mark.parametrize('ttl', [None, MINUTE])
async def test_requests_of_one_market(
  venue: OndoPerpsMarket, account: Fake, ttl: timedelta | None
):
  """Each answer is asked for once, the position first; then again only without a `ttl`."""
  market = await venue.perp.market(AAVE)
  account.requests.clear()
  await market.margin(ttl=ttl)
  asked = [path.removeprefix('/v1/perps/') for path, _ in account.requests]
  assert (asked[0], sorted(asked)) == ('positions', READS)
  await market.margin(ttl=ttl)
  assert len(account.requests) == (10 if ttl is None else 5)


async def test_requests_of_several_markets(venue: OndoPerpsMarket, account: Fake):
  """One market's: every answer is about the whole account."""
  markets = [await venue.perp.market(id) for id in (AAVE, BNB, BTC)]
  account.requests.clear()
  await asyncio.gather(*(market.margin(ttl=MINUTE) for market in markets))
  asked = [path.removeprefix('/v1/perps/') for path, _ in account.requests]
  assert sorted(asked) == READS


async def test_leverage_that_the_list_leaves_out(venue: OndoPerpsMarket, fake: Fake):
  """It is asked for by market, as `leverage()` always did."""
  answer = fake.answer

  def by_market(path: str, query: dict[str, str]) -> tuple[int, Any]:
    """Only AAVE's own reply has it."""
    if path == '/v1/perps/leverage':
      rows = [{'market': AAVE, 'leverage': '3'}] if query.get('market') == AAVE else []
      return 200, result(rows)
    return answer(path, query)

  fake.answer = by_market
  assert await (await venue.perp.market(AAVE)).leverage() == 3


async def test_the_public_limit_stays_unknown(venue: OndoPerpsMarket, account: Fake):
  """`remaining_position_limit()` asks nothing and answers `None`, as before."""
  market = await venue.perp.market(AAVE)
  account.requests.clear()
  limit = await market.remaining_position_limit()
  assert (limit.long, limit.short, account.requests) == (None, None, [])
