"""How much more position OKX lets the account open."""

from datetime import timedelta
from decimal import Decimal
import asyncio

import pytest
from typing_extensions import Any
from typed_okx import OKX
from tribulnation.sdk.core import MissingData
from tribulnation.sdk.market import PerpMarket
from tribulnation.okx import OkxMarket

from .conftest import Instruments, instrument
from .trading_fakes import Answers, Trading, codes

ID = 'BTC-USDT-SWAP'
DATED = 'BTC-USDT-OTHER-SWAP'


class Limits:
  """An account whose contracts are worth 0.01 BTC at 50000, so 500 each."""

  def __init__(self, client: OKX, monkeypatch: pytest.MonkeyPatch):
    self.row: dict[str, Any] = {
      'instId': ID,
      'instFamily': 'BTC-USDT',
      'lever': Decimal(100),
      'longPosRemainingQuota': Decimal(1_000_000),
      'shortPosRemainingQuota': Decimal(1_000_000),
    }
    self.positions: list[Any] = []
    self.orders: list[Any] = []
    self.tiers: list[Any] = [
      {'maxSz': Decimal(100), 'maxLever': Decimal(100)},
      {'maxSz': Decimal(300), 'maxLever': Decimal(50)},
      {'maxSz': Decimal(900), 'maxLever': Decimal(10)},
    ]
    self.marks: list[Any] = [{'instId': ID, 'markPx': Decimal(50000)}]
    other: Any = {**self.row, 'instId': DATED}
    self.reads = {
      'instruments': Answers([self.row, other]),
      'positions': Answers(self.positions),
    }
    for name, answers in self.reads.items():
      monkeypatch.setattr(client.account, name, answers)
    self.reads['orders'] = Answers(self.orders)
    self.reads['marks'] = Answers(self.marks)
    self.reads['tiers'] = Answers(self.tiers)
    monkeypatch.setattr(client.trade, 'orders_pending', self.reads['orders'])
    monkeypatch.setattr(client.public, 'mark_price', self.reads['marks'])
    monkeypatch.setattr(client.public, 'position_tiers', self.reads['tiers'])


@pytest.fixture
def limits(client: OKX, monkeypatch: pytest.MonkeyPatch, trading: Trading) -> Limits:
  """A flat account, with 1,000,000 left of OKX's own limit."""
  return Limits(client, monkeypatch)


async def room(market: PerpMarket) -> tuple[Decimal | None, Decimal | None]:
  """Long and short, read afresh."""
  left = await market.remaining_position_limit(ttl=None)
  return left.long, left.short


def position(id: str, contracts: int, lever: int) -> dict[str, Any]:
  """A cross position in net mode."""
  return {
    'instId': id,
    'mgnMode': 'cross',
    'posSide': 'net',
    'pos': Decimal(contracts),
    'lever': Decimal(lever),
  }


async def test_the_smaller_bound_counts(swap: PerpMarket, limits: Limits):
  """The tier when flat is that of the maximum leverage; or what OKX says is left."""
  assert await room(swap) == (50_000, 50_000)
  limits.row.update(longPosRemainingQuota=Decimal(1000))
  assert await room(swap) == (1000, 50_000)
  limits.row.update(longPosRemainingQuota='', shortPosRemainingQuota=Decimal(0))
  assert await room(swap) == (50_000, 0)
  limits.tiers.clear()
  assert await room(swap) == (None, 0)


async def test_an_open_position_sets_the_tier(swap: PerpMarket, limits: Limits):
  """At its leverage. It takes room on its own side only."""
  limits.positions.append(position(ID, 50, 20))
  assert await room(swap) == (125_000, 150_000)
  limits.positions[0].update(pos=Decimal(-400), lever=Decimal(50))
  assert await room(swap) == (150_000, 0)


async def test_a_position_without_leverage(swap: PerpMarket, limits: Limits):
  """The instrument's maximum sets the tier."""
  row = position(ID, 10, 3)
  del row['lever']
  limits.positions.append(row)
  assert await room(swap) == (45_000, 50_000)


