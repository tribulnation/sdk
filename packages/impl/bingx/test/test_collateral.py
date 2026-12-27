"""Positions, collateral and opening capacity, with figures measured on demo trading."""

from datetime import timedelta
from decimal import Decimal

from typing_extensions import Any, Awaitable, Callable, Literal

import pytest

from tribulnation.bingx import BingXMarket
from tribulnation.bingx.market.exchanges import BingXPerpExchange
from tribulnation.sdk.core import MissingData
from tribulnation.sdk.market import PerpCollateral, PerpPosition

from .conftest import Clock, Fake

D = Decimal
CENT = D('0.01')


def position(symbol: str, currency: str = 'USDT', **overrides: Any) -> dict[str, Any]:
  """A cross long."""
  row: dict[str, Any] = {
    'symbol': symbol,
    'currency': currency,
    'positionSide': 'LONG',
    'isolated': False,
    'positionAmt': D(1),
    'avgPrice': D(100),
    'liquidationPrice': D(0),
    'positionValue': D(100),
    'initialMargin': D(10),
    'margin': D(10),
    'unrealizedProfit': D(0),
    'riskRate': D(0),
  }
  return row | overrides


BTC = position(
  'BTC-USDT',
  isolated=True,
  positionAmt=D('0.01'),
  avgPrice=D('47258.7'),
  liquidationPrice=D('45110.2'),
  positionValue=D('472.6'),
  initialMargin=D('23.6294'),
  margin=D('23.6473'),
  unrealizedProfit=D('0.0180'),
  riskRate=D('0.0899'),
)
ETH = position(
  'ETH-USDT',
  isolated=True,
  positionSide='SHORT',
  positionAmt=D('0.2'),
  positionValue=D('304.36'),
  initialMargin=D('15.2182'),
  margin=D('15.2182'),
  riskRate=D('0.0760'),
)


def balance(asset: str, amount: str = '0', **overrides: str) -> dict[str, Any]:
  """A coin's balance, all of it available unless told otherwise."""
  fields = {
    'balance': amount,
    'equity': amount,
    'unrealizedProfit': '0',
    'availableMargin': amount,
    'usedMargin': '0',
    'frozenMargin': '0',
  }
  return {
    'asset': asset,
    **{key: D(value) for key, value in (fields | overrides).items()},
  }


MEASURED = balance(
  'USDT',
  '99999.0595',
  equity='99999.0505',
  unrealizedProfit='-0.0090',
  availableMargin='99960.2120',
  usedMargin='38.8475',
)


def hold(fake: Fake, balances: list[dict[str, Any]], *positions: dict[str, Any]):
  """What the account has."""
  fake.swap_account.balance.return_value = balances
  fake.swap_account.positions.return_value = list(positions)


def multi_assets(fake: Fake):
  """Put the account in multi-assets mode."""
  fake.swap_trade.asset_mode.return_value = {'assetMode': 'multiAssetsMode'}


async def test_positions(fake: Fake):
  """A short is negative; a liquidation price of 0 is none; no row is flat."""
  hold(fake, [], BTC, {**ETH, 'symbol': 'BTC-USDC'})
  assert await fake.perp.perp_position() == PerpPosition(
    size=D('0.01'), entry_price=D('47258.7'), liquidation_price=D('45110.2')
  )
  assert await fake.perp_usdc.perp_position() == PerpPosition(
    size=D('-0.2'), entry_price=D(100)
  )
  hold(fake, [])
  assert await fake.perp.perp_position() == PerpPosition()


@pytest.mark.parametrize(
  ('row', 'free', 'maintenance', 'leverage'),
  [(BTC, '0.0179', '2.1259', '19.99'), (ETH, '0', '1.1566', '20.00')],
)
async def test_an_isolated_position_is_its_own_bucket(
  fake: Fake, row: dict[str, Any], free: str, maintenance: str, leverage: str
):
  """Its figures come from its row alone, in multi-assets mode too."""
  multi_assets(fake)
  hold(fake, [], {**row, 'symbol': 'BTC-USDT'})
  found = await fake.perp.perp_collateral()
  assert (found.equity, found.initial_margin) == (row['margin'], row['initialMargin'])
  assert found.free_collateral == D(free)
  assert round(found.maintenance_margin, 4) == D(maintenance)
  assert round(found.leverage, 2) == D(leverage)
  assert found.margin_mode == 'isolated'
  fake.swap_account.balance.assert_not_awaited()


async def test_an_isolated_position_under_water(fake: Fake):
  """Free collateral is never above equity."""
  hold(fake, [], {**BTC, 'margin': D(-1), 'riskRate': D(2)})
  found = await fake.perp.perp_collateral()
  assert (found.equity, found.free_collateral) == (-1, -1)
  assert (found.maintenance_margin, found.leverage) == (0, 0)


