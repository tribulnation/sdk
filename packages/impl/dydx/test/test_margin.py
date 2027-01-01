"""`margin()`: what the subaccount can order, the states it refuses, and its requests."""

import asyncio
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from typing_extensions import Any, Callable, cast

from typed_dydx import Dydx
from typed_dydx.protos.dydxprotocol import clob
from tribulnation.dydx.market.impl.mixin import Shared
from tribulnation.dydx.market.market import Market
from tribulnation.sdk.core import ApiError, NotSupported

D = Decimal
TTL = timedelta(seconds=5)
ETH, BTC = 'ETH-USD', 'BTC-USD'


def perpetual(ticker: str, pair: str, **fields: Any) -> dict[str, Any]:
  """A market at an oracle price of 100, 10x while its open interest is below 50 000."""
  row: dict[str, Any] = {
    'ticker': ticker,
    'clobPairId': pair,
    'status': 'ACTIVE',
    'marketType': 'CROSS',
    'oraclePrice': '100',
    'openInterest': D(100),
    'initialMarginFraction': D('0.1'),
    'maintenanceMarginFraction': D('0.05'),
    'openInterestLowerCap': D(50_000),
    'openInterestUpperCap': D(100_000),
  }
  return {**row, **fields}


@dataclass
class Venue:
  """The indexer and chain reads, recording each request."""

  markets: dict[str, dict[str, Any]] = field(
    default_factory=lambda: {ETH: perpetual(ETH, '1'), BTC: perpetual(BTC, '0')}
  )
  equity: Decimal = D(1000)
  held: dict[int, dict[str, str]] = field(default_factory=dict[int, dict[str, str]])
  """Signed sizes by subaccount and market."""
  custom: dict[int, int] = field(default_factory=dict[int, int])
  """The subaccount's own margin fractions, in ppm by CLOB pair."""
  free: Decimal | None = None
  """The indexer's `freeCollateral`; by default at the base margin fractions."""
  requests: list[str] = field(default_factory=list[str])

  def positions(self) -> list[dict[str, Any]]:
    """Every position of the parent and its children, a closed one of a child included."""
    rows: list[dict[str, Any]] = [
      {
        'market': market,
        'status': 'OPEN',
        'subaccountNumber': number,
        'size': size,
        'side': 'LONG' if D(size) > 0 else 'SHORT',
        'entryPrice': '100',
      }
      for number, sizes in self.held.items()
      for market, size in sizes.items()
    ]
    closed: dict[str, Any] = {'market': ETH, 'status': 'CLOSED', 'size': '0'}
    return [*rows, {**closed, 'subaccountNumber': 256}]

  def subaccount(self, number: int) -> dict[str, Any]:
    """One subaccount, as the indexer margins it."""
    rows = [p for p in self.positions() if p['subaccountNumber'] == number]
    margin = sum((abs(D(p['size'])) * 10 for p in rows), D(0))
    return {
      'subaccount': {
        'equity': str(self.equity),
        'freeCollateral': str(self.equity - margin if self.free is None else self.free),
        'openPerpetualPositions': {p['market']: p for p in rows},
      }
    }

  def settings(self) -> clob.QueryLeverageResponse:
    """The chain's leverage settings."""
    return clob.QueryLeverageResponse(
      clob_pair_leverage=[
        clob.ClobPairLeverageInfo(clob_pair_id=pair, custom_imf_ppm=ppm)
        for pair, ppm in self.custom.items()
      ]
    )

  async def answer(self, name: str, value: Callable[[], Any]) -> Any:
    """Record a request, then answer it after a pause."""
    self.requests.append(name)
    await asyncio.sleep(0)
    return value()

  def shared(self) -> Shared:
    """One address over these reads, with the market list cached as opening a market does."""

    async def get_markets() -> Any:
      """The market list."""
      rows = {k: dict(v) for k, v in self.markets.items()}
      return await self.answer('markets', lambda: {'markets': rows})

    async def list_parent_positions(address: str, *, parent_subaccount: int) -> Any:
      """The parent's and its children's positions."""
      return await self.answer('positions', self.positions)

    async def get_subaccount(*, address: str, subaccount: int) -> Any:
      """One subaccount."""
      name = f'subaccount {subaccount}'
      return await self.answer(name, lambda: self.subaccount(subaccount))

    async def leverage(address: str, *, number: int) -> Any:
      """One subaccount's settings."""
      return await self.answer(f'leverage {number}', self.settings)

    data = SimpleNamespace(
      get_markets=get_markets,
      list_parent_positions=list_parent_positions,
      get_subaccount=get_subaccount,
    )
    chain = SimpleNamespace(clob=SimpleNamespace(leverage=leverage))
    client = SimpleNamespace(indexer=SimpleNamespace(data=data), chain=chain)
    return Shared(
      client=cast(Dydx, client),
      address='dydx1test',
      perpetual_markets=cast(Any, {k: dict(v) for k, v in self.markets.items()}),
    )

  def market(self, ticker: str = ETH, *, subaccount: int = 0) -> Market:
    """A market of one subaccount."""
    return market(self.shared(), ticker, subaccount=subaccount)


