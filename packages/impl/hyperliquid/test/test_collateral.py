"""Tests for Hyperliquid collateral calculations."""

from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

from typing_extensions import Any, cast

from typed_hyperliquid import Hyperliquid
from typed_hyperliquid.info.clearinghouse_state import (
  ClearinghouseState,
  IsolatedLeverage,
  PerpPosition,
)

from tribulnation.hyperliquid.market.impl.collateral import (
  cross_collateral,
  spot_collateral,
  isolated_collateral,
)
from tribulnation.hyperliquid.market.impl.mixin import PerpMeta, Shared
from tribulnation.hyperliquid.market.perps_market import PerpMarket

TIME = datetime(2026, 3, 20, tzinfo=timezone.utc)
"""Snapshot time; the collateral maths never reads it."""

LEVERAGE: IsolatedLeverage = {
  'type': 'isolated',
  'value': 10,
  'rawUsd': Decimal('-4400'),
}


def cross_state() -> ClearinghouseState:
  """An account state with no open positions, as the client hands it over."""
  return {
    'assetPositions': [],
    'crossMaintenanceMarginUsed': Decimal('100'),
    'crossMarginSummary': {
      'accountValue': Decimal('1000'),
      'totalMarginUsed': Decimal('200'),
      'totalNtlPos': Decimal('3000'),
      'totalRawUsd': Decimal('1000'),
    },
    'marginSummary': {
      'accountValue': Decimal('1000'),
      'totalMarginUsed': Decimal('200'),
      'totalNtlPos': Decimal('3000'),
      'totalRawUsd': Decimal('1000'),
    },
    'time': TIME,
    'withdrawable': Decimal('800'),
  }


def isolated_position(
  *, liquidation_px: Decimal | None = Decimal('45000')
) -> PerpPosition:
  """One isolated BTC long, margined by `LEVERAGE`: worth `rawUsd + positionValue`."""
  return {
    'coin': 'BTC',
    'cumFunding': {
      'allTime': Decimal(0),
      'sinceChange': Decimal(0),
      'sinceOpen': Decimal(0),
    },
    'entryPx': Decimal('50000'),
    'leverage': LEVERAGE,
    'liquidationPx': liquidation_px,
    'marginUsed': Decimal('600'),
    'maxLeverage': 50,
    'positionValue': Decimal('5000'),
    'returnOnEquity': Decimal(0),
    'szi': Decimal('0.1'),
    'unrealizedPnl': Decimal('120'),
  }


def test_cross_collateral_math() -> None:
  """Cross bucket reads straight from the venue summary; every field non-None."""
  c = cross_collateral(
    [cross_state()], spot_total=Decimal('1000'), free_collateral=Decimal('800')
  )
  assert c.equity == Decimal('1000')
  assert c.free_collateral == Decimal('800')
  assert c.initial_margin == Decimal('200')
  assert c.maintenance_margin == Decimal('100')
  assert c.leverage == Decimal('3')  # totalNtlPos / equity
  assert c.margin_mode == 'cross'
  assert c.maintenance_ratio == Decimal('0.1')


def test_cross_collateral_non_positive_equity() -> None:
  """Zero equity => 0 leverage and +Infinity maintenance_ratio (no div-by-zero)."""
  state = cross_state()
  state['crossMarginSummary'] = {
    'accountValue': Decimal(0),
    'totalMarginUsed': Decimal(0),
    'totalNtlPos': Decimal(0),
    'totalRawUsd': Decimal(0),
  }
  c = cross_collateral([state], spot_total=Decimal('0'), free_collateral=Decimal('0'))
  assert c.leverage == Decimal('0')
  assert c.maintenance_ratio == Decimal('Infinity')


def test_cross_collateral_after_an_isolated_move() -> None:
  """An isolated position that gained since the balance was read leaves no negative margin."""
  state = cross_state()
  state['assetPositions'] = [{'type': 'oneWay', 'position': isolated_position()}]
  c = cross_collateral(
    [state], spot_total=Decimal('1000'), free_collateral=Decimal('405')
  )
  assert c.equity == c.free_collateral == Decimal('400')
  assert c.initial_margin == Decimal(0)


def test_isolated_collateral_math() -> None:
  """Isolated bucket: equity=marginUsed, im=positionValue/leverage, mm=positionValue/(2*maxLev)."""
  i = isolated_collateral(isolated_position(), LEVERAGE)
  assert i.equity == Decimal('600')
  assert i.initial_margin == Decimal('500')  # 5000 / 10
  assert i.free_collateral == Decimal('100')
  assert i.maintenance_margin == Decimal('50')  # 5000 / (2 * 50)
  assert i.leverage == Decimal('10')
  assert i.margin_mode == 'isolated'