async def test_an_isolated_position_only_takes_room(swap: PerpMarket, limits: Limits):
  """Orders are cross, so its leverage says nothing of their tier."""
  limits.positions.append({**position(ID, 10, 3), 'mgnMode': 'isolated'})
  assert await room(swap) == (45_000, 50_000)


async def test_the_family_counts_together(swap: PerpMarket, limits: Limits):
  """Its positions and what is left of its open orders, by direction."""
  limits.positions += [position(DATED, 10, 3), position('ETH-USDT-SWAP', 90, 3)]
  resting: Any = {
    'instId': DATED,
    'sz': Decimal(8),
    'accFillSz': Decimal(3),
    'ordId': '1',
  }
  limits.orders += [
    {**resting, 'side': 'buy'},
    {**resting, 'side': 'sell', 'instId': ID},
    {**resting, 'side': 'sell', 'instId': 'ETH-USDT-SWAP'},
  ]
  assert await room(swap) == ((100 - 15) * 500, (100 - 5) * 500)


async def test_open_orders_of_every_page(swap: PerpMarket, limits: Limits):
  """A full page of 100 is followed by the next one."""

  def page(*_: Any, after: str | None, **__: Any) -> list[Any]:
    """101 orders of 0.5 contracts, the newest first."""
    first, last = (101, 1) if after is None else (int(after) - 1, 0)
    order: Any = {'instId': ID, 'side': 'buy', 'accFillSz': Decimal(0)}
    return [
      {**order, 'ordId': str(id), 'sz': Decimal('0.5')} for id in range(first, last, -1)
    ]

  limits.reads['orders'].rows = page
  assert await room(swap) == ((100 - Decimal('50.5')) * 500, 50_000)
  assert [call['after'] for call in limits.reads['orders'].calls] == [None, '2']


async def test_a_missing_mark_or_market(
  swap: PerpMarket, xperp: PerpMarket, limits: Limits
):
  """No value is made up, and a market that the account cannot trade has no limit."""
  limits.marks.clear()
  with pytest.raises(MissingData):
    await room(swap)
  with pytest.raises(NotImplementedError, match='does not list it'):
    await room(xperp)


async def test_markets_share_the_reads(
  venue: OkxMarket, instruments: Instruments, limits: Limits
):
  """20 markets take one round, and one read of tiers per family."""
  ids = [f'C{i}-USDT-SWAP' for i in range(20)]
  [swap] = [row for row in instruments.rows if row['instId'] == ID]
  instruments.rows += [
    instrument(**{**swap, 'instId': id, 'instFamily': id[:-5]}) for id in ids
  ]
  limits.reads['instruments'].rows = [
    {**limits.row, 'instId': id, 'instFamily': id[:-5]} for id in ids
  ]
  limits.marks += [{'instId': id, 'markPx': Decimal(1)} for id in ids]
  markets = [await venue.perp_market(f'perp:{id}') for id in ids]
  await asyncio.gather(*[m.remaining_position_limit() for m in markets])
  await asyncio.gather(*[m.remaining_position_limit() for m in markets])
  assert {name: len(read.calls) for name, read in limits.reads.items()} == {
    'instruments': 1,
    'positions': 1,
    'orders': 1,
    'marks': 1,
    'tiers': 20,
  }


async def test_a_refusal_of_size_drops_the_reads(
  swap: PerpMarket, limits: Limits, trading: Trading
):
  """OKX's position limit codes say that what is shared is out of date."""
  shared = timedelta(hours=1)
  await swap.remaining_position_limit(ttl=shared)
  trading.replies = [codes('54031')]
  [result] = await swap.place_orders([{'type': 'LIMIT', 'qty': '0.01', 'price': 50000}])
  assert isinstance(result, Exception)
  await swap.remaining_position_limit(ttl=shared)
  assert [
    len(limits.reads[n].calls) for n in ('instruments', 'positions', 'orders')
  ] == [
    2,
    2,
    2,
  ]