def market(shared: Shared, ticker: str, *, subaccount: int = 0) -> Market:
  """A market over shared reads."""
  assert shared.perpetual_markets is not None
  row = shared.perpetual_markets[ticker]
  return Market(shared=shared, perpetual_market=row, subaccount=subaccount)


async def test_figures_when_flat():
  """1000 free at 10x opens 100 at the oracle price; beyond it, the loss is paid too."""
  margin = await Venue().market().margin()
  assert margin.funding.collateral_id == 'dydx:perp'
  assert (margin.funding.equity, margin.funding.free_collateral) == (1000, 1000)
  assert (margin.leverage, margin.mark, margin.counted_position) == (10, 100, 0)
  assert margin.available_qty('buy', D(100), D(0)) == 100
  assert margin.available_qty('sell', D(100), D(0)) == 100
  assert margin.available_qty('buy', D(105), D(0)) == pytest.approx(D(1000) / D('15.5'))
  assert margin.available_qty('sell', D(95), D(0)) == pytest.approx(D(1000) / D(15))


@pytest.mark.parametrize('size', ['20', '-20', '0'])
@pytest.mark.parametrize('side', ['buy', 'sell'])
@pytest.mark.parametrize('price', ['97', '100', '103'])
async def test_the_chain_accepts_what_it_offers(size: str, side: Any, price: str):
  """After the fill, equity still covers the initial margin of the net position."""
  venue = Venue(held={0: {ETH: size}} if D(size) else {})
  margin = await venue.market().margin()
  qty = margin.available_qty(side, D(price), D(size))
  assert qty > 0
  signed = qty if side == 'buy' else -qty
  equity = venue.equity + signed * (100 - D(price))
  assert equity >= abs(D(size) + signed) * 100 / 10


async def test_the_maintenance_ratio():
  """At the current oracle price, not the cached one, and at the listed fraction however
  high the open interest: 5 * 200 * 5% of 1000."""
  venue = Venue(held={0: {ETH: '5'}})
  eth = venue.market()
  venue.markets[ETH].update(oraclePrice='200', openInterest=D(90_000))
  margin = await eth.margin()
  assert margin.maintenance_ratio == D('0.05')


async def test_close_and_turn_around():
  """A long closes with nothing free; what is free opens the other side."""
  venue = Venue(held={0: {ETH: '20'}})
  margin = await venue.market().margin()
  assert margin.funding.free_collateral == 800
  assert margin.available_qty('sell', D(100), D(20)) == 100
  assert margin.available_qty('buy', D(100), D(20)) == 80
  venue.equity = D(200)
  margin = await venue.market().margin()
  assert margin.available_qty('sell', D(100), D(20)) == 20
  assert margin.available_qty('buy', D(100), D(20)) == 0


async def test_free_collateral_is_what_the_chain_leaves():
  """The indexer margins every position at its base fraction. The chain adds what open
  interest and the subaccount's own setting raise, on every market held."""
  venue = Venue(held={0: {BTC: '20'}})
  assert (await venue.market().collateral()).free_collateral == 800
  assert (await venue.market().margin()).funding.free_collateral == 800
  venue.custom = {0: 200_000}
  assert (await venue.market().margin()).funding.free_collateral == 600
  # Halfway between the caps: 0.1 + 0.5 x 0.9 = 0.55, above the setting.
  venue.markets[BTC]['openInterest'] = D(750)
  venue.equity = D(1500)
  assert (await venue.market().margin()).funding.free_collateral == 400
  venue.free = D(300)
  assert (await venue.market().margin()).funding.free_collateral == 300


async def test_the_subaccounts_own_leverage_sizes_orders():
  """A setting of 5x halves what 10x opens."""
  margin = await Venue(custom={1: 200_000}).market().margin()
  assert margin.available_qty('buy', D(100), D(0)) == 50


async def test_open_interest_bounds_what_opens():
  """Above the lower cap the chain asks for more margin, so an order stops at it."""
  venue = Venue()
  venue.markets[ETH]['openInterest'] = D(470)
  margin = await venue.market().margin()
  assert (margin.limits.long, margin.limits.short) == (3_000, 3_000)
  assert margin.available_qty('buy', D(100), D(0)) == 30
  venue.markets[ETH]['openInterest'] = D(600)
  venue.held = {0: {ETH: '2'}}
  margin = await venue.market().margin()
  assert margin.available_qty('buy', D(100), D(2)) == 0
  assert margin.available_qty('sell', D(100), D(2)) == 2
  venue.markets[ETH].update(openInterestLowerCap=D(0), openInterestUpperCap=D(0))
  assert (await venue.market().margin()).limits.long is None


