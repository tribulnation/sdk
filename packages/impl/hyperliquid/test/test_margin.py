"""Margin snapshots: their figures, the accounts they refuse and the requests they send."""

from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import timedelta
from decimal import ROUND_DOWN, Decimal
from types import SimpleNamespace

import pytest
from typing_extensions import Any, cast
from typed_hyperliquid import Hyperliquid

from tribulnation.hyperliquid.market.impl.margin import order_size_cap
from tribulnation.hyperliquid.market.impl.mixin import PerpMeta, Shared, SpotMeta
from tribulnation.hyperliquid.market.perps_market import PerpMarket
from tribulnation.hyperliquid.market.spot_market import SpotMarket
from tribulnation.sdk.core import ApiError, NotSupported

ADDRESS = '0x' + '1' * 40
MINUTE = timedelta(minutes=1)
SECOND = timedelta(seconds=1)
USDC, USDH, HYPE = 0, 360, 150
D = Decimal


def meta(*coins: str, token: int = USDC) -> dict[str, Any]:
  """A dex's metadata: 10x coins without tiers."""
  universe: list[dict[str, Any]] = [
    {'name': c, 'maxLeverage': 10, 'szDecimals': 2} for c in coins
  ]
  return {'universe': universe, 'collateralToken': token, 'marginTables': []}


def position(coin: str, szi: str, *, mode: str = 'cross') -> dict[str, Any]:
  """One open position, at 5x and a mark of 100."""
  size = D(szi)
  return {
    'type': 'oneWay',
    'position': {
      'coin': coin,
      'szi': size,
      'entryPx': D(100),
      'positionValue': abs(size) * 100,
      'leverage': {'type': mode, 'value': 5, 'rawUsd': D(10)},
      'unrealizedPnl': D(0),
      'marginUsed': abs(size) * 20,
      'maxLeverage': 10,
      'liquidationPx': None,
    },
  }


@dataclass
class Info:
  """The `/info` endpoint: one account's state, and the requests it was asked, by type."""

  mode: str = 'unifiedAccount'
  positions: dict[str | None, list[dict[str, Any]]] = field(
    default_factory=dict[str | None, list[dict[str, Any]]]
  )
  setting: dict[str, Any] | None = field(
    default_factory=lambda: {'type': 'cross', 'value': 5}
  )
  max_sizes: tuple[str, str] = ('1000', '1000')
  hold: str = '200'
  """What positions and orders hold of the 600 USDC."""
  calls: Counter[Any] = field(default_factory=Counter[Any])

  async def user_abstraction(self, *, user: str) -> Any:
    """The account mode."""
    self.calls['userAbstraction'] += 1
    return self.mode

  async def clearinghouse_state(self, *, user: str, dex: str | None = None) -> Any:
    """One dex's positions, with 60 of maintenance margin if it has any."""
    self.calls['clearinghouseState', dex] += 1
    positions = self.positions.get(dex, [])
    return {
      'assetPositions': positions,
      'crossMaintenanceMarginUsed': D(60 if positions else 0),
      'crossMarginSummary': {'totalNtlPos': D(0)},
    }

  async def spot_clearinghouse_state(self, *, user: str) -> Any:
    """600 USDC, and 7 HYPE with 2 held."""
    self.calls['spotClearinghouseState'] += 1
    balances: list[dict[str, Any]] = [
      {'coin': 'USDC', 'token': USDC, 'total': D(600), 'hold': D(self.hold)},
      {'coin': 'HYPE', 'token': HYPE, 'total': D(7), 'hold': D(2)},
    ]
    return {'balances': balances}

  async def active_asset_data(self, *, user: str, coin: str) -> Any:
    """The coin's setting and order sizes, at a mark of 100."""
    self.calls['activeAssetData', coin] += 1
    buy, sell = self.max_sizes
    return {
      'leverage': self.setting,
      'maxTradeSzs': (D(buy), D(sell)),
      'markPx': D(100),
    }

  async def perps_at_open_interest_cap(self, dex: str | None) -> list[str]:
    """No coin is capped."""
    self.calls['perpsAtOpenInterestCap'] += 1
    return []

  async def all_perp_metas(self) -> Any:
    """The default dex, two more on USDC, one without coins and one on USDH."""
    self.calls['allPerpMetas'] += 1
    return [
      meta('ETH', 'BTC'),
      meta('xyz:GOLD'),
      meta('abc:OIL'),
      meta(),
      meta('usd:ETH', token=USDH),
    ]

  async def perp_dexs(self) -> Any:
    """The dex names."""
    names = ('xyz', 'abc', 'new', 'usd')
    return [None, *({'name': name} for name in names)]

  async def perp_meta_and_asset_ctxs(self, *, dex: str | None) -> Any:
    """The metadata of one dex."""
    coins = {'xyz': meta('xyz:GOLD'), 'usd': meta('usd:ETH', token=USDH)}
    return coins.get(dex or '', meta('ETH', 'BTC')), []

  async def user_fees(self, *, user: str) -> Any:
    """The public fee schedule."""
    rates: dict[str, Any] = {'cross': D('0.0004'), 'add': D('0.0001')}
    schedule: dict[str, Any] = {
      **rates,
      'spotCross': D('0.0007'),
      'spotAdd': D('0.0004'),
    }
    fees: dict[str, Any] = {'feeSchedule': schedule}
    return fees


