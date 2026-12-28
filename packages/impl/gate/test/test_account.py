"""Balances, positions, margin, leverage, limits and fees."""

from decimal import Decimal

import pytest
from typing_extensions import Any
from typed_gate.core.envelope import error as gate_error
from tribulnation.sdk.core import ApiError, MissingData
from tribulnation.sdk.market import (
  Balance,
  Fees,
  PerpCollateral,
  PerpMarket,
  PerpPosition,
  SpotMarket,
)
from tribulnation.gate import GateMarket

from .fakes import FUTURES, POSITION, Answers, Api, without

NO_ACCOUNT = gate_error('USER_NOT_FOUND', 'why', status=400)


async def test_balances(venue: GateMarket, spot: SpotMarket, api: Api):
  """What orders lock is in the total. A currency without a row was never held."""
  api('account.unified.mode', Answers({'mode': 'classic'}))
  row: dict[str, Any] = {
    'currency': 'USDT',
    'available': Decimal(7),
    'locked': Decimal(3),
  }
  accounts = api('spot.accounts', Answers([row]))
  balances = await spot.balances()
  assert balances.quote == Balance(total=Decimal(10), free=Decimal(7))
  assert balances.base == Balance(total=Decimal(0), free=Decimal(0))
  exchange = await venue.spot_exchange('spot')
  assert await exchange.balance('USDT') == balances.quote
  accounts.rows = [without(row, 'locked')]
  with pytest.raises(MissingData):
    await spot.balances()


@pytest.mark.parametrize('mode', ['single_currency', 'multi_currency', 'portfolio'])
async def test_balances_of_a_unified_account(spot: SpotMarket, api: Api, mode: str):
  """They would include loans."""
  api('account.unified.mode', Answers({'mode': mode}))
  accounts = api('spot.accounts', Answers([]))
  with pytest.raises(NotImplementedError, match=mode):
    await spot.balances()
  assert accounts.calls == []


async def test_balances_in_an_unknown_mode(spot: SpotMarket, api: Api):
  """Without the mode, they are not trusted."""
  api('account.unified.mode', Answers({}))
  with pytest.raises(MissingData):
    await spot.balances()


async def test_a_position(perp: PerpMarket, positions: Answers):
  """In base units, negative when short."""
  assert await perp.perp_position() == PerpPosition(
    size=Decimal('-0.05'),
    entry_price=Decimal(40000),
    liquidation_price=Decimal(90000),
  )
  assert positions.calls == [{'args': ('usdt',)}]
  positions.rows = [{**POSITION, 'liq_price': Decimal(0)}]
  assert (await perp.perp_position()).liquidation_price is None


@pytest.mark.parametrize(
  'rows',
  [[], [{**POSITION, 'size': Decimal(0)}], [{**POSITION, 'contract': 'ETH_USDT'}]],
)
async def test_no_position(perp: PerpMarket, positions: Answers, rows: Any):
  """Flat, also when Gate still lists the contract."""
  positions.rows = rows
  assert await perp.perp_position() == PerpPosition()


@pytest.mark.parametrize('sign', [1, -1])
async def test_a_hedged_position(perp: PerpMarket, positions: Answers, sign: int):
  """Both sides are added up, whichever sign Gate gives to the short one."""
  positions.rows = [
    {
      **POSITION,
      'mode': 'dual_long',
      'size': Decimal(8),
      'entry_price': Decimal(41000),
    },
    {**POSITION, 'mode': 'dual_short', 'size': Decimal(3 * sign)},
  ]
  assert await perp.perp_position() == PerpPosition(
    size=Decimal('0.05'), entry_price=Decimal(41000)
  )


@pytest.mark.parametrize('field', ['size', 'entry_price'])
async def test_a_position_with_a_field_missing(
  perp: PerpMarket, positions: Answers, field: str
):
  """A position without a size is not flat."""
  positions.rows = [without(POSITION, field)]
  with pytest.raises(MissingData) as caught:
    await perp.perp_position()
  assert caught.value.field == field


async def test_no_futures_account(
  venue: GateMarket, perp: PerpMarket, futures: Answers, positions: Answers
):
  """Flat, and without collateral, before the first deposit."""
  futures.rows = positions.rows = NO_ACCOUNT
  assert await perp.perp_position() == PerpPosition()
  zero = Decimal(0)
  collateral = PerpCollateral(
    equity=zero,
    free_collateral=zero,
    initial_margin=zero,
    maintenance_margin=zero,
    leverage=zero,
    margin_mode='cross',
  )
  assert await perp.perp_collateral() == collateral
  assert await (await venue.perp_exchange('perp')).perp_collateral() == collateral


async def test_other_errors_are_not_an_empty_account(
  perp: PerpMarket, futures: Answers, positions: Answers
):
  """Gate failing is not the same as having nothing."""
  positions.rows = gate_error('INTERNAL', 'why', status=500)
  with pytest.raises(ApiError):
    await perp.perp_position()
  futures.rows = positions.rows
  with pytest.raises(ApiError):
    await perp.perp_collateral()


