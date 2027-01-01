"""Margin snapshots of spot pairs, on Classic and unified accounts, against fake answers."""

import asyncio
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from typing_extensions import Any, cast
from typed_kucoin import KuCoin
from typed_kucoin.schemas import SpotSymbol

from tribulnation.kucoin.market.common import Shared
from tribulnation.kucoin.market.perp import LinearPerpMarket
from tribulnation.kucoin.market.spot import SpotMarket
from tribulnation.kucoin.market.uta import UtaPerpMarket, UtaSpotMarket
from tribulnation.sdk.core import NotSupported

D = Decimal
TTL = timedelta(seconds=5)


def symbol(base: str) -> SpotSymbol:
  """A pair quoted in USDT."""
  row: dict[str, Any] = {
    'symbol': f'{base}-USDT',
    'baseCurrency': base,
    'quoteCurrency': 'USDT',
    'feeCurrency': 'USDT',
    'enableTrading': True,
    'priceIncrement': D('0.1'),
    'baseIncrement': D('0.00001'),
    'baseMinSize': D('0.00001'),
    'baseMaxSize': D(10000),
    'minFunds': D('0.1'),
  }
  return cast(SpotSymbol, row)


class Fake:
  """The account reads of both modes, each counted."""

  def __init__(self):
    self.classic = AsyncMock(
      return_value=[
        {'currency': 'BTC', 'type': 'trade', 'balance': D(3), 'available': D(2)},
        {'currency': 'USDT', 'type': 'trade', 'balance': D(600), 'available': D(500)},
      ]
    )
    currencies: list[dict[str, Any]] = [
      {'currency': 'BTC', 'balance': D(3), 'equity': D(3), 'hold': D(1)},
      {'currency': 'USDT', 'balance': D(600), 'equity': D(600), 'hold': D(100)},
    ]
    self.balance = AsyncMock(return_value={'accounts': [{'currencies': currencies}]})
    self.summary: dict[str, Any] = {'liability': D(0), 'im': D(0)}
    self.overview = AsyncMock(return_value=self.summary)
    self.positions = AsyncMock(return_value=[])
    client = SimpleNamespace(
      account=SimpleNamespace(spot_accounts=self.classic),
      uta=SimpleNamespace(
        account=SimpleNamespace(balance=self.balance, overview=self.overview),
        positions=SimpleNamespace(open_positions=self.positions),
      ),
    )
    self.shared = Shared(
      client=cast(KuCoin, client),
      spot={f'{base}-USDT': symbol(base) for base in ('BTC', 'ETH')},
      account_id='kc',
    )

  def counts(self) -> list[int]:
    """How many times each read of a unified account was sent."""
    return [x.await_count for x in (self.balance, self.overview, self.positions)]


@pytest.fixture
async def fake() -> Fake:
  """A fresh account."""
  return Fake()


@pytest.mark.parametrize('kind', [SpotMarket, UtaSpotMarket])
async def test_spot(fake: Fake, kind: type[SpotMarket]):
  """What orders hold buys and sells nothing."""
  margin = await kind(shared=fake.shared, symbol='BTC-USDT').margin()
  assert margin.available_qty('buy', D(100), D(0)) == 5
  assert margin.available_qty('sell', D(100), D(9)) == 2
  assert margin.available_qty('sell', D(100), D(1)) == 1
  assert margin.hold(D(5), D(100), D(0)).amount == 500
  assert (margin.quote.equity, margin.base.equity) == (600, 3)
  assert margin.quote.collateral_id == 'kc:spot:USDT'


IN_USE: list[tuple[dict[str, Any], list[Any]]] = [
  ({'liability': D('0.01')}, []),
  ({'im': D('0.01')}, []),
  ({}, [{'symbol': 'ETHUSDTM', 'size': D(-1)}]),
]
"""Accounts with a debt, with margin in use and with a position."""


@pytest.mark.parametrize('summary, positions', IN_USE)
async def test_a_unified_account_in_use(
  fake: Fake, summary: dict[str, Any], positions: list[Any]
):
  """Its margin limits spot orders too. Its balances still read."""
  fake.summary.update(summary)
  fake.positions.return_value = positions
  market = UtaSpotMarket(shared=fake.shared, symbol='BTC-USDT')
  with pytest.raises(NotSupported, match='unified account'):
    await market.margin()
  assert (await market.balances()).quote.free == 500


async def test_classic_requests(fake: Fake):
  """One for the markets of an account; afresh without a `ttl`."""
  btc, eth = (
    SpotMarket(shared=fake.shared, symbol=id) for id in ('BTC-USDT', 'ETH-USDT')
  )
  await asyncio.gather(btc.margin(ttl=TTL), eth.margin(ttl=TTL))
  assert fake.classic.await_count == 1
  await btc.margin()
  assert fake.classic.await_count == 2


async def test_unified_requests(fake: Fake):
  """Three for the markets of an account; afresh without a `ttl`."""
  btc, eth = (
    UtaSpotMarket(shared=fake.shared, symbol=id) for id in ('BTC-USDT', 'ETH-USDT')
  )
  await asyncio.gather(btc.margin(ttl=TTL), eth.margin(ttl=TTL))
  assert fake.counts() == [1, 1, 1]
  await btc.margin()
  assert fake.counts() == [2, 2, 2]


@pytest.mark.parametrize('kind', [LinearPerpMarket, UtaPerpMarket])
async def test_perpetuals(fake: Fake, kind: type[LinearPerpMarket]):
  """Refused before any request."""
  market = kind(shared=fake.shared, symbol='XBTUSDTM', contract_multiplier=D('0.001'))
  with pytest.raises(NotSupported):
    await market.margin()
  assert fake.counts() == [0, 0, 0]
