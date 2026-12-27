"""Fees, position, leverage and capacity, through the public API and the fake venue."""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

import pytest
from tribulnation.gtrade import GTradeMarket
from tribulnation.gtrade.market.markets import GTradePerpMarket
from tribulnation.sdk.core import ApiError, AuthError, LeverageNotSet, MissingData
from tribulnation.sdk.market import Fees, PerpCollateral, PerpPosition, TradingMarkets

from .conftest import Venue
from .rows import (
  MARKET,
  Row,
  TRADER,
  account,
  collaterals,
  market,
  open_interest,
  pair_interest,
  position,
  price,
)


ACCOUNT = f'/account/{TRADER}'
POSITIONS = f'/account/{TRADER}/positions'
COLLATERALS = '/trading-variables/collaterals'


@dataclass(frozen=True)
class Markets(TradingMarkets):
  """The SDK's lookup over one account, `main`."""

  gtrade: GTradeMarket

  async def venue(self, id: str, /) -> GTradeMarket:
    """The account's venue."""
    assert id == 'main'
    return self.gtrade

  async def venues(self) -> Sequence[str]:
    """Its key."""
    return ['main']


async def btc(venue: Venue) -> GTradePerpMarket:
  """BTC/USD, read with the trader's API key."""
  return await venue.reader().perp.market(MARKET)


@pytest.mark.parametrize(
  ('tier', 'skipped', 'rate'),
  [
    (None, False, '0.00035'),
    ('0.8', False, '0.00028'),
    ('0.8', True, '0.00035'),
  ],
)
async def test_fees_take_the_tier_unless_the_pair_skips_it(
  venue: Venue, tier: str | None, skipped: bool, rate: str
):
  """One rate for every side: gTrade has no maker."""
  venue.answer('GET', ACCOUNT, account(fee_tier=tier))
  venue.answer('GET', COLLATERALS, collaterals(skip_fee_tier=skipped))
  async with await btc(venue) as perp:
    expected = Fees.symmetric(maker=Decimal(rate), taker=Decimal(rate))
    assert await perp.fees() == expected
    await perp.fees()
    assert len(venue.requests('GET', COLLATERALS)) == 1
    await perp.fees(refetch=True)
    assert len(venue.requests('GET', COLLATERALS)) == 2


async def test_fees_are_refused_when_closing_costs_another_rate(venue: Venue):
  """The SDK has no place for a second rate."""
  rates: Row = {
    'openFeeRate': '0.00035',
    'closeFeeRate': '0.0005',
    'minPositionSizeUsd': '285.715',
  }
  venue.answer('GET', '/markets', {'data': [market(fees=rates)]})
  venue.answer('GET', ACCOUNT, account())
  venue.answer('GET', COLLATERALS, collaterals())
  async with await btc(venue) as perp:
    with pytest.raises(ApiError, match='different fee rates'):
      await perp.fees()


async def test_one_trade_is_the_position(venue: Venue):
  """Another market's trade is left out."""
  other = position(id='2', market='ETH/USD', side='long')
  venue.answer('GET', POSITIONS, {'data': [other, position(side='short')]})
  async with await btc(venue) as perp:
    held = await perp.perp_position()
    assert held == PerpPosition(
      size=Decimal('-0.001'),
      entry_price=Decimal('74950.1'),
      liquidation_price=Decimal('68204.6'),
    )
    assert await perp.position() == held


async def test_trades_on_one_side_add_up(venue: Venue):
  """Each is liquidated on its own, so there is no single liquidation price."""
  rows = [
    position(size='0.001', entryPrice='70000'),
    position(id='2', size='0.003', entryPrice='74000'),
  ]
  venue.answer('GET', POSITIONS, {'data': rows})
  async with await btc(venue) as perp:
    assert await perp.perp_position() == PerpPosition(
      size=Decimal('0.004'), entry_price=Decimal('73000'), liquidation_price=None
    )


async def test_no_trade_is_flat(venue: Venue):
  """An empty list is an answer."""
  venue.answer('GET', POSITIONS, {'data': []})
  async with await btc(venue) as perp:
    assert await perp.perp_position() == PerpPosition()


@pytest.mark.parametrize(
  ('second', 'reason'),
  [
    (position(id='2', side='short'), 'long and short'),
    (position(id='2', collateralSymbol='WETH'), 'not margined in USDC'),
  ],
)
async def test_a_position_the_sdk_cannot_express_raises(
  venue: Venue, second: Row, reason: str
):
  """A net would hide two trades, each with its own liquidation."""
  venue.answer('GET', POSITIONS, {'data': [position(), second]})
  async with await btc(venue) as perp:
    with pytest.raises(NotImplementedError, match=reason):
      await perp.perp_position()


async def test_a_venue_that_is_not_ready_is_not_a_flat_account(venue: Venue):
  """`NOT_READY` raises."""
  venue.refuse('GET', POSITIONS, 'NOT_READY', status=503)
  async with await btc(venue) as perp:
    with pytest.raises(ApiError):
      await perp.perp_position()


async def test_account_reads_need_a_key(venue: Venue):
  """A public client has the address but cannot read the account."""
  async with await venue.public().perp.market(MARKET) as perp:
    with pytest.raises(AuthError, match='api_key'):
      await perp.perp_position()


