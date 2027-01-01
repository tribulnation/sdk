"""Margin snapshots: spot has them, perpetuals do not."""

import asyncio
from datetime import timedelta
from decimal import Decimal as D

import pytest
from tribulnation.bingx.market.markets import BingXSpotMarket
from tribulnation.sdk.core import NotSupported

from .conftest import Fake, symbol_row

TTL = timedelta(seconds=5)


def fund(fake: Fake):
  """2 BTC and 500 USDT free, and some of each in orders."""
  fake.spot_balance.return_value = {
    'balances': [
      {'asset': 'BTC', 'free': D(2), 'locked': D(1)},
      {'asset': 'USDT', 'free': D(500), 'locked': D(100)},
    ]
  }


async def test_spot(fake: Fake):
  """What orders lock buys and sells nothing."""
  fund(fake)
  margin = await fake.btc.margin()
  assert margin.available_qty('buy', D(100), D(0)) == 5
  assert margin.available_qty('sell', D(100), D(9)) == 2
  assert margin.available_qty('sell', D(100), D(1)) == 1
  assert margin.hold(D(5), D(100), D(0)).amount == 500
  assert (margin.quote.equity, margin.base.equity) == (600, 3)
  assert margin.quote.collateral_id == 'bingx:spot:USDT'


async def test_requests(fake: Fake):
  """One for the markets of an account; afresh without a `ttl`."""
  fund(fake)
  fake.market.symbols.return_value = {
    'symbols': [symbol_row('BTC-USDT'), symbol_row('ETH-USDT')]
  }
  eth = BingXSpotMarket(shared=fake.shared, symbol='ETH-USDT')
  await asyncio.gather(*(market.margin(ttl=TTL) for market in (fake.btc, eth)))
  assert fake.spot_balance.await_count == 1
  await fake.btc.margin()
  assert fake.spot_balance.await_count == 2


async def test_perpetuals(fake: Fake):
  """Refused before any request: BingX does not say how it margins every order."""
  with pytest.raises(NotSupported):
    await fake.perp.margin()
  assert fake.swap_account.positions.await_count == 0