def test_isolated_collateral_without_a_liquidation_price() -> None:
  """A position the venue reports no `liquidationPx` for still yields a bucket.

  The maintenance margin is reconstructed from `positionValue` and `maxLeverage`,
  never back-solved from `liquidationPx`, so a null one changes nothing.
  """
  i = isolated_collateral(isolated_position(liquidation_px=None), LEVERAGE)
  assert i.equity == Decimal('600')
  assert i.maintenance_margin == Decimal('50')


def test_spot_collateral_free_is_total_minus_hold() -> None:
  spot_state: dict[str, Any] = {
    'balances': [
      {'coin': 'HYPE', 'token': 150, 'total': '5', 'hold': '0'},
      {'coin': 'USDC', 'token': 0, 'total': '16254', 'hold': '10771'},
    ],
    # Nets out maintenance margin only; must not be used as opening capacity.
    'tokenToAvailableAfterMaintenance': [[0, '10885']],
  }
  assert spot_collateral(spot_state, 0) == (Decimal('16254'), Decimal('5483'))
  assert spot_collateral(spot_state, 7) == (Decimal(0), Decimal(0))


def market(coin: str = 'ETH') -> tuple[PerpMarket, AsyncMock]:
  """A USDC perpetual of a unified account with 1000 USDC, 700 of it held.

  It has a cross pool of 100 of maintenance margin on the default dex and another on
  `xyz`, which share the USDC, 600 of isolated margin on `BTC`, and a USDH dex.
  """
  states: dict[str | None, ClearinghouseState] = {
    None: {
      **cross_state(),
      'assetPositions': [{'type': 'oneWay', 'position': isolated_position()}],
    },
    'xyz': cross_state(),
    'usdh': cross_state(),
  }

  async def state(*, user: str, dex: str | None = None) -> ClearinghouseState:
    """One dex's state."""
    return states[dex or None]

  def meta(name: str, token: int) -> dict[str, Any]:
    """A dex of one coin."""
    return {'universe': [{'name': name}], 'collateralToken': token}

  clearinghouse_state = AsyncMock(side_effect=state)
  info = SimpleNamespace(
    user_abstraction=AsyncMock(return_value='unifiedAccount'),
    perp_meta_and_asset_ctxs=AsyncMock(return_value=(meta('BTC', 0), [])),
    all_perp_metas=AsyncMock(
      return_value=[
        meta('BTC', 0),
        meta('xyz:GOLD', 0),
        meta('usdh:GOLD', 360),
        {'universe': [], 'collateralToken': 0},
      ]
    ),
    clearinghouse_state=clearinghouse_state,
    spot_clearinghouse_state=AsyncMock(
      return_value={
        'balances': [
          {'coin': 'USDC', 'token': 0, 'total': Decimal(1000), 'hold': Decimal(700)}
        ]
      }
    ),
  )
  shared = Shared(
    client=cast(Hyperliquid, SimpleNamespace(info=info)), maybe_address='0x' + '1' * 40
  )
  asset = cast(PerpMeta, {'asset_idx': 0, 'asset_meta': {'name': coin}})
  return PerpMarket(shared=shared, dex=None, meta=asset), clearinghouse_state


async def test_cross_pool_spans_the_dexes_of_its_token() -> None:
  """The dexes that share the token add up, and isolated margin is not in the pool."""
  m, clearinghouse_state = market()
  c = await m.perp_collateral()
  assert c.equity == Decimal(400)  # 1000 - 600 isolated
  assert c.maintenance_margin == Decimal(200)  # the default dex and xyz, not usdh
  assert c.maintenance_ratio == Decimal('0.5')
  assert c.free_collateral == Decimal(300)
  assert c.initial_margin == Decimal(100)
  assert c.leverage == Decimal(15)  # 2 * 3000 / 400
  read = [
    call.kwargs.get('dex') or None for call in clearinghouse_state.await_args_list
  ]
  assert set(read) == {None, 'xyz'}


async def test_isolated_position_keeps_its_own_bucket() -> None:
  """A market held isolated reports the position's bucket, not the pool."""
  m, _ = market('BTC')
  c = await m.perp_collateral()
  assert c.margin_mode == 'isolated'
  assert c.equity == Decimal(600)
  assert c.maintenance_ratio == Decimal(50) / Decimal(600)