async def test_the_pool_leaves_isolated_margin_out(fake: Fake):
  """A flat market is backed by the pool, whatever isolated positions the others have."""
  hold(fake, [MEASURED, balance('USDC')], {**BTC, 'symbol': 'SOL-USDT'}, ETH)
  pool = PerpCollateral(
    equity=D('99960.2120'),
    free_collateral=D('99960.2120'),
    initial_margin=D(0),
    maintenance_margin=D(0),
    leverage=D(0),
    margin_mode='cross',
  )
  assert await fake.perp.perp_collateral() == pool
  assert await fake.perps.perp_collateral() == pool
  assert await fake.perps.perp_collateral('BTC-USDT') == pool
  assert (await fake.perp_usdc.perp_collateral()).equity == 0


async def test_a_cross_pool(fake: Fake):
  """Cross profit counts, resting orders' money stays in equity, and the pool's risk rate
  is not a position's."""
  usdt = balance(
    'USDT', '1000', availableMargin='880', usedMargin='130', frozenMargin='20'
  )
  long = position('BTC-USDT', unrealizedProfit=D(50), riskRate=D('0.01'))
  short = position(
    'ETH-USDT', positionSide='SHORT', unrealizedProfit=D(-20), riskRate=D('0.01')
  )
  isolated = position('SOL-USDT', isolated=True, margin=D(35), unrealizedProfit=D(5))
  other = position('BTC-USDC', 'USDC', riskRate=D('0.5'))
  hold(fake, [usdt, balance('USDC', '7')], long, short, isolated, other)
  equity = D(1000) - 30 + 30
  assert await fake.perp.perp_collateral() == PerpCollateral(
    equity=equity,
    free_collateral=D(880),
    initial_margin=D(130) - 30 + 20,
    maintenance_margin=equity * CENT,
    leverage=D('0.2'),
    margin_mode='cross',
  )


async def test_a_pool_under_water(fake: Fake):
  """BingX floors free money at 0, and the opening capacity with it."""
  usdt = balance('USDT', '100', availableMargin='0', usedMargin='10')
  hold(fake, [usdt], position('BTC-USDT', unrealizedProfit=D(-120), riskRate=D(1)))
  found = await fake.perp.perp_collateral()
  assert (found.equity, found.free_collateral) == (-20, -20)
  assert (found.maintenance_margin, found.leverage) == (0, 0)
  assert await fake.perp.available_notional() == 0


async def test_cross_positions_with_different_rates(fake: Fake):
  """Then a rate is not the pool's, and any choice could hide risk."""
  cross = [
    position('BTC-USDT', riskRate=D('0.1')),
    position('ETH-USDT', riskRate=D('0.2')),
  ]
  hold(fake, [balance('USDT', '100')], *cross)
  with pytest.raises(NotImplementedError, match='risk rates'):
    await fake.perp.perp_collateral()


async def test_no_balance_is_no_empty_pool(fake: Fake):
  """BingX sends both coins of an empty account."""
  with pytest.raises(MissingData):
    await fake.perp.perp_collateral()


async def test_hedge_legs(fake: Fake):
  """One leg is a position, two have no single size. Cross legs share the pool; isolated
  ones have two buckets."""
  long, short = position('BTC-USDT'), position('BTC-USDT', positionSide='SHORT')
  hold(fake, [balance('USDT', '100')], long, short)
  with pytest.raises(NotImplementedError, match='several positions'):
    await fake.perp.perp_position()
  assert (await fake.perp.perp_collateral()).equity == 100
  long['isolated'] = short['isolated'] = True
  with pytest.raises(NotImplementedError, match='several positions'):
    await fake.perp.perp_collateral()


async def test_the_exchange_answers_for_one_coin(fake: Fake):
  """The coin in use, USDT for an empty account, and no sum of both. One coin's exchange
  has its pool."""
  usdc = BingXPerpExchange(shared=fake.shared, coin='USDC')
  hold(fake, [balance('USDT'), balance('USDC')])
  assert (await fake.perps.perp_collateral()).equity == 0
  hold(fake, [balance('USDT'), balance('USDC', '5')])
  assert (await fake.perps.perp_collateral()).equity == 5
  hold(fake, [balance('USDT', '0.01'), balance('USDC', '5')])
  with pytest.raises(NotImplementedError, match='per market'):
    await fake.perps.perp_collateral()
  assert (await usdc.perp_collateral()).equity == 5
  hold(fake, [balance('USDT'), balance('USDC', '5')], ETH)
  with pytest.raises(NotImplementedError, match='per market'):
    await fake.perps.perp_collateral()