def shared(info: Info) -> Shared:
  """The account behind a fake `/info`."""
  client = cast(Hyperliquid, SimpleNamespace(info=info))
  return Shared(client=client, maybe_address=ADDRESS)


def perp(
  account: Shared, coin: str = 'ETH', *, token: int = USDC, **asset: Any
) -> PerpMarket:
  """A perpetual of the account; its dex is the coin's prefix."""
  dex = coin.partition(':')[0] if ':' in coin else None
  details: dict[str, Any] = {
    'asset_meta': {'name': coin, 'maxLeverage': 10, **asset},
    'asset_idx': 0,
  }
  return PerpMarket(
    shared=account,
    dex={'name': dex, 'idx': 1} if dex else None,
    meta=cast(PerpMeta, {**details, 'collateral_meta': {'index': token}}),
  )


def spot(account: Shared, *, base: int = HYPE, quote: int = USDC) -> SpotMarket:
  """A spot pair of the account."""
  tokens: dict[str, Any] = {
    'base_meta': {'index': base, 'name': 'B', 'szDecimals': 2},
    'quote_meta': {'index': quote, 'name': 'Q', 'szDecimals': 2},
  }
  asset: dict[str, Any] = {'name': '@1', 'index': 1, 'tokens': [base, quote]}
  return SpotMarket(
    shared=account, meta=cast(SpotMeta, {**tokens, 'asset_meta': asset})
  )


async def test_perp_figures():
  """400 is free at 5x: 20 open at the mark of 100; an order against the position only
  closes it, since the venue does not document how it margins one that turns around."""
  info = Info(positions={None: [position('ETH', '3'), position('BTC', '1')]})
  margin = await perp(shared(info)).margin()
  assert (margin.counted_position, margin.mark, margin.leverage) == (3, 100, 5)
  assert (margin.funding.equity, margin.funding.free_collateral) == (600, 400)
  assert margin.funding.collateral_id == 'hyperliquid:spot:0'
  assert margin.maintenance_ratio == D('0.1')
  buy = margin.available_qty('buy', D(100), D(3))
  sell = margin.available_qty('sell', D(100), D(3))
  assert (buy, sell) == (20, 3)
  assert margin.available_qty('buy', D(50), D(3)) == 20
  assert margin.hold(D(-3), D(100), D(3)).amount == 0
  assert margin.available_qty('sell', D(100), D(0)) == 20
  assert margin.hold(D(-23), D(100), D(3)).amount == 400


@pytest.mark.parametrize(
  ('szi', 'side', 'price', 'expected'),
  [
    ('0', 'buy', '99', '18'),
    ('0', 'sell', '101', '17.82'),
    ('4', 'buy', '99', '18'),
    ('4', 'sell', '101', '4'),
    ('-4', 'buy', '99', '4'),
    ('-4', 'sell', '101', '17.82'),
  ],
)
async def test_replacing_one_of_two_quotes(
  szi: str, side: Any, price: str, expected: str
):
  """A bid of 6 at 99 and an ask of 6 at 101 rest, and the pool holds 240 with the position.
  What opens is within the 360 left: it could be 24, once the replaced order is gone."""
  positions = [position('ETH', szi)] if szi != '0' else []
  info = Info(positions={None: positions}, hold='240')
  margin = await perp(shared(info)).margin()
  qty = margin.available_qty(side, D(price), D(szi))
  assert qty.quantize(D('0.01'), ROUND_DOWN) == D(expected)
  assert qty <= 24


