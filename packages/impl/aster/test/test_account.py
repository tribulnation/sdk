"""Spot balances, perpetual collateral buckets, notional caps and open interest.

Fixtures follow mainnet payload shapes observed on 2026-10-08, with invented values.
"""

from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock
from typing_extensions import Any

import pytest
from typed_aster.futures.account.info_with_join_margin import InfoWithJoinMargin
from typed_aster.futures.account.multi_assets_margin import MultiAssetsMargin
from typed_aster.futures.market.exchange_info import ExchangeInfoEndpoint
from typed_aster.futures.market.funding_info import FundingInfoEndpoint
from typed_aster.futures.market.open_interest import OpenInterestEndpoint
from typed_aster.futures.market.premium_index import PremiumIndex
from typed_aster.futures.market.remaining_openable_notional_value import (
  RemainingOpenableNotionalValue,
)
from typed_aster.futures.position.risk import Risk
from typed_aster.spot.account.info import Info as SpotInfo
from typed_aster.spot.market.exchange_info import ExchangeInfo as SpotExchangeInfo
from tribulnation.aster import AsterMarket
from tribulnation.aster.market import exchanges
from tribulnation.aster.market.exchanges import SpotExchange
from tribulnation.aster.market.markets import (
  PerpMarket,
  SpotMarket,
  isolated_collateral,
  joint_collateral,
)
from tribulnation.sdk.core import ApiError, MissingData, NetworkError
from tribulnation.sdk.market import (
  Balance,
  PerpCollateral,
  PerpPosition,
  RemainingPositionLimit,
  SpotBalances,
  SpotCollateralIds,
)

TIME = datetime(2026, 10, 8, tzinfo=timezone.utc)


def pair(symbol: str = 'ASTERUSDT') -> dict[str, Any]:
  """A native spot pair with the filters `rules` maps."""
  return {
    'symbol': symbol,
    'status': 'TRADING',
    'baseAsset': symbol.removesuffix('USDT'),
    'quoteAsset': 'USDT',
    'filters': [
      {
        'filterType': 'PRICE_FILTER',
        'tickSize': Decimal('0.0001'),
        'minPrice': Decimal('0.0001'),
        'maxPrice': Decimal(1000),
      },
      {
        'filterType': 'LOT_SIZE',
        'stepSize': Decimal('0.01'),
        'minQty': Decimal('0.01'),
        'maxQty': Decimal(100000),
      },
    ],
  }


def spot_market(monkeypatch: pytest.MonkeyPatch, *, mainnet: bool = True) -> SpotMarket:
  """A spot market over a credential-free client with its pair cached."""
  monkeypatch.setattr(
    SpotExchangeInfo, 'exchange_info', AsyncMock(return_value={'symbols': [pair()]})
  )
  shared = AsterMarket.new(public=True, mainnet=mainnet).shared
  return SpotMarket(shared=shared, symbol='ASTERUSDT')


def spot_info(*balances: tuple[str, str, str]) -> dict[str, Any]:
  """A spot `account.info` payload with the given free and locked balances."""
  return {
    'feeTier': 0,
    'canTrade': True,
    'canDeposit': True,
    'canWithdraw': True,
    'canBurnAsset': True,
    'updateTime': TIME,
    'balances': [
      {'asset': asset, 'free': Decimal(free), 'locked': Decimal(locked)}
      for asset, free, locked in balances
    ],
  }


async def test_spot_balances_are_free_plus_locked(monkeypatch: pytest.MonkeyPatch):
  """Each balance totals free plus locked in orders; free is the free part."""
  market = spot_market(monkeypatch)
  info = spot_info(('ASTER', '10', '2.5'), ('USDT', '100', '40'), ('USDC', '7', '0'))
  monkeypatch.setattr(SpotInfo, 'info', AsyncMock(return_value=info))
  assert await market.balances() == SpotBalances(
    base=Balance(total=Decimal('12.5'), free=Decimal(10)),
    quote=Balance(total=Decimal(140), free=Decimal(100)),
  )
  exchange = SpotExchange(shared=market.shared)
  assert await exchange.balance('USDC') == Balance(total=Decimal(7), free=Decimal(7))