async def test_multi_assets_mode_has_no_pool_figures(fake: Fake):
  """No partial number: everything that reads the pool raises. The id works."""
  multi_assets(fake)
  hold(fake, [balance('USDT', '100'), balance('USDC', '5')], position('BTC-USDT'))
  usdc = BingXPerpExchange(shared=fake.shared, coin='USDC')
  reads: list[Callable[[], Awaitable[object]]] = [
    fake.perp.collateral,
    fake.perp_usdc.perp_collateral,
    fake.perp.available_notional,
    fake.perps.perp_collateral,
    usdc.perp_collateral,
  ]
  for read in reads:
    with pytest.raises(NotImplementedError, match='single-asset mode'):
      await read()
  assert await fake.perp.collateral_id() == 'bingx:perp'
  assert (await fake.perp.perp_position()).size == 1


async def test_collateral_ids(fake: Fake, demo: Fake):
  """The pools of USDT and USDC are apart; demo trading has one and no mode to ask for."""
  assert await fake.perp.collateral_id() == 'bingx:perp.USDT'
  assert await fake.perp_usdc.collateral_id() == 'bingx:perp.USDC'
  fake.swap_trade.asset_mode.assert_awaited_once()
  assert await demo.perp.collateral_id() == 'bingx_testnet:perp'
  demo.swap_trade.asset_mode.assert_not_awaited()


async def test_collateral_ids_resolve(fake: Fake, demo: Fake):
  """Each names the pool that backs its market."""
  hold(fake, [balance('USDT', '100'), balance('USDC', '5')])
  hold(demo, [balance('VST', '7')])
  for venue, market, equity in [
    (fake, fake.perp, 100),
    (fake, fake.perp_usdc, 5),
    (demo, demo.perp, 7),
  ]:
    id = (await market.collateral_id()).removeprefix(f'{market.account_id}:')
    found = await BingXMarket(shared=venue.shared).collateral(id)
    assert found.equity == equity


async def test_demo_money_is_virtual(demo: Fake):
  """The balance is asked for, and found, in `VST`."""
  cross = position('BTC-USDT', 'VST', unrealizedProfit=D(3))
  hold(demo, [balance('VST', '100')], cross)
  assert (await demo.perp.perp_collateral()).equity == 103
  assert (await demo.perps.perp_collateral()).equity == 103
  demo.swap_account.balance.assert_awaited_with('VST')
  demo.swap_trade.asset_mode.assert_not_awaited()


async def test_available_notional(fake: Fake):
  """The pool pays every new margin, also for a contract with an isolated position."""
  hold(fake, [MEASURED], BTC, ETH)
  assert await fake.perp.available_notional() == D('99960.2120') * 10


async def test_leverage(fake: Fake):
  """The lower side, so it never overstates what can be opened."""
  assert await fake.perp.leverage() == 10


async def test_leverage_reads_take_turns(fake: Fake, clock: Clock):
  """BingX allows 5 a second, and callers ask for one per market."""
  for market in [fake.perp, fake.perp_usdc, fake.perp]:
    await market.leverage()
  assert clock.now >= 0.4 - 1e-9


async def test_set_leverage(fake: Fake):
  """In one-way mode, whole numbers only; a shared reading is forgotten, also when the
  outcome is unknown."""
  ttl = timedelta(hours=1)
  assert await fake.perp.leverage(ttl=ttl) == 10
  fake.swap_trade.leverage.return_value |= {'longLeverage': 5, 'shortLeverage': 5}
  assert await fake.perp.leverage(ttl=ttl) == 10
  await fake.perp.set_leverage(D(5))
  fake.swap_trade.set_leverage.assert_awaited_once_with(
    'BTC-USDT', side='BOTH', leverage=5
  )
  assert await fake.perp.leverage(ttl=ttl) == 5
  with pytest.raises(ValueError):
    await fake.perp.set_leverage(D('2.5'))
  fake.swap_trade.set_leverage.assert_awaited_once()


async def test_set_leverage_above_the_maximum(fake: Fake):
  """BingX would accept it and set the maximum, so nothing is sent."""
  with pytest.raises(ValueError, match='125'):
    await fake.perp.set_leverage(D(126))
  fake.swap_trade.set_leverage.assert_not_awaited()
  await fake.perp.set_leverage(D(125))
  fake.swap_trade.set_leverage.assert_awaited_once()


async def test_set_leverage_in_hedge_mode(fake: Fake):
  """Nothing is sent."""
  fake.swap_trade.position_mode.return_value = {'dualSidePosition': True}
  with pytest.raises(NotImplementedError, match='one-way mode'):
    await fake.perp.set_leverage(D(5))
  fake.swap_trade.set_leverage.assert_not_awaited()


@pytest.mark.parametrize('side', ['LONG', 'SHORT'])
async def test_hold(fake: Fake, side: Literal['LONG', 'SHORT']):
  """The opening part of an order holds margin of the pool."""
  hold(fake, [], position('BTC-USDT', positionSide=side))
  held = await fake.perp.hold(qty=D(3), price=D(100))
  assert held.collateral_id == 'bingx:perp.USDT'
  assert held.amount == (30 if side == 'LONG' else 20)
