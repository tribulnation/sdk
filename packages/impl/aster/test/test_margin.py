"""Margin snapshots of spot pairs. Perpetuals have none."""

from datetime import timedelta
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from typed_aster.spot.account.info import Info as SpotInfo
from typed_aster.spot.market.exchange_info import ExchangeInfo as SpotExchangeInfo
from tribulnation.aster import AsterMarket
from tribulnation.aster.market.exchanges import SpotExchange
from tribulnation.aster.market.markets import PerpMarket, SpotMarket
from tribulnation.sdk.core import NotSupported

from .test_account import pair, spot_info

TTL = timedelta(minutes=1)
D = Decimal


@pytest.fixture
def info(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
  """The spot account: 10 ASTER and 100 USDT free, some of each in orders."""
  info = AsyncMock(
    return_value=spot_info(('ASTER', '10', '2.5'), ('USDT', '100', '40'))
  )
  monkeypatch.setattr(SpotInfo, 'info', info)
  symbols = {'symbols': [pair(), pair('BTCUSDT')]}
  monkeypatch.setattr(
    SpotExchangeInfo, 'exchange_info', AsyncMock(return_value=symbols)
  )
  return info


def market(*, mainnet: bool = True) -> SpotMarket:
  """The ASTERUSDT pair of a new client."""
  shared = AsterMarket.new(public=True, mainnet=mainnet).shared
  return SpotMarket(shared=shared, symbol='ASTERUSDT')


async def test_what_spot_orders_spend(info: AsyncMock):
  """A buy the free quote; a sell the free base, up to the position."""
  margin = await market().margin()
  assert margin.available_qty('buy', D(2), D(0)) == 50
  assert margin.available_qty('sell', D(2), D(50)) == 10
  assert margin.available_qty('sell', D(2), D(4)) == 4
  assert (margin.base.equity, margin.quote.equity) == (D('12.5'), 140)
  assert margin.quote.collateral_id == 'aster:spot:USDT'


async def test_requests(info: AsyncMock):
  """One for all pairs of an account under a `ttl`, and one each without."""
  first = market()
  second = SpotMarket(shared=first.shared, symbol='BTCUSDT')
  for pair_market in (first, second):
    await pair_market.margin(ttl=TTL)
    await pair_market.balances(ttl=TTL)
  exchange = SpotExchange(shared=first.shared)
  await exchange.balance('USDT', ttl=TTL)
  assert info.await_count == 1
  await first.margin()
  assert info.await_count == 2
  await first.balances()
  await exchange.balance('USDT')
  assert info.await_count == 4


async def test_no_testnet(info: AsyncMock):
  """Its account information omits funded balances."""
  with pytest.raises(NotSupported, match='testnet'):
    await market(mainnet=False).margin()
  assert info.await_count == 0


async def test_no_perpetuals(info: AsyncMock):
  """Aster does not document how it margins every order."""
  with pytest.raises(NotSupported):
    await PerpMarket(shared=market().shared, symbol='BTCUSDT').margin()