async def test_unlisted_spot_assets_hold_zero(monkeypatch: pytest.MonkeyPatch):
  """The venue lists only assets with a balance."""
  market = spot_market(monkeypatch)
  monkeypatch.setattr(SpotInfo, 'info', AsyncMock(return_value=spot_info()))
  zero = Balance(total=Decimal(0), free=Decimal(0))
  assert await market.balances() == SpotBalances(base=zero, quote=zero)


async def test_testnet_spot_balances_raise(monkeypatch: pytest.MonkeyPatch):
  """Testnet account information omits funded balances; zero would mislead."""
  market = spot_market(monkeypatch, mainnet=False)
  info = AsyncMock(return_value=spot_info())
  monkeypatch.setattr(SpotInfo, 'info', info)
  exchange = SpotExchange(shared=market.shared)
  for method in (market.balances, lambda: exchange.balance('USDT')):
    with pytest.raises(NotImplementedError, match='testnet'):
      await method()
  assert info.await_count == 0


async def test_spot_and_futures_wallets_have_separate_collateral_ids(
  monkeypatch: pytest.MonkeyPatch,
):
  """Spot reserves on its assets' IDs, perpetuals on the futures wallet (ADR 0051)."""
  market = spot_market(monkeypatch)
  rules = await market.rules()
  assert (rules.base, rules.quote) == ('ASTER', 'USDT')
  assert await market.collateral_ids() == SpotCollateralIds(
    base='aster:spot:ASTER', quote='aster:spot:USDT'
  )
  assert await perp().collateral_id() == 'aster:perp'


async def test_spot_fee_asset_depends_on_the_fill(monkeypatch: pytest.MonkeyPatch):
  """Buys pay in the base asset and sells in the quote asset (ADR 0028)."""
  rules = await spot_market(monkeypatch).rules()
  assert rules.fee_asset is None and rules.tick_size == Decimal('0.0001')


def position(symbol: str, **fields: Any) -> Any:
  """One flat one-way cross row of the join-margin account view."""
  row: dict[str, Any] = {
    'symbol': symbol,
    'initialMargin': Decimal(0),
    'maintMargin': Decimal(0),
    'unrealizedProfit': Decimal(0),
    'positionInitialMargin': Decimal(0),
    'openOrderInitialMargin': Decimal(0),
    'leverage': 5,
    'isolated': False,
    'entryPrice': Decimal(0),
    'maxNotional': Decimal(1000000),
    'positionSide': 'BOTH',
    'positionAmt': Decimal(0),
    'notional': Decimal(0),
    'isolatedWallet': Decimal(0),
    'updateTime': TIME,
  }
  row.update(fields)
  return row


def asset(name: str, **fields: str) -> Any:
  """One margin asset's row, by default with the figures of the totals of `account`."""
  row: dict[str, Any] = {
    'asset': name,
    'walletBalance': Decimal(980),
    'unrealizedProfit': Decimal(20),
    'marginBalance': Decimal(1000),
    'maintMargin': Decimal(30),
    'initialMargin': Decimal(150),
    'availableBalance': Decimal(800),
  }
  row.update({k: Decimal(v) for k, v in fields.items()})
  return row


def account(*positions: Any, assets: list[Any] | None = None, **totals: str) -> Any:
  """A join-margin account view with invented totals."""
  row: dict[str, Any] = {
    'feeTier': 0,
    'canTrade': True,
    'canDeposit': True,
    'canWithdraw': True,
    'updateTime': TIME,
    'totalInitialMargin': Decimal(150),
    'totalMaintMargin': Decimal(30),
    'totalWalletBalance': Decimal(980),
    'totalUnrealizedProfit': Decimal(20),
    'totalMarginBalance': Decimal(1000),
    'totalPositionInitialMargin': Decimal(150),
    'totalOpenOrderInitialMargin': Decimal(0),
    'totalCrossWalletBalance': Decimal(980),
    'totalCrossUnPnl': Decimal(20),
    'availableBalance': Decimal(800),
    'maxWithdrawAmount': Decimal(800),
    'assets': [asset('USDT')],
    'positions': list(positions),
  }
  row.update({k: Decimal(v) for k, v in totals.items()})
  if assets:
    row['assets'] = assets
  return row


