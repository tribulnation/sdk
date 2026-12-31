"""Margin snapshots: their figures, the accounts they refuse and the requests they send."""

from collections import Counter
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal

import pytest
from typing_extensions import Any
from typed_margin_trade.info.active_asset_data import ActiveAssetDataEndpoint
from typed_margin_trade.info.clearinghouse_state import ClearinghouseStateEndpoint
from typed_margin_trade.info.frontend_open_orders import FrontendOpenOrders
from typed_margin_trade.info.meta import Meta
from typed_margin_trade.info.spot_clearinghouse_state import (
  SpotClearinghouseStateEndpoint,
)
from typed_margin_trade.info.spot_meta import SpotMetaEndpoint
from tribulnation.margin_trade import MarginTradeMarket
from tribulnation.margin_trade.core import Shared
from tribulnation.margin_trade.market.exchanges import PerpExchange, SpotExchange
from tribulnation.sdk.core import NotSupported
from tribulnation.sdk.market import Balance

ADDRESS = '1' * 32
D = Decimal
HALF_MINUTE = timedelta(seconds=30)


def position(coin: str, szi: str, *, mode: str = 'cross') -> dict[str, Any]:
  """One open position."""
  leverage: dict[str, Any] = {'type': mode, 'value': 5}
  return {
    'type': 'oneWay',
    'position': {
      'coin': coin,
      'szi': D(szi),
      'entryPx': D(100),
      'leverage': leverage,
    },
  }


@dataclass
class Info:
  """The venue's information endpoint: one account, and what it was asked, by type."""

  positions: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
  orders: list[str] = field(default_factory=list[str])
  """The coins of the resting orders."""
  setting: dict[str, Any] = field(default_factory=lambda: {'type': 'cross', 'value': 5})
  max_sizes: tuple[str, str] = ('1000', '1000')
  mark: str | None = '100'
  item: dict[str, Any] = field(default_factory=dict[str, Any])
  """What the markets' `meta` items have besides the usual."""
  tables: list[Any] | None = field(
    default_factory=lambda: [[20, {'marginTiers': [{'maxLeverage': 20}]}]]
  )
  calls: Counter[Any] = field(default_factory=Counter[Any])

  async def meta(self, *_: Any, validate: bool | None = None) -> Any:
    """Two 20x perpetuals, and the margin tables."""
    self.calls['meta'] += 1
    usual: dict[str, Any] = {
      'szDecimals': 2,
      'maxLeverage': 20,
      'takerFee': '0',
      'makerFee': '0',
    }
    universe: list[dict[str, Any]] = [
      {'name': name, 'index': i, 'category': 'Crypto', **usual, **self.item}
      for i, name in enumerate(('BTC', 'ETH'))
    ]
    return {'universe': universe, 'marginTables': self.tables}

  async def spot_meta(self, *_: Any) -> Any:
    """Two pairs quoted in USDC."""
    self.calls['spotMeta'] += 1
    fees: dict[str, Any] = {'takerFee': D(0), 'makerFee': D(0)}
    names = ('USDC', 'PRL', 'ABC')
    tokens: list[dict[str, Any]] = [
      {'name': n, 'index': i, 'szDecimals': 2} for i, n in enumerate(names)
    ]
    universe: list[dict[str, Any]] = [
      {'name': 'PRL/USDC', 'tokens': [1, 0], 'index': 0, **fees},
      {'name': 'ABC/USDC', 'tokens': [2, 0], 'index': 1, **fees},
    ]
    return {'tokens': tokens, 'universe': universe}

  async def clearinghouse_state(self, *_: Any, user: str) -> Any:
    """1000 of equity, 400 of it withdrawable, 100 of maintenance margin."""
    self.calls['clearinghouseState'] += 1
    return {
      'assetPositions': self.positions,
      'crossMarginSummary': {
        'accountValue': D(1000),
        'totalMarginUsed': D(600),
        'totalNtlPos': D(3000),
      },
      'crossMaintenanceMarginUsed': D(100),
      'withdrawable': D(400),
    }

  async def spot_clearinghouse_state(self, *_: Any) -> Any:
    """50 USDC with 20 held, and 7 PRL with 2 held."""
    self.calls['spotClearinghouseState'] += 1
    balances: list[dict[str, Any]] = [
      {'coin': 'USDC', 'token': 0, 'total': D(50), 'hold': D(20)},
      {'coin': 'PRL', 'token': 1, 'total': D(7), 'hold': D(2)},
    ]
    return {'balances': balances}

  async def active_asset_data(self, *_: Any, user: str, coin: str) -> Any:
    """The coin's setting, order sizes and mark price."""
    self.calls['activeAssetData', coin] += 1
    data: dict[str, Any] = {
      'leverage': self.setting,
      'maxTradeSzs': [D(s) for s in self.max_sizes],
    }
    return data if self.mark is None else {**data, 'markPx': D(self.mark)}

  async def frontend_open_orders(self, *_: Any, user: str) -> Any:
    """The resting orders."""
    self.calls['frontendOpenOrders'] += 1
    return [{'coin': coin} for coin in self.orders]