async def test_leverage_is_what_was_set(venue: Venue):
  """In memory, per market."""
  async with venue.reader() as gtrade:
    perp = await gtrade.perp.market(MARKET)
    with pytest.raises(LeverageNotSet):
      await perp.leverage()
    await perp.set_leverage(Decimal('12.345'))
    assert await perp.leverage() == Decimal('12.345')
    assert await (await gtrade.perp.market(MARKET)).leverage() == Decimal('12.345')
    eth = await gtrade.perp.market('arbitrum-usdc:ETH/USD')
    with pytest.raises(LeverageNotSet):
      await eth.leverage()


@pytest.mark.parametrize('value', ['0', '1', '200.001', '10.0001', 'NaN', 'Infinity'])
async def test_leverage_the_market_does_not_take_is_refused(venue: Venue, value: str):
  """Neither rounded nor clamped, and the last one stays."""
  async with await btc(venue) as perp:
    await perp.set_leverage(Decimal(10))
    with pytest.raises(ValueError, match='leverage'):
      await perp.set_leverage(Decimal(value))
    assert await perp.leverage() == 10


@pytest.mark.parametrize(
  ('balance', 'allowance', 'notional'),
  [('100', '1000', '500'), ('100', '40', '200'), ('100', '0', '0')],
)
async def test_available_notional_is_what_the_venue_may_spend(
  venue: Venue, balance: str, allowance: str, notional: str
):
  """The smaller of balance and allowance, at the leverage."""
  venue.answer('GET', ACCOUNT, account(balance, allowance))
  async with await btc(venue) as perp:
    with pytest.raises(LeverageNotSet):
      await perp.available_notional()
    await perp.set_leverage(Decimal(5))
    assert await perp.available_notional() == Decimal(notional)


async def test_a_close_holds_nothing(venue: Venue):
  """Not even with no leverage set, as after a restart; an open holds its collateral."""
  venue.answer('GET', POSITIONS, {'data': [position()]})
  async with await btc(venue) as perp:
    close = await perp.hold(qty=Decimal('-0.001'), price=Decimal(80000))
    assert close.amount == 0
    assert close.collateral_id == await perp.collateral_id() == 'gtrade:arbitrum-usdc'
    with pytest.raises(LeverageNotSet):
      await perp.hold(qty=Decimal('0.001'), price=Decimal(80000))
    await perp.set_leverage(Decimal(10))
    assert (await perp.hold(qty=Decimal('-0.001'), price=Decimal(80000))).amount == 0
    assert (await perp.hold(qty=Decimal('0.001'), price=Decimal(80000))).amount == 8


@pytest.mark.parametrize(
  ('balance', 'allowance', 'usable'),
  [('100', '1000', '100'), ('100', '40', '40'), ('100', '0', '0')],
)
async def test_the_collateral_id_resolves_to_the_spendable_usdc(
  venue: Venue, balance: str, allowance: str, usable: str
):
  """Through the SDK's own lookup. An open trade changes nothing: its collateral has left
  the wallet, and its market has no bucket to show."""
  venue.answer('GET', ACCOUNT, account(balance, allowance))
  venue.answer('GET', POSITIONS, {'data': [position()]})
  gtrade = GTradeMarket(shared=venue.shared(api_key='gk_test', account_id='main'))
  async with gtrade:
    sdk = Markets(gtrade)
    id = await sdk.collateral_id(f'main:arbitrum-usdc:{MARKET}')
    assert id == 'main:arbitrum-usdc'
    assert await sdk.collateral(id) == PerpCollateral(
      equity=Decimal(usable),
      free_collateral=Decimal(usable),
      initial_margin=Decimal(0),
      maintenance_margin=Decimal(0),
      leverage=Decimal(0),
      margin_mode='cross',
    )
    with pytest.raises(NotImplementedError, match='every trade on its own'):
      await sdk.perp_collateral(f'main:arbitrum-usdc:{MARKET}')


def interest(**changes: str) -> Row:
  """1 and 2 USDC of old open interest, 0.5 and 0.25 BTC of new, under a cap of 100000."""
  scaled = {'long': '10000000000', 'short': '20000000000', 'max': '1000000000000000'}
  tokens: Row = {
    'oiLongToken': '500000000000000000',
    'oiShortToken': '250000000000000000',
  }
  return {**pair_interest(**{**scaled, **changes}), 'token': tokens}


@pytest.mark.parametrize(
  ('pair', 'group', 'long', 'short'),
  [
    # 100000 - 1 - 0.5 x 74504, and 100000 - 2 - 0.25 x 74504
    (interest(), None, '62747', '81372'),
    # the group leaves 60000 - 10000 to longs, and more than the pair to shorts
    (
      interest(),
      open_interest(long='100000000000000', short='0', max='600000000000000'),
      '50000',
      '60000',
    ),
    # a group without a cap
    (interest(), open_interest(long='5', short='5', max='0'), '62747', '81372'),
    (interest(max='100000000000000'), None, '0', '0'),
  ],
)
async def test_the_caps_leave_room_on_each_side(
  venue: Venue, pair: Row, group: Row | None, long: str, short: str
):
  """The smaller of the pair's and its group's, and never below zero."""
  venue.answer('GET', COLLATERALS, collaterals(interests=[pair], group=group))
  async with await btc(venue) as perp:
    room = await perp.remaining_position_limit()
  assert (room.long, room.short) == (Decimal(long), Decimal(short))


async def test_the_room_needs_a_mark_price(venue: Venue):
  """New open interest is counted at it."""
  venue.answer('GET', COLLATERALS, collaterals())
  venue.answer('GET', '/prices', {'data': [price('ETH/USD')]})
  async with await btc(venue) as perp:
    with pytest.raises(MissingData) as error:
      await perp.remaining_position_limit()
  assert (error.value.market_id, error.value.field) == (MARKET, 'mark')