@pytest.mark.parametrize(('szi', 'side'), [('10', 'sell'), ('-10', 'buy')])
async def test_replacing_a_quote_that_closes(szi: str, side: Any):
  """6 of 10 rest to close: the order that replaces them can close all 10, so they stay in
  the position given. Another order can only close the other 4."""
  info = Info(positions={None: [position('ETH', szi)]}, hold='320')
  margin = await perp(shared(info)).margin()
  assert margin.available_qty(side, D(100), D(szi)) == 10
  assert margin.available_qty(side, D(100), D(szi) * 4 / 10) == 4


async def test_replacing_both_quotes_from_one_snapshot():
  """The second is sized with what the first holds taken off: 12 at 20 leave 120 of 360."""
  margin = await perp(shared(Info(hold='240'))).margin()
  held = margin.hold(D(12), D(99), D(0)).amount
  assert held == 240
  left = replace(
    margin,
    funding=replace(
      margin.funding, free_collateral=margin.funding.free_collateral - held
    ),
  )
  assert left.available_qty('sell', D(100), D(0)) == 6


@pytest.mark.parametrize(
  ('szi', 'max_sizes', 'opens'),
  [
    ('0', ('8', '1000'), 8),
    ('0', ('1000', '8'), 8),
    ('3', ('8', '1000'), 8),
    ('3', ('1000', '8'), 5),
    ('-3', ('8', '1000'), 5),
    ('-3', ('1000', '8'), 8),
    ('3', ('1000', '2'), 0),
  ],
)
async def test_max_trade_sizes_cap_both_sides(
  szi: str, max_sizes: tuple[str, str], opens: int
):
  """What opens, on either side, is within each side's `maxTradeSzs` less what that side
  closes; closing itself stays possible."""
  info = Info(positions={None: [position('ETH', szi)]}, max_sizes=max_sizes)
  margin = await perp(shared(info)).margin()
  assert margin.funding.free_collateral == opens * 20
  assert margin.available_qty('buy', D(100), D(0)) == opens
  assert margin.available_qty('sell', D(100), D(0)) == opens
  assert margin.available_qty('sell', D(100), D(3)) == 3


def test_order_size_cap_never_rounds_up():
  """What the cap opens is within the venue's size, at a leverage that does not divide."""
  cap = order_size_cap((D(2), D(2)), position=D(0), mark=D(1), leverage=D(3))
  assert cap * 3 <= 2 and cap == D('0.6666666666666666666666666666')


@pytest.mark.parametrize(
  ('info', 'asset'),
  [
    (Info(setting={'type': 'isolated', 'value': 5, 'rawUsd': D(0)}), {}),
    (Info(setting=None), {}),
    (Info(), {'onlyIsolated': True}),
    (Info(), {'marginMode': 'noCross'}),
    (Info(), {'marginMode': 'strictIsolated'}),
    (Info(positions={None: [position('ETH', '1', mode='isolated')]}), {}),
    (Info(positions={None: [position('BTC', '1', mode='isolated')]}), {}),
    (Info(positions={'xyz': [position('xyz:GOLD', '1', mode='isolated')]}), {}),
  ],
)
async def test_perp_refuses_isolated_margin(info: Info, asset: dict[str, Any]):
  """Isolated settings and markets, and isolated positions anywhere in the USDC pool."""
  with pytest.raises(NotSupported):
    await perp(shared(info), **asset).margin()


async def test_perp_on_a_dex_the_venue_does_not_list():
  """A dex missing from the listing has a pool that is not known."""
  market = perp(shared(Info()), 'xyz:GOLD', token=HYPE)
  with pytest.raises(NotSupported, match='does not list'):
    await market.margin()


@pytest.mark.parametrize(
  'mode', ['portfolioMargin', 'disabled', 'default', 'dexAbstraction']
)
async def test_perp_refuses_other_account_modes(mode: str):
  """Only a unified account has one pool for every dex."""
  with pytest.raises(NotSupported, match='unified account'):
    await perp(shared(Info(mode=mode))).margin()


async def test_the_ratio_counts_every_dex_of_the_pool():
  """60 of maintenance on each of two USDC dexes, over 600 of equity."""
  info = Info(
    positions={None: [position('ETH', '1')], 'xyz': [position('xyz:GOLD', '1')]}
  )
  assert (await perp(shared(info)).margin()).maintenance_ratio == D('0.2')