ENDPOINTS: dict[str, type] = {
  'meta': Meta,
  'spot_meta': SpotMetaEndpoint,
  'clearinghouse_state': ClearinghouseStateEndpoint,
  'spot_clearinghouse_state': SpotClearinghouseStateEndpoint,
  'active_asset_data': ActiveAssetDataEndpoint,
  'frontend_open_orders': FrontendOpenOrders,
}


def account(info: Info, monkeypatch: pytest.MonkeyPatch) -> Shared:
  """A testnet account whose information endpoint is `info`."""
  for name, endpoint in ENDPOINTS.items():
    monkeypatch.setattr(endpoint, name, getattr(info, name))
  return MarginTradeMarket.new(mainnet=False, address=ADDRESS).shared


async def test_perp_figures(monkeypatch: pytest.MonkeyPatch):
  """400 is free at 5x: 20 open at the mark of 100; an order against the position only
  closes it, since the venue does not document how it margins one that turns around."""
  shared = account(Info([position('BTC', '3'), position('ETH', '1')]), monkeypatch)
  margin = await (await PerpExchange(shared=shared).market('BTC')).margin()
  assert (margin.counted_position, margin.mark, margin.leverage) == (3, 100, 5)
  assert (margin.funding.equity, margin.funding.free_collateral) == (1000, 400)
  assert margin.funding.collateral_id == 'margin-trade-testnet:perp'
  assert margin.maintenance_ratio == D('0.1')
  sell = margin.available_qty('sell', D(100), D(3))
  assert (margin.available_qty('buy', D(100), D(3)), sell) == (20, 3)
  assert margin.available_qty('buy', D(50), D(3)) == 20
  assert margin.hold(D(-3), D(100), D(3)).amount == 0
  assert margin.available_qty('sell', D(100), D(0)) == 20
  assert margin.hold(D(-23), D(100), D(3)).amount == 400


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
  szi: str,
  max_sizes: tuple[str, str],
  opens: int,
  monkeypatch: pytest.MonkeyPatch,
):
  """What opens, on either side, is within each side's `maxTradeSzs` less what that side
  closes; closing itself stays possible."""
  shared = account(Info([position('BTC', szi)], max_sizes=max_sizes), monkeypatch)
  margin = await (await PerpExchange(shared=shared).market('BTC')).margin()
  assert margin.funding.free_collateral == opens * 20
  assert margin.available_qty('buy', D(100), D(0)) == opens
  assert margin.available_qty('sell', D(100), D(0)) == opens
  assert margin.available_qty('sell', D(100), D(3)) == 3


@pytest.mark.parametrize(
  ('info', 'match'),
  [
    (Info(orders=['ETH']), 'resting'),
    (Info(setting={'type': 'isolated', 'value': 5}), 'isolated'),
    (Info(item={'onlyIsolated': True}), 'isolated'),
    (Info(item={'marginMode': 'noCross'}), 'isolated'),
    (Info(item={'marginMode': 'strictIsolated'}), 'isolated'),
    (Info([position('BTC', '1', mode='isolated')]), 'isolated'),
    (Info([position('ETH', '1', mode='isolated')]), 'isolated'),
    (Info(mark=None), 'mark price'),
    (Info(setting={'type': 'cross', 'value': 21}), 'tiers'),
    (Info(tables=[]), 'tiers'),
    (Info(tables=None), 'tiers'),
    (Info(tables=[[20, {'marginTiers': []}]]), 'tiers'),
    (
      Info(
        setting={'type': 'cross', 'value': 21},
        tables=[[20, {'marginTiers': [{'maxLeverage': 40}]}]],
      ),
      'tiers',
    ),
    (
      Info(tables=[[20, {'marginTiers': [{'maxLeverage': 20}, {'maxLeverage': 4}]}]]),
      'tiers',
    ),
  ],
)
async def test_perp_refusals(info: Info, match: str, monkeypatch: pytest.MonkeyPatch):
  """Each account or market whose free collateral or leverage is not certain."""
  shared = account(info, monkeypatch)
  market = await PerpExchange(shared=shared).market('BTC')
  with pytest.raises(NotSupported, match=match):
    await market.margin()