async def test_refuses_a_position_of_a_child_subaccount():
  """`position()` adds a child's position to the parent's, but an order of the parent does
  not close it. The child itself is fine, and so is a child's position elsewhere."""
  venue = Venue(held={0: {ETH: '5'}, 128: {ETH: '-5'}})
  with pytest.raises(NotSupported, match='child subaccount'):
    await venue.market().margin()
  child = await venue.market(subaccount=128).margin()
  assert child.funding.collateral_id == 'dydx:perp.128'
  assert child.counted_position == -5
  venue.held = {0: {ETH: '5'}, 128: {BTC: '-5'}}
  assert (await venue.market().margin()).counted_position == 5


@pytest.mark.parametrize('isolated', [ETH, BTC])
async def test_refuses_an_isolated_market_beside_another(isolated: str):
  """The chain lets a subaccount hold an isolated market only alone."""
  venue = Venue(held={0: {BTC: '1'}})
  venue.markets[isolated]['marketType'] = 'ISOLATED'
  with pytest.raises(NotSupported, match='isolated market'):
    await venue.market().margin()
  venue.held = {0: {isolated: '1'}}
  assert (await venue.market(isolated).margin()).counted_position == 1


async def test_refuses_a_subaccount_below_its_initial_margin():
  """The chain then refuses a closing order that worsens its risk."""
  venue = Venue(held={0: {ETH: '20'}}, equity=D('199.99'))
  with pytest.raises(NotSupported, match='below its initial margin'):
    await venue.market().margin()


@pytest.mark.parametrize('status', ['PAUSED', 'POST_ONLY', 'FINAL_SETTLEMENT'])
async def test_refuses_a_market_as_it_is_now(status: str):
  """The status is read again, not taken from the cached list."""
  venue = Venue()
  m = venue.market()
  venue.markets[ETH]['status'] = status
  with pytest.raises(NotSupported, match='every order'):
    await m.margin()


async def test_refuses_a_leverage_read_before_it_was_lowered():
  """`leverage()` reads the cached list, which the snapshot reloads for the next one."""
  venue = Venue()
  m = venue.market()
  venue.markets[ETH]['initialMarginFraction'] = D('0.2')
  with pytest.raises(NotSupported, match='just changed'):
    await m.margin()
  assert (await m.margin()).leverage == 5


async def test_a_position_closes_while_open_interest_moves_the_leverage():
  """Above the lower cap the maximum changes with every trade. Nothing opens there, so a
  snapshot is not refused for it."""
  venue = Venue(held={0: {ETH: '2'}})
  venue.markets[ETH]['openInterest'] = D(600)
  m = venue.market()
  for open_interest in (610, 620):
    venue.markets[ETH]['openInterest'] = D(open_interest)
    margin = await m.margin()
    assert margin.available_qty('sell', D(100), D(2)) == 2
    assert margin.available_qty('buy', D(100), D(2)) == 0


async def test_needs_the_oracle_price_of_every_market_held():
  """Without one, neither the margin nor the mark is known."""
  venue = Venue(held={0: {BTC: '1'}})
  m = venue.market()
  venue.markets[BTC]['oraclePrice'] = None
  with pytest.raises(ApiError, match='BTC-USD'):
    await m.margin()


EVERY = ['leverage 0', 'markets', 'positions', 'subaccount 0']


@pytest.mark.parametrize('ttl', [None, TTL])
async def test_one_market_sends_four_requests(ttl: timedelta | None):
  """Each read once, the position first."""
  venue = Venue()
  await venue.market().margin(ttl=ttl)
  assert venue.requests[0] == 'positions'
  assert sorted(venue.requests) == EVERY


async def test_markets_share_the_requests_of_one_ttl():
  """Two markets send no more than one; without a `ttl` each asks for itself."""
  venue = Venue()
  shared = venue.shared()
  markets = [market(shared, ticker) for ticker in (ETH, BTC)]
  await asyncio.gather(*(m.margin(ttl=TTL) for m in markets))
  assert sorted(venue.requests) == EVERY
  venue.requests.clear()
  await asyncio.gather(*(m.margin() for m in markets))
  assert sorted(venue.requests) == sorted(EVERY * 2)


async def test_existing_reads_share_with_a_ttl_only():
  """`position`, `collateral` and `leverage` ask afresh without one, and the parent's
  position still adds its children's."""
  venue = Venue(held={0: {ETH: '5'}, 128: {ETH: '-2'}})
  m = venue.market()
  for _ in range(2):
    assert (await m.position()).size == 3
    assert (await m.collateral()).free_collateral == 950
    assert await m.leverage() == 10
  collateral = ['leverage 0', 'markets', 'subaccount 0']
  assert sorted(venue.requests) == sorted(['leverage 0', 'positions', *collateral] * 2)
  venue.requests.clear()
  for _ in range(2):
    await m.position(ttl=TTL)
    await m.collateral(ttl=TTL)
    await m.leverage(ttl=TTL)
  assert venue.requests == []