async def test_other_tokens_dexes_do_not_matter():
  """A USDH dex has a pool of its own, and is not asked about USDC's."""
  info = Info(positions={'usd': [position('usd:ETH', '1')]})
  assert (await perp(shared(info)).margin()).maintenance_ratio == 0
  assert info.calls['clearinghouseState', 'usd'] == 0


async def test_perp_requests():
  """One market sends one request per part and USDC dex; each further one, one more."""
  info = Info()
  account = shared(info)
  await perp(account).margin(ttl=MINUTE / 2)
  once: dict[Any, int] = {
    ('clearinghouseState', None): 1,
    ('clearinghouseState', 'xyz'): 1,
    ('clearinghouseState', 'abc'): 1,
    'spotClearinghouseState': 1,
    'perpsAtOpenInterestCap': 1,
    'userAbstraction': 1,
    'allPerpMetas': 1,
  }
  assert info.calls == {**once, ('activeAssetData', 'ETH'): 1}
  await perp(account, 'BTC').margin(ttl=MINUTE / 2)
  assert info.calls == {
    **once,
    ('activeAssetData', 'ETH'): 1,
    ('activeAssetData', 'BTC'): 1,
  }


async def test_fresh_perp_requests():
  """`ttl=None` asks each account read once per snapshot, and the slow ones not again."""
  info = Info()
  account = shared(info)
  await perp(account).margin()
  await perp(account).margin()
  slow = {'userAbstraction', 'allPerpMetas'}
  assert all(count == (1 if key in slow else 2) for key, count in info.calls.items())
  assert len(info.calls) == 8


async def test_spot_figures():
  """A buy spends the free USDC; a sell the free HYPE, within the position."""
  margin = await spot(shared(Info())).margin()
  assert margin.available_qty('buy', D(40), D(0)) == 10
  assert margin.available_qty('sell', D(40), D(3)) == 3
  assert margin.available_qty('sell', D(40), D(9)) == 5
  assert margin.quote.collateral_id == 'hyperliquid:spot:0'
  assert margin.hold(D(10), D(40), D(0)).amount == 400


@pytest.mark.parametrize('mode', ['unifiedAccount', 'default', 'dexAbstraction'])
@pytest.mark.parametrize('dex', [None, 'xyz'])
@pytest.mark.parametrize('pair', [{}, {'base': USDC, 'quote': USDH}])
async def test_spot_refuses_a_token_that_backs_a_position(
  mode: str, dex: str | None, pair: dict[str, int]
):
  """A perpetual position on any dex of either token may keep some of it."""
  info = Info(mode=mode, positions={dex: [position('ETH', '1')]})
  with pytest.raises(NotSupported, match='same token'):
    await spot(shared(info), **pair).margin()


@pytest.mark.parametrize('mode', ['portfolioMargin', 'somethingNew'])
async def test_spot_refuses_modes_that_may_borrow(mode: str):
  """Portfolio margin borrows, and a new mode is not known."""
  with pytest.raises(NotSupported, match='account mode'):
    await spot(shared(Info(mode=mode))).margin()


async def test_spot_of_separate_wallets_ignores_perpetuals():
  """A `'disabled'` account's perpetual margin is not its spot balance."""
  info = Info(mode='disabled', positions={None: [position('ETH', '1')]})
  margin = await spot(shared(info)).margin()
  assert margin.quote.free_collateral == 400
  assert info.calls == {'userAbstraction': 1, 'spotClearinghouseState': 1}


async def test_spot_requests():
  """Every pair quoted in USDC shares one snapshot's requests; `None` asks them again."""
  info = Info()
  account = shared(info)
  await spot(account).margin(ttl=SECOND * 30)
  await spot(account, base=HYPE + 1).margin(ttl=SECOND * 30)
  assert info.calls == {
    ('clearinghouseState', None): 1,
    ('clearinghouseState', 'xyz'): 1,
    ('clearinghouseState', 'abc'): 1,
    'spotClearinghouseState': 1,
    'userAbstraction': 1,
    'allPerpMetas': 1,
  }
  await spot(account).margin()
  assert info.calls.total() == 10


async def test_collateral_is_unchanged():
  """`collateral()` still answers where `margin()` refuses, without the cap."""
  info = Info(positions={'xyz': [position('xyz:GOLD', '1')]}, max_sizes=('1', '1'))
  collateral = await perp(shared(info)).collateral()
  assert (collateral.equity, collateral.free_collateral) == (600, 400)
  assert info.calls['allPerpMetas'] == 0