async def test_other_reads_do_not_need_margin_tables(monkeypatch: pytest.MonkeyPatch):
  """A table in another shape only matters to `margin()`."""
  shared = account(Info([position('BTC', '3')], tables=[[20, {}]]), monkeypatch)
  market = await PerpExchange(shared=shared).market('BTC')
  assert (await market.position()).size == 3


async def test_resting_spot_orders_do_not_matter(monkeypatch: pytest.MonkeyPatch):
  """The spot wallet is another account."""
  shared = account(Info(orders=['PRL/USDC']), monkeypatch)
  market = await PerpExchange(shared=shared).market('BTC')
  assert (await market.margin()).funding.free_collateral == 400


async def test_perp_requests(monkeypatch: pytest.MonkeyPatch):
  """Three requests for one market, one more for each other; `None` asks them again."""
  info = Info()
  exchange = PerpExchange(shared=account(info, monkeypatch))
  btc, eth = await exchange.market('BTC'), await exchange.market('ETH')
  await btc.margin(ttl=HALF_MINUTE)
  shared = {'meta': 1, 'clearinghouseState': 1, 'frontendOpenOrders': 1}
  assert info.calls == {**shared, ('activeAssetData', 'BTC'): 1}
  await eth.margin(ttl=HALF_MINUTE)
  assert info.calls == {
    **shared,
    ('activeAssetData', 'BTC'): 1,
    ('activeAssetData', 'ETH'): 1,
  }
  await btc.margin()
  assert info.calls.total() == 8


async def test_spot_figures(monkeypatch: pytest.MonkeyPatch):
  """A buy spends the free USDC; a sell the free PRL, within the position."""
  shared = account(Info(), monkeypatch)
  margin = await (await SpotExchange(shared=shared).market('PRL/USDC')).margin()
  assert margin.available_qty('buy', D(3), D(0)) == 10
  assert margin.available_qty('sell', D(3), D(4)) == 4
  assert margin.available_qty('sell', D(3), D(9)) == 5
  assert margin.quote.collateral_id == 'margin-trade-testnet:spot:USDC'
  assert margin.hold(D(-4), D(3), D(4)).amount == 4


async def test_spot_requests(monkeypatch: pytest.MonkeyPatch):
  """Every pair shares one request; `None` asks it again."""
  info = Info()
  exchange = SpotExchange(shared=account(info, monkeypatch))
  prl, other = await exchange.market('PRL/USDC'), await exchange.market('ABC/USDC')
  await prl.margin(ttl=HALF_MINUTE)
  await other.margin(ttl=HALF_MINUTE)
  assert info.calls == {'spotMeta': 1, 'spotClearinghouseState': 1}
  await prl.margin()
  assert info.calls['spotClearinghouseState'] == 2


async def test_account_reads_share_only_with_a_ttl(monkeypatch: pytest.MonkeyPatch):
  """Position, collateral and balances ask afresh by default, and share for a `ttl`."""
  info = Info([position('BTC', '3')], max_sizes=('1', '1'))
  shared = account(info, monkeypatch)
  perps, spots = PerpExchange(shared=shared), SpotExchange(shared=shared)
  btc, prl = await perps.market('BTC'), await spots.market('PRL/USDC')
  assert (await btc.position()).size == 3
  assert (await btc.collateral()).free_collateral == 400
  assert (await perps.perp_collateral()).free_collateral == 400
  assert (await prl.balances()).quote == Balance(total=D(50), free=D(30))
  assert await spots.balance('USDC') == Balance(total=D(50), free=D(30))
  before = info.calls.copy()
  assert before['clearinghouseState'] == 3 and before['spotClearinghouseState'] == 2
  await btc.position(ttl=HALF_MINUTE)
  await btc.collateral(ttl=HALF_MINUTE)
  await perps.perp_collateral(ttl=HALF_MINUTE)
  await prl.balances(ttl=HALF_MINUTE)
  await spots.balance('USDC', ttl=HALF_MINUTE)
  assert info.calls == before
