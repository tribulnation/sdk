"""Account reads shared between the markets of a subaccount, with a `ttl` only."""

import asyncio
from collections import Counter
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from typing_extensions import Any, cast

from typed_dydx import Dydx
from typed_dydx.protos.dydxprotocol import clob
from tribulnation.dydx.market.impl.mixin import Shared
from tribulnation.dydx.market.market import Market

TTL = timedelta(seconds=5)
ETH, BTC = 'ETH-USD', 'BTC-USD'
COLLATERAL = {'subaccount 0': 1, 'markets': 1, 'leverage 0': 1}
"""What one `perp_collateral()` asks for."""


def perpetual(ticker: str, pair: int) -> dict[str, Any]:
  """A 10x market at an oracle price of 100."""
  return {
    'ticker': ticker,
    'clobPairId': pair,
    'oraclePrice': Decimal(100),
    'openInterest': Decimal(100),
    'initialMarginFraction': Decimal('0.1'),
    'maintenanceMarginFraction': Decimal('0.05'),
  }


@dataclass
class Venue:
  """The indexer and the chain, counting each request."""

  custom: dict[int, int] = field(default_factory=dict[int, int])
  """The subaccount's own margin fractions, in ppm by CLOB pair."""
  requests: Counter[str] = field(default_factory=Counter[str])

  async def record(self, name: str):
    """Count a request, then pause so that concurrent readers overlap."""
    self.requests[name] += 1
    await asyncio.sleep(0)

  async def get_markets(self) -> Any:
    """The market list."""
    await self.record('markets')
    return {'markets': {ETH: perpetual(ETH, 1), BTC: perpetual(BTC, 0)}}

  async def list_parent_positions(self, address: str, *, parent_subaccount: int) -> Any:
    """2 ETH long."""
    await self.record('positions')
    row: dict[str, Any] = {
      'market': ETH,
      'status': 'OPEN',
      'subaccountNumber': 0,
      'size': '2',
    }
    return [{**row, 'side': 'LONG', 'entryPrice': '100'}]

  async def get_subaccount(self, *, address: str, subaccount: int) -> Any:
    """1000 of equity and 2 ETH long."""
    await self.record(f'subaccount {subaccount}')
    positions = {ETH: {'market': ETH, 'size': '2'}}
    account = {'equity': '1000', 'freeCollateral': '980'}
    return {'subaccount': {**account, 'openPerpetualPositions': positions}}

  async def leverage(self, address: str, *, number: int) -> clob.QueryLeverageResponse:
    """The subaccount's leverage settings."""
    await self.record(f'leverage {number}')
    return clob.QueryLeverageResponse(
      clob_pair_leverage=[
        clob.ClobPairLeverageInfo(clob_pair_id=pair, custom_imf_ppm=ppm)
        for pair, ppm in self.custom.items()
      ]
    )

  async def update_leverage(
    self, leverage: dict[int, int], *, subaccount: int, simulate: bool
  ):
    """Set the subaccount's margin fractions."""
    self.custom.update(leverage)

  async def markets(self) -> tuple[Market, Market]:
    """ETH and BTC of one subaccount, with the market list cached and nothing counted."""
    client = SimpleNamespace(
      indexer=SimpleNamespace(data=self),
      chain=SimpleNamespace(clob=self),
      node=SimpleNamespace(
        require_wallet=lambda: None, update_leverage=self.update_leverage
      ),
    )
    shared = Shared(client=cast(Dydx, client), address='dydx1test')
    rows = await shared.load_markets()
    self.requests.clear()
    return (
      Market(shared=shared, perpetual_market=rows[ETH]),
      Market(shared=shared, perpetual_market=rows[BTC]),
    )


async def test_two_markets_share_the_collateral_reads_of_a_ttl():
  """At once or one after the other, both send no more than one does."""
  venue = Venue()
  eth, btc = await venue.markets()
  a, b = await asyncio.gather(
    eth.perp_collateral(ttl=TTL), btc.perp_collateral(ttl=TTL)
  )
  assert a == b
  assert a.free_collateral == 980
  assert venue.requests == COLLATERAL
  await eth.perp_collateral(ttl=TTL)
  assert venue.requests == COLLATERAL


async def test_two_markets_ask_afresh_without_a_ttl():
  """Neither a stored answer nor a request in flight serves a read without a `ttl`."""
  venue = Venue()
  eth, btc = await venue.markets()
  await eth.perp_collateral(ttl=TTL)
  venue.requests.clear()
  await asyncio.gather(eth.perp_collateral(), btc.perp_collateral())
  assert venue.requests == {name: 2 for name in COLLATERAL}


@pytest.mark.parametrize('ttl', [None, TTL])
async def test_available_notional_shares_with_a_ttl_only(ttl: timedelta | None):
  """Two markets send the collateral reads once. Without a `ttl` each sends its own, and
  `leverage()` asks for the settings again."""
  venue = Venue()
  eth, btc = await venue.markets()
  for market in (eth, btc):
    assert await market.available_notional(ttl=ttl) == 9800
  if ttl is None:
    assert venue.requests == {'subaccount 0': 2, 'markets': 2, 'leverage 0': 4}
  else:
    assert venue.requests == COLLATERAL


@pytest.mark.parametrize(('ttl', 'requests'), [(None, 2), (TTL, 1)])
async def test_leverage_and_position_share_with_a_ttl_only(
  ttl: timedelta | None, requests: int
):
  """Two markets send one request for the settings and one for the positions."""
  venue = Venue()
  eth, btc = await venue.markets()
  assert [await m.leverage(ttl=ttl) for m in (eth, btc)] == [10, 10]
  assert [(await m.perp_position(ttl=ttl)).size for m in (eth, btc)] == [2, 0]
  assert venue.requests == {'leverage 0': requests, 'positions': requests}


async def test_subaccounts_do_not_share():
  """Each subaccount has its own collateral and settings; the market list is one."""
  venue = Venue()
  eth, _ = await venue.markets()
  child = Market(
    shared=eth.shared, perpetual_market=eth.perpetual_market, subaccount=128
  )
  await asyncio.gather(eth.perp_collateral(ttl=TTL), child.perp_collateral(ttl=TTL))
  assert venue.requests == {**COLLATERAL, 'subaccount 128': 1, 'leverage 128': 1}


async def test_set_leverage_drops_the_shared_settings():
  """A read with a `ttl` right after `set_leverage()` sees the new setting."""
  venue = Venue()
  eth, _ = await venue.markets()
  assert await eth.leverage(ttl=TTL) == 10
  await eth.set_leverage(Decimal(5))
  assert await eth.leverage(ttl=TTL) == 5