async def test_cross_collateral(
  venue: GateMarket, perp: PerpMarket, futures: Answers, positions: Answers
):
  """The pool: the leverage counts every cross position, and no isolated one."""
  other: dict[str, Any] = {**POSITION, 'contract': 'ETH_USDT', 'value': Decimal(500)}
  isolated: dict[str, Any] = {
    **other,
    'contract': 'SOL_USDT',
    'pos_margin_mode': 'isolated',
  }
  positions.rows = [POSITION, other, isolated]
  collateral = PerpCollateral(
    equity=Decimal(1000),
    free_collateral=Decimal(700),
    initial_margin=Decimal(200),
    maintenance_margin=Decimal(50),
    leverage=Decimal(3),
    margin_mode='cross',
  )
  assert await perp.perp_collateral() == collateral
  exchange = await venue.perp_exchange('perp')
  assert await exchange.perp_collateral() == collateral
  assert await exchange.perp_collateral('BTC_USDT') == collateral


async def test_a_pool_that_is_overdrawn(
  perp: PerpMarket, futures: Answers, positions: Answers
):
  """Nothing is free, and any position is infinitely leveraged."""
  futures.rows = {
    **FUTURES,
    'cross_available': Decimal(-1),
    'cross_margin_balance': Decimal(0),
  }
  collateral = await perp.perp_collateral()
  assert collateral.free_collateral == 0
  assert collateral.leverage == Decimal('Infinity')


async def test_isolated_collateral(
  perp: PerpMarket, futures: Answers, positions: Answers
):
  """The position's own margin, with its loss."""
  positions.rows = [{**POSITION, 'pos_margin_mode': 'isolated'}]
  assert await perp.perp_collateral() == PerpCollateral(
    equity=Decimal(200),
    free_collateral=Decimal(75),
    initial_margin=Decimal(125),
    maintenance_margin=Decimal(20),
    leverage=Decimal('12.5'),
    margin_mode='isolated',
  )


@pytest.mark.parametrize(
  'field',
  [
    'cross_margin_balance',
    'cross_available',
    'cross_initial_margin',
    'cross_maintenance_margin',
  ],
)
async def test_a_pool_with_a_figure_missing(
  perp: PerpMarket, futures: Answers, positions: Answers, field: str
):
  """Missing is not 0."""
  futures.rows = without(FUTURES, field)
  with pytest.raises(MissingData) as caught:
    await perp.perp_collateral()
  assert caught.value.field == field


async def test_modes_without_collateral(
  venue: GateMarket, perp: PerpMarket, api: Api, positions: Answers
):
  """What depends on the mode raises. A position is read in every one."""
  api('futures.accounts', Answers({**FUTURES, 'margin_mode': 1}))
  exchange = await venue.perp_exchange('perp')
  for call in (
    perp.perp_collateral,
    perp.leverage,
    perp.available_notional,
    perp.remaining_position_limit,
    perp.collateral_id,
    exchange.perp_collateral,
    lambda: perp.set_leverage(Decimal(5)),
  ):
    with pytest.raises(NotImplementedError, match='multi-currency'):
      await call()
  assert (await perp.perp_position()).size == Decimal('-0.05')


async def test_collateral_ids(spot: SpotMarket, perp: PerpMarket, futures: Answers):
  """A classic account keeps both balances apart."""
  assert await perp.collateral_id() == 'gate:perp'
  ids = await spot.collateral_ids()
  assert (ids.base, ids.quote) == ('gate:spot:BTC', 'gate:spot:USDT')


async def test_fees(spot: SpotMarket, perp: PerpMarket, api: Api):
  """The account's own, a rebate negative, reused until asked again."""
  rates = {'maker_fee': Decimal('-0.0001'), 'taker_fee': Decimal('0.0005')}
  pair = api('spot.batch_fee', Answers({'BTC_USDT': rates}))
  contract = api('futures.fee', Answers({'BTC_USDT': rates}))
  expected = Fees.symmetric(maker=Decimal('-0.0001'), taker=Decimal('0.0005'))
  for market in (spot, perp):
    assert await market.fees() == await market.fees() == expected
    await market.fees(refetch=True)
  assert pair.calls == [{'args': ('BTC_USDT',)}] * 2
  assert contract.calls == [{'args': ('usdt',), 'contract': 'BTC_USDT'}] * 2


@pytest.mark.parametrize('rates', [{}, {'BTC_USDT': {'maker_fee': Decimal(0)}}])
async def test_missing_fees(spot: SpotMarket, api: Api, rates: Any):
  """They are not 0."""
  api('spot.batch_fee', Answers(rates))
  with pytest.raises(MissingData):
    await spot.fees()