LONG = position(
  'BTCUSDT',
  positionAmt=Decimal('0.01'),
  notional=Decimal(1200),
  initialMargin=Decimal(120),
  maintMargin=Decimal(24),
)
SHORT = position(
  'ETHUSDT',
  positionAmt=Decimal('-0.1'),
  notional=Decimal(-300),
  initialMargin=Decimal(30),
  maintMargin=Decimal(6),
)


def test_cross_bucket_uses_join_margin_totals():
  """Equity, margins and free balance are the account totals; notional is unsigned."""
  assert joint_collateral(account(LONG, SHORT, position('SOLUSDT'))) == PerpCollateral(
    equity=Decimal(1000),
    free_collateral=Decimal(800),
    initial_margin=Decimal(150),
    maintenance_margin=Decimal(30),
    leverage=Decimal('1.5'),
    margin_mode='cross',
  )


def test_cross_bucket_excludes_isolated_positions():
  """An isolated position's own margin and requirements leave the cross bucket."""
  isolated = position(
    'SOLUSDT',
    isolated=True,
    positionAmt=Decimal(2),
    notional=Decimal(500),
    isolatedWallet=Decimal(110),
    unrealizedProfit=Decimal(-10),
    initialMargin=Decimal(50),
    maintMargin=Decimal(5),
  )
  bucket = joint_collateral(
    account(LONG, isolated, totalInitialMargin='170', totalMaintMargin='29')
  )
  assert (bucket.equity, bucket.initial_margin, bucket.maintenance_margin) == (
    Decimal(900),
    Decimal(120),
    Decimal(24),
  )
  assert bucket.leverage == Decimal(1200) / Decimal(900)
  assert isolated_collateral(isolated) == PerpCollateral(
    equity=Decimal(100),
    free_collateral=Decimal(50),
    initial_margin=Decimal(50),
    maintenance_margin=Decimal(5),
    leverage=Decimal(5),
    margin_mode='isolated',
  )


def test_buckets_match_venue_figures_with_live_isolated_shape():
  """Testnet-observed shape: the buckets match the venue's own cross and isolated figures.

  The account's wallet total includes the isolated wallet, while
  `totalCrossWalletBalance` and `totalCrossUnPnl` exclude it; `positionRisk` reports the
  isolated equity as `isolatedMargin`. Amounts are scaled stand-ins, not account data.
  """
  isolated = position(
    'BTCUSDT',
    isolated=True,
    positionAmt=Decimal('0.001'),
    notional=Decimal(80),
    isolatedWallet=Decimal(6),
    unrealizedProfit=Decimal('0.05'),
    initialMargin=Decimal(4),
    positionInitialMargin=Decimal(4),
    maintMargin=Decimal('0.2'),
    leverage=20,
  )
  cross = position(
    'ETHUSDT',
    positionAmt=Decimal('0.003'),
    notional=Decimal(8),
    unrealizedProfit=Decimal('0.01'),
    initialMargin=Decimal('0.4'),
    positionInitialMargin=Decimal('0.4'),
    maintMargin=Decimal('0.02'),
    leverage=20,
  )
  venue = account(
    isolated,
    cross,
    totalInitialMargin='4.4',
    totalMaintMargin='0.22',
    totalWalletBalance='1006',
    totalUnrealizedProfit='0.06',
    totalMarginBalance='1006.06',
    totalPositionInitialMargin='4.4',
    totalCrossWalletBalance='1000',
    totalCrossUnPnl='0.01',
    availableBalance='999.6',
    maxWithdrawAmount='999.6',
  )
  isolated_margin = Decimal('6.05')  # positionRisk's isolatedMargin for the row
  bucket = joint_collateral(venue)
  assert bucket == PerpCollateral(
    equity=venue['totalCrossWalletBalance'] + venue['totalCrossUnPnl'],
    free_collateral=Decimal('999.6'),
    initial_margin=Decimal('0.4'),
    maintenance_margin=Decimal('0.02'),
    leverage=Decimal(8) / Decimal('1000.01'),
    margin_mode='cross',
  )
  assert isolated_collateral(isolated) == PerpCollateral(
    equity=isolated_margin,
    free_collateral=Decimal('2.05'),
    initial_margin=Decimal(4),
    maintenance_margin=Decimal('0.2'),
    leverage=Decimal(80) / isolated_margin,
    margin_mode='isolated',
  )


