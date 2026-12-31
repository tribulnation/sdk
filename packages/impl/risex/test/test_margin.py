"""`market.margin()`: what each side can open, when it is refused, and what it asks."""

import asyncio
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from typing_extensions import Any, cast
from typed_risex import RISEx

from tribulnation.risex.core import Shared
from tribulnation.risex.market.markets import RisexPerpMarket
from tribulnation.sdk.core import NotSupported

D = Decimal
MINUTE = timedelta(minutes=1)


class Page:
  """One page of rows, as a `_paged` walk whose request is counted."""

  def __init__(self, fake: 'Fake', rows: list[Any]):
    self.fake, self.rows = fake, rows

  def via(self, call: Any) -> Any:
    """Iterate without middleware."""

    async def pages():
      """The one page."""
      self.fake.calls.append('positions')
      yield self.rows

    return pages()


@dataclass
class Fake:
  """An account with 1,000 USDC, all free, on markets at a mark of 100 and 5x."""

  size: Decimal = D(0)
  """Signed position in market 1."""
  free: Decimal = D(1000)
  initial: Decimal = D(0)
  leverage: Decimal = D(5)
  margin_mode: int = 0
  isolated: bool = False
  """Whether another market has an isolated position."""
  max_size: Decimal = D(1000)
  listing: dict[str, Any] = field(default_factory=dict[str, Any])
  """Changes to every market's row."""
  orders: list[Any] = field(default_factory=list[Any])
  calls: list[str] = field(default_factory=list[str])
  """Every request, by name."""

  def positions_paged(self, **kwargs: Any) -> Page:
    """`account.positions`."""
    scaled = int(self.size * 10**18)
    row = {'market_id': 1, 'size': scaled, 'avg_entry_price': 100 * 10**18}
    return Page(self, [row] if self.size else [])

  async def position(self, market_id: int, *, account: str) -> Any:
    """`account.position`."""
    self.calls.append(f'position {market_id}')
    return {'position': {'leverage': self.leverage, 'margin_mode': self.margin_mode}}

  async def details(self, address: str) -> Any:
    """`portfolio.details`."""
    self.calls.append('details')
    summary = {
      'cross_margin_balance': D(1000),
      'free_collateral': self.free,
      'total_initial_margin': self.initial,
      'total_maintenance_margin': D(10),
      'account_leverage': D(0),
    }
    other: dict[str, Any] = {
      'market_id': 9,
      'size': D(1),
      'margin_mode': int(self.isolated),
    }
    return {'summary': summary, 'positions': [other]}

  async def all(self, force_refresh: bool | None = None) -> Any:
    """`markets.all`."""
    self.calls.append('markets')
    row: dict[str, Any] = {
      'mark_price': D(100),
      'max_position_size': self.max_size,
      'open_interest': D(100),
      'config': {
        'open_interest_limit': D(600),
        'max_leverage': D(50),
        'unlocked': True,
      },
      'active': True,
      'reduce_only': False,
      **self.listing,
    }
    return {'markets': [row | {'market_id': id} for id in (1, 2, 3)]}

  async def open(self, *, account: str, market_id: int | None = None) -> Any:
    """`orders.open`."""
    self.calls.append('orders' if market_id is None else f'orders {market_id}')
    return {'orders': self.orders}

  def markets(self) -> list[RisexPerpMarket]:
    """Three markets of one account."""
    client = SimpleNamespace(
      credentials=None, account=self, portfolio=self, markets=self, orders=self
    )
    shared = Shared(client=cast(RISEx, client), address='0xabc')
    return [RisexPerpMarket(shared=shared, index_id=id) for id in (1, 2, 3)]


async def test_a_flat_account():
  """1,000 free at 5x opens 50 at a mark of 100, on both sides."""
  margin = await Fake().markets()[0].margin()
  assert (margin.mark, margin.leverage, margin.counted_position) == (100, 5, 0)
  assert margin.funding.collateral_id == 'risex:perp'
  assert margin.available_qty('buy', D(100), D(0)) == 50
  assert margin.available_qty('sell', D(100), D(0)) == 50
  # A sell at 90 takes 20 of margin, at the mark, and loses 10 at once.
  assert margin.hold(D(-2), D(90), D(0)).amount == 60


@pytest.mark.parametrize('sign', [1, -1])
async def test_a_position(sign: int):
  """It grows with what is free. The other way, only what it holds can go."""
  fake = Fake(size=D(10 * sign), free=D(800), initial=D(200))
  margin = await fake.markets()[0].margin()
  grow, close = ('buy', 'sell') if sign > 0 else ('sell', 'buy')
  assert margin.available_qty(grow, D(100), D(10 * sign)) == 40
  assert margin.available_qty(close, D(100), D(10 * sign)) == 10


@pytest.mark.parametrize(
  ('free', 'initial', 'expected'), [(800, 300, 700), (600, 300, 600), (50, 1100, 0)]
)
async def test_the_lower_free_collateral(free: int, initial: int, expected: int):
  """The venue's figure, or the balance less the initial margin; never negative."""
  margin = await Fake(free=D(free), initial=D(initial)).markets()[0].margin()
  assert margin.funding.free_collateral == expected


async def test_the_markets_limits():
  """Its largest position less what is held, as the public read."""
  market = Fake(size=D(3), max_size=D(5)).markets()[0]
  limits, public = (
    (await market.margin()).limits,
    await market.remaining_position_limit(),
  )
  assert (limits.long, limits.short) == (200, 500)
  assert (public.long, public.short) == (200, 500)


@pytest.mark.parametrize(
  ('fake', 'match'),
  [
    (Fake(margin_mode=1), 'isolated margin'),
    (Fake(isolated=True), 'isolated positions'),
    (Fake(leverage=D(51)), 'up to 50'),
    (Fake(leverage=D(0)), 'up to 50'),
    (Fake(listing={'active': False}), 'every order'),
    (Fake(listing={'reduce_only': True}), 'every order'),
    (Fake(orders=[{'market_id': 3, 'side': 0}]), 'order of the account rests'),
  ],
)
async def test_refusals(fake: Fake, match: str):
  """An isolated setting or position, a leverage the market does not allow, a market
  that does not take every order, and an order that rests in any market."""
  with pytest.raises(NotSupported, match=match):
    await fake.markets()[0].margin()


READS = ['details', 'markets', 'orders', 'position 1', 'positions']


@pytest.mark.parametrize('ttl', [None, MINUTE])
async def test_requests_of_one_market(ttl: timedelta | None):
  """Each answer is asked for once, the position first; then again only without a `ttl`."""
  fake = Fake()
  market = fake.markets()[0]
  await market.margin(ttl=ttl)
  assert (fake.calls[0], sorted(fake.calls)) == ('positions', READS)
  await market.margin(ttl=ttl)
  assert len(fake.calls) == (10 if ttl is None else 5)


async def test_requests_of_several_markets():
  """Only the setting is each market's own."""
  fake = Fake()
  await asyncio.gather(*(market.margin(ttl=MINUTE) for market in fake.markets()))
  assert sorted(fake.calls) == sorted([*READS, 'position 2', 'position 3'])