def test_buckets_without_equity_report_zero_leverage():
  """Leverage is notional over positive equity, else zero, as on other venues."""
  assert joint_collateral(account(LONG, totalMarginBalance='0')).leverage == 0
  drained = position('SOLUSDT', isolated=True, notional=Decimal(10))
  assert isolated_collateral(drained).leverage == 0
  assert isolated_collateral(drained).free_collateral == 0


def perp(symbol: str = 'BTCUSDT') -> PerpMarket:
  """A mainnet perpetual over a credential-free client; requests are mocked."""
  return PerpMarket(shared=AsterMarket.new(public=True).shared, symbol=symbol)


@pytest.fixture(autouse=True)
def asset_mode(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
  """The contracts' margin assets, and an account in Single-Asset mode."""
  rows = [
    {'symbol': s, 'marginAsset': a, 'status': status, 'contractType': 'PERPETUAL'}
    for s, a, status in (
      ('BTCUSDT', 'USDT', 'TRADING'),
      ('ETHUSDT', 'USDT', 'TRADING'),
      ('SOLUSDT', 'USDT', 'TRADING'),
      ('XAUUSD1', 'USD1', 'TRADING'),
      ('OLDUSD1', 'USD1', 'SETTLING'),
    )
  ]
  monkeypatch.setattr(
    ExchangeInfoEndpoint, 'exchange_info', AsyncMock(return_value={'symbols': rows})
  )
  mode = AsyncMock(return_value={'multiAssetsMargin': False})
  monkeypatch.setattr(MultiAssetsMargin, 'multi_assets_margin', mode)
  return mode


ISOLATED_LONG: dict[str, Any] = {
  'symbol': 'BTCUSDT',
  'positionAmt': Decimal('0.001'),
  'entryPrice': Decimal('83711.6'),
  'markPrice': Decimal('83745.21855852'),
  'unRealizedProfit': Decimal('0.03361855'),
  'liquidationPrice': Decimal('79717.08126316'),
  'leverage': 20,
  'maxNotionalValue': Decimal('1000000000'),
  'marginType': 'isolated',
  'isolatedMargin': Decimal('4.22742999'),
  'isAutoAddMargin': False,
  'positionSide': 'BOTH',
  'notional': Decimal('83.74521855'),
  'isolatedWallet': Decimal('4.19381144'),
  'updateTime': datetime(2026, 9, 24, tzinfo=timezone.utc),
}
"""An open isolated BTCUSDT long (typed-aster's `positionRisk` example 04)."""


async def test_perp_position_reads_the_liquidation_price(
  monkeypatch: pytest.MonkeyPatch,
):
  """`liquidationPrice` passes through; the `0` of a flat row is `None`."""
  flat: dict[str, Any] = {
    **ISOLATED_LONG,
    'symbol': 'ETHUSDT',
    'positionAmt': Decimal('0.000'),
    'entryPrice': Decimal('0.0'),
    'liquidationPrice': Decimal('0'),
    'marginType': 'cross',
  }
  monkeypatch.setattr(Risk, 'risk', AsyncMock(return_value=[ISOLATED_LONG, flat]))
  assert await perp().perp_position() == PerpPosition(
    size=Decimal('0.001'),
    entry_price=Decimal('83711.6'),
    liquidation_price=Decimal('79717.08126316'),
  )
  assert await perp('ETHUSDT').perp_position() == PerpPosition(
    size=Decimal('0.000'), entry_price=Decimal('0.0'), liquidation_price=None
  )


async def test_perp_collateral_follows_the_symbols_margin_mode(
  monkeypatch: pytest.MonkeyPatch,
):
  """Cross symbols share the account bucket; isolated ones report their own."""
  isolated = position('SOLUSDT', isolated=True, isolatedWallet=Decimal(10))
  view = AsyncMock(return_value=account(LONG, isolated))
  monkeypatch.setattr(InfoWithJoinMargin, 'info_with_join_margin', view)
  cross = await perp('BTCUSDT').perp_collateral()
  assert cross.margin_mode == 'cross' and cross.equity == Decimal(990)
  own = await perp('SOLUSDT').collateral()
  assert isinstance(own, PerpCollateral)
  assert own.margin_mode == 'isolated' and own.equity == Decimal(10)
  venue = AsterMarket(shared=perp().shared)
  assert await venue.perp.perp_collateral() == cross
  assert await venue.perp.collateral() == cross


async def test_hedge_mode_and_missing_rows_are_not_guessed(
  monkeypatch: pytest.MonkeyPatch,
):
  """Hedge-mode legs raise; a symbol absent from the account view is missing data."""
  legs = account(
    position('BTCUSDT', positionSide='LONG'), position('BTCUSDT', positionSide='SHORT')
  )
  monkeypatch.setattr(
    InfoWithJoinMargin, 'info_with_join_margin', AsyncMock(return_value=legs)
  )
  with pytest.raises(NotImplementedError, match='hedge'):
    await perp().perp_collateral()
  assert (await AsterMarket(shared=perp().shared).perp.perp_collateral()).equity == 1000
  with pytest.raises(MissingData):
    await perp('ETHUSDT').perp_collateral()


GOLD = position(
  'XAUUSD1',
  positionAmt=Decimal('0.1'),
  notional=Decimal(400),
  initialMargin=Decimal(80),
)
OLD = position(
  'OLDUSD1',
  isolated=True,
  positionAmt=Decimal(1),
  isolatedWallet=Decimal(10),
  initialMargin=Decimal(5),
  maintMargin=Decimal(1),
)


def two_pools() -> Any:
  """USDT with a BTC position, and USD1 with a cross gold one and an isolated one on a
  contract that closed."""
  usd1 = asset(
    'USD1',
    marginBalance='210',
    availableBalance='115',
    initialMargin='85',
    maintMargin='5',
  )
  return account(LONG, GOLD, OLD, assets=[asset('USDT'), usd1])


async def test_each_margin_asset_has_its_own_pool_in_single_asset_mode(
  monkeypatch: pytest.MonkeyPatch,
):
  """A USD1 contract has USD1's figures and positions, and a USDT one USDT's."""
  view = AsyncMock(return_value=two_pools())
  monkeypatch.setattr(InfoWithJoinMargin, 'info_with_join_margin', view)
  gold, btc = perp('XAUUSD1'), perp()
  assert await gold.perp_collateral() == PerpCollateral(
    equity=Decimal(200),
    free_collateral=Decimal(115),
    initial_margin=Decimal(80),
    maintenance_margin=Decimal(4),
    leverage=Decimal(2),
    margin_mode='cross',
  )
  usdt = await btc.perp_collateral()
  assert (usdt.equity, usdt.free_collateral) == (1000, 800)
  assert usdt.leverage == Decimal('1.2')
  assert await AsterMarket(shared=btc.shared).perp.perp_collateral() == usdt
  assert await gold.collateral_id() == 'aster:perp.USD1'
  venue = AsterMarket(shared=btc.shared)
  for market in (gold, btc):
    pool = (await market.collateral_id()).removeprefix('aster:')
    assert await venue.collateral(pool) == await market.perp_collateral()
  for unknown in ('perp.BNB', 'perp.', 'spot.USD1', 'swap'):
    with pytest.raises(ValueError, match='Unknown Aster'):
      await venue.exchange(unknown)
  assert await btc.collateral_id() == 'aster:perp'


async def test_margin_assets_share_one_pool_in_multi_assets_mode(
  asset_mode: AsyncMock, monkeypatch: pytest.MonkeyPatch
):
  """Every contract has the account totals, under one ID."""
  asset_mode.return_value = {'multiAssetsMargin': True}
  view = AsyncMock(return_value=account(LONG, GOLD, totalMarginBalance='1200'))
  monkeypatch.setattr(InfoWithJoinMargin, 'info_with_join_margin', view)
  gold = perp('XAUUSD1')
  bucket = await gold.perp_collateral()
  assert (bucket.equity, bucket.free_collateral) == (1200, 800)
  assert bucket.leverage == Decimal(1600) / Decimal(1200)
  assert await gold.collateral_id() == 'aster:perp'
  assert asset_mode.await_count == 1


async def test_figures_that_cannot_be_read_raise(
  asset_mode: AsyncMock, monkeypatch: pytest.MonkeyPatch
):
  """No asset row, no contract and no mode: another pool's figures are never used."""
  view = AsyncMock(return_value=account(GOLD, position('NEWUSD1')))
  monkeypatch.setattr(InfoWithJoinMargin, 'info_with_join_margin', view)
  monkeypatch.setattr(Risk, 'risk', AsyncMock(return_value=risk(5, 'XAUUSD1')))
  with pytest.raises(ApiError, match='USD1'):
    await perp('XAUUSD1').perp_collateral()
  with pytest.raises(ApiError, match='USD1'):
    await perp('XAUUSD1').available_notional()
  with pytest.raises(MissingData, match='does not list'):
    await perp('NEWUSD1').collateral_id()
  asset_mode.side_effect = NetworkError('down')
  with pytest.raises(NetworkError):
    await perp('XAUUSD1').collateral_id()


@pytest.mark.parametrize('multi', [False, True])
async def test_available_notional_is_sized_by_the_margin_assets_own_figure(
  multi: bool, asset_mode: AsyncMock, monkeypatch: pytest.MonkeyPatch
):
  """In both modes: on testnet, a USD1 contract took orders up to USD1's own figure, below
  the account's total in Multi-Assets mode."""
  asset_mode.return_value = {'multiAssetsMargin': multi}
  view = AsyncMock(return_value=two_pools())
  monkeypatch.setattr(InfoWithJoinMargin, 'info_with_join_margin', view)
  monkeypatch.setattr(Risk, 'risk', AsyncMock(return_value=risk(3, 'XAUUSD1')))
  monkeypatch.setattr(
    RemainingOpenableNotionalValue,
    'remaining_openable_notional_value',
    AsyncMock(return_value={'remainingOpenableNotionalValue': Decimal(-1)}),
  )
  assert await perp('XAUUSD1').available_notional() == 345


def risk(leverage: int, symbol: str = 'BTCUSDT') -> list[dict[str, Any]]:
  """The `positionRisk` row `leverage()` reads."""
  return [
    {
      'symbol': symbol,
      'leverage': leverage,
      'marginType': 'cross',
      'positionSide': 'BOTH',
      'positionAmt': Decimal(0),
      'entryPrice': Decimal(0),
    }
  ]


@pytest.mark.parametrize(
  'available,max_notional,remaining,expected',
  [
    ('800', '1000000', '-1', '4000'),
    ('800', '2000', '-1', '800'),
    ('800', '1000000', '2500', '2500'),
    ('800', '1000', '-1', '0'),
  ],
)
async def test_available_notional_applies_bracket_and_open_interest_caps(
  available: str,
  max_notional: str,
  remaining: str,
  expected: str,
  monkeypatch: pytest.MonkeyPatch,
):
  """Free balance x leverage, the bracket's room and the symbol's remaining cap."""
  monkeypatch.setattr(Risk, 'risk', AsyncMock(return_value=risk(5)))
  row: dict[str, Any] = {**LONG, 'maxNotional': Decimal(max_notional)}
  monkeypatch.setattr(
    InfoWithJoinMargin,
    'info_with_join_margin',
    AsyncMock(
      return_value=account(row, assets=[asset('USDT', availableBalance=available)])
    ),
  )
  cap = AsyncMock(return_value={'remainingOpenableNotionalValue': Decimal(remaining)})
  monkeypatch.setattr(
    RemainingOpenableNotionalValue, 'remaining_openable_notional_value', cap
  )
  assert await perp().available_notional() == Decimal(expected)
  assert cap.await_args is not None and cap.await_args.kwargs == {'leverage': 5}


def risk_row(notional: str, max_notional: str) -> dict[str, Any]:
  """A one-way BTCUSDT `positionRisk` row at leverage 5 holding `notional` (negative short)."""
  return {
    **risk(5)[0],
    'positionAmt': Decimal(notional) / 120000,
    'notional': Decimal(notional),
    'maxNotionalValue': Decimal(max_notional),
  }


@pytest.mark.parametrize(
  'notional,max_notional,remaining,expected',
  [
    (
      '1200',
      '2000',
      '-1',
      RemainingPositionLimit(long=Decimal(800), short=Decimal(2000)),
    ),
    (
      '1200',
      '2000',
      '500',
      RemainingPositionLimit(long=Decimal(500), short=Decimal(500)),
    ),
    (
      '-1200',
      '2000',
      '-1',
      RemainingPositionLimit(long=Decimal(2000), short=Decimal(800)),
    ),
    (
      '1200',
      '1000',
      '-1',
      RemainingPositionLimit(long=Decimal(0), short=Decimal(1000)),
    ),
  ],
)
async def test_remaining_position_limit_is_the_bracket_room_per_direction(
  notional: str,
  max_notional: str,
  remaining: str,
  expected: RemainingPositionLimit,
  monkeypatch: pytest.MonkeyPatch,
):
  """`maxNotionalValue` less what each direction holds, bounded by the symbol's remaining cap; free balance plays no part."""
  monkeypatch.setattr(
    Risk, 'risk', AsyncMock(return_value=[risk_row(notional, max_notional)])
  )
  cap = AsyncMock(return_value={'remainingOpenableNotionalValue': Decimal(remaining)})
  monkeypatch.setattr(
    RemainingOpenableNotionalValue, 'remaining_openable_notional_value', cap
  )
  assert await perp().remaining_position_limit() == expected
  assert cap.await_args is not None and cap.await_args.kwargs == {'leverage': 5}


def contract(symbol: str) -> dict[str, Any]:
  """A trading perpetual definition."""
  return {
    'symbol': symbol,
    'status': 'TRADING',
    'contractType': 'PERPETUAL',
    'marginAsset': 'USDT',
    'filters': [],
  }


SYMBOLS = [f'S{i}USDT' for i in range(7)]


@pytest.mark.parametrize(
  'markets,reads', [(SYMBOLS[:2], 2), (SYMBOLS[:5], 5), (SYMBOLS[:6], 0), (None, 0)]
)
async def test_perp_stats_read_open_interest_for_few_explicit_markets(
  markets: list[str] | None, reads: int, monkeypatch: pytest.MonkeyPatch
):
  """At most five named contracts get one open-interest read each; bulk stays unset."""
  monkeypatch.setattr(
    ExchangeInfoEndpoint,
    'exchange_info',
    AsyncMock(return_value={'symbols': [contract(s) for s in SYMBOLS]}),
  )
  premiums: list[Any] = [
    {
      'symbol': s,
      'markPrice': Decimal(2),
      'indexPrice': Decimal(2),
      'lastFundingRate': Decimal(0),
      'nextFundingTime': TIME,
    }
    for s in SYMBOLS
  ]
  monkeypatch.setattr(PremiumIndex, 'premium_index', AsyncMock(return_value=premiums))
  monkeypatch.setattr(FundingInfoEndpoint, 'funding_info', AsyncMock(return_value=[]))

  async def open_interest(symbol: str, **kwargs: Any) -> dict[str, Any]:
    """The native per-symbol row."""
    return {'symbol': symbol, 'openInterest': Decimal(len(symbol)), 'time': TIME}

  endpoint = AsyncMock(side_effect=open_interest)
  monkeypatch.setattr(OpenInterestEndpoint, 'open_interest', endpoint)
  stats = await AsterMarket.new(public=True).perp.perp_stats(markets)
  assert endpoint.await_count == reads
  assert len(stats) == len(markets or SYMBOLS)
  for symbol, row in stats.items():
    assert row.open_interest == (Decimal(len(symbol)) if reads else None)
  assert exchanges.OPEN_INTEREST_MARKETS == 5
