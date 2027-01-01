"""`market.margin()`: sizing from one snapshot, and the reads behind it (ADR 0102)."""

import asyncio
from itertools import permutations
import random
from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from decimal import ROUND_DOWN, Decimal, localcontext

import pytest
from typing_extensions import Any, Literal, cast

from tribulnation.sdk import NotSupported
from tribulnation.sdk.core.concurrency import SharedReads
from tribulnation.sdk.market import (
  Balance,
  CashMargin,
  Collateral,
  Funds,
  Hold,
  LeveragedMargin,
  MarginMarket,
  Market,
  PerpCollateral,
  Position,
  RemainingPositionLimit,
  SpotBalances,
  SpotCollateralIds,
  SpotMarket,
)

D = Decimal
NOW = datetime(2026, 12, 31, tzinfo=timezone.utc)
SECOND = timedelta(seconds=1)
SIDES: list[tuple[Literal['buy', 'sell'], int]] = [('buy', 1), ('sell', -1)]


def funds(id: str, free: str) -> Funds:
  """A collateral with `free` of it free."""
  return Funds(collateral_id=id, equity=D(1000), free_collateral=D(free))


def cash(base: str = '3', quote: str = '500') -> CashMargin:
  """A spot snapshot."""
  return CashMargin(
    as_of=NOW, base=funds('v:spot:B', base), quote=funds('v:spot:Q', quote)
  )


def leveraged(
  position: str = '0',
  free: str = '100',
  leverage: str = '5',
  long: str | None = None,
  short: str | None = None,
  mark: str = '100',
  turns_around: bool = True,
) -> LeveragedMargin:
  """A perpetual's snapshot: by default 100 free at 5x, without limits."""
  return LeveragedMargin(
    as_of=NOW,
    funding=funds('v:perp', free),
    rate=D(1),
    leverage=D(leverage),
    counted_position=D(position),
    limits=RemainingPositionLimit(
      long=None if long is None else D(long), short=None if short is None else D(short)
    ),
    mark=D(mark),
    turns_around=turns_around,
    maintenance_ratio=D('0.1'),
  )


@pytest.mark.parametrize(
  ('side', 'position', 'expected'),
  [
    ('buy', '0', '5'),
    ('buy', '-9', '5'),
    ('sell', '9', '3'),  # the free base
    ('sell', '2', '2'),  # the position
    ('sell', '0', '0'),
    ('sell', '-9', '0'),
  ],
)
def test_cash_sizes_by_what_the_order_spends(side: Any, position: str, expected: str):
  """A buy spends the free quote; a sell needs both the free base and the position."""
  assert cash().available_qty(side, D(100), D(position)) == D(expected)


def test_cash_hold():
  """A buy holds the quote, a sell the base, whatever the position."""
  assert cash().hold(D(2), D(100), D(7)) == Hold(
    collateral_id='v:spot:Q', amount=D(200)
  )
  assert cash().hold(D(-2), D(100), D(0)) == Hold(collateral_id='v:spot:B', amount=D(2))


@pytest.mark.parametrize(
  ('before', 'position', 'side', 'expected'),
  [
    ('0', '0', 'buy', '5'),  # 100 free at 5x, at a price of 100
    ('2', '2', 'buy', '5'),  # the free collateral counts the position already
    ('2', '2', 'sell', '7'),  # closes 2 free of margin, then opens 5
    ('0', '1', 'buy', '4'),  # a fill since: its margin is gone
    ('0', '1', 'sell', '5'),  # closes that 1, then opens what its margin left
    ('0', '-1', 'sell', '4'),
    ('2', '1', 'buy', '5'),  # shrank since: what that freed is not counted
    ('2', '-3', 'sell', '4'),  # turned around: 1 more than was held
    ('0', '9', 'buy', '0'),
    ('0', '9', 'sell', '9'),  # closing never needs margin
  ],
)
def test_leveraged_sizes_from_the_position_given(
  before: str, position: str, side: Any, expected: str
):
  """Exact for the snapshot's own position, a lower bound for another."""
  assert leveraged(before).available_qty(side, D(100), D(position)) == D(expected)


@pytest.mark.parametrize(
  ('before', 'position', 'side', 'expected'),
  [
    ('0', '0', 'buy', '3'),
    ('0', '0', 'sell', '1'),
    ('2', '2', 'sell', '3'),  # closing 2 is not limited, opening 1 is
    ('2', '3', 'buy', '2'),  # 1 of the room for 3 is used
    ('2', '1', 'buy', '2'),  # shrank since: every change uses room
    ('0', '-1', 'buy', '3'),  # closes 1, then opens 2 of the room for 3
    ('2', '3', 'sell', '3'),  # closes 3; the 1 it grew by uses the room for 1
    ('0', '-1', 'sell', '0'),
  ],
)
def test_leveraged_stays_within_the_limits(
  before: str, position: str, side: Any, expected: str
):
  """The room of 300 long and 100 short is measured from the snapshot's position."""
  margin = leveraged(before, long='300', short='100')
  assert margin.available_qty(side, D(100), D(position)) == D(expected)


@pytest.mark.parametrize(
  ('side', 'price', 'expected'),
  [
    ('buy', '80', '5'),  # margined at the mark: 100 * 5 / 100
    ('buy', '125', '2'),  # at 125, and 25 lost on filling: 100 / (25 + 25)
    ('sell', '125', '4'),  # at its own price: 100 * 5 / 125
    ('sell', '80', '2.5'),  # at the mark, and 20 lost: 100 / (20 + 20)
  ],
)
def test_opening_costs_the_worse_price_and_the_loss_on_filling(
  side: Any, price: str, expected: str
):
  """Whichever price the venue margins at; `hold` says the same."""
  margin = leveraged(mark='100')
  qty = margin.available_qty(side, D(price), D(0))
  assert qty == D(expected)
  assert margin.hold(qty if side == 'buy' else -qty, D(price), D(0)).amount == 100


def test_what_closing_loses_does_not_fund_the_other_side():
  """At 50x, closing 10 at 5 below the mark loses 50 of the 100: the rest opens 50 / 7."""
  margin = replace(leveraged(mark='100', position='10'), leverage=D(50))
  assert margin.funding.free_collateral == 100
  assert margin.available_qty('sell', D(95), D(10)) == (10 + D(50) / 7).quantize(
    D('1e-26'), ROUND_DOWN
  )


@pytest.mark.parametrize(
  ('qty', 'price', 'position', 'expected'),
  [
    ('-10', '100', '10', '0'),  # at the mark, the position's margin is enough
    ('-10', '98', '10', '20'),  # loses 2 a unit
    ('-10', '105', '10', '5'),  # 105 / 10 a unit, where the position has 100 / 10
    ('10', '98', '-10', '0'),
    ('10', '105', '-10', '55'),  # both
    ('-12', '98', '10', '44'),  # closes 10, then opens 2 at 100 / 10 + 2
  ],
)
def test_what_a_closing_order_holds(qty: str, price: str, position: str, expected: str):
  """At 10x and a mark of 100: its loss beyond the mark, and its margin above it."""
  margin = leveraged(position, leverage='10')
  assert margin.hold(D(qty), D(price), D(position)).amount == D(expected)


@pytest.mark.parametrize('free', ['0', '15'])
def test_a_close_is_offered_whatever_it_holds(free: str):
  """At 5 below the mark it holds 50, more than is free: that is not a reason to refuse it."""
  margin = leveraged('10', free=free, leverage='10')
  assert margin.hold(D(-10), D(95), D(10)).amount == 50
  assert margin.available_qty('sell', D(95), D(10)) == 10


def test_two_orders_sized_from_one_snapshot_share_the_pool():
  """The one that closes first: it is offered in full, so the other must leave what it holds."""
  margin = leveraged('10', leverage='10', turns_around=False)
  ask = margin.available_qty('sell', D(98), D(10))
  held = margin.hold(-ask, D(98), D(10)).amount
  assert (ask, held) == (10, 20)
  left = replace(margin, funding=funds('v:perp', str(100 - held)))
  assert left.available_qty('buy', D(100), D(10)) == 8


def test_holds_of_orders_placed_together_add_up():
  """With no more free than the holds add up to, every order fits, in any order: on venues
  that keep each order's loss while it rests, and on those that margin the larger side at the
  orders' prices. Whichever of the orders counts as the closing one."""
  rng = random.Random(1401)
  for _ in range(5_000):
    leverage, mark = D(rng.choice([5, 10, 20, 50])), D(100)
    position = D(rng.randint(-10, 10))
    margin = leveraged(str(position), leverage=str(leverage))
    orders: list[tuple[Decimal, Decimal]] = []
    left, held = position, D(0)
    for _ in range(rng.choice([2, 3])):
      qty = D(rng.choice([-1, 1]) * rng.randint(1, 12))
      price = mark + D(rng.randint(-500, 500)) / 100
      held += margin.hold(qty, price, left).amount
      orders.append((qty, price))
      if left * qty < 0:
        left += min(abs(left), abs(qty)) * (1 if qty > 0 else -1)

    def loss(qty: Decimal, price: Decimal) -> Decimal:
      """What an order loses beyond the mark."""
      return max(qty * (price - mark), D(0))

    own = abs(position) * mark / leverage
    lost = sum((loss(*order) for order in orders), D(0))
    ulp = D('1e-20')
    sides = [
      max(sign * position, D(0)) * mark / leverage
      + sum((abs(q) * p / leverage for q, p in orders if q * sign > 0), D(0))
      for sign in (1, -1)
    ]
    assert max(sides) + lost - own <= held + ulp
    for fills in permutations(orders):
      now = position
      for qty, _ in fills:
        now += qty
        assert abs(now) * mark / leverage + lost - own <= held + ulp


def test_two_quotes_share_one_pool():
  """Holds are in the pool's own units: those of both markets add up, and together they
  never pass its free collateral."""
  rng = random.Random(622)
  for _ in range(5_000):
    free = D(rng.randint(1, 10_000)) / 7
    usdt, usdc = (
      replace(
        leveraged(free=str(free), leverage=str(rng.randint(1, 50)), mark=str(mark)),
        rate=D(str(round(rng.uniform(0.9, 1.1), 6))),
      )
      for mark in (rng.randint(1, 900), rng.randint(1, 900))
    )
    price = D(rng.randint(1, 900))
    part = usdt.available_qty('buy', price, D(0)) * D(str(rng.random()))
    first = usdt.hold(part, price, D(0))
    with localcontext(rounding=ROUND_DOWN):
      rest = free - first.amount
    left = replace(usdc, funding=replace(usdc.funding, free_collateral=rest))
    second = left.hold(-left.available_qty('sell', price, D(0)), price, D(0))
    assert first.collateral_id == second.collateral_id
    with localcontext(prec=80):
      assert first.amount + second.amount <= free


def test_the_rate_applies_to_what_orders_cost_not_to_the_limits():
  """At 2 pool units per quote unit, 100 free opens half; 300 of room is still 3 units."""
  margin = replace(leveraged('1'), rate=D(2))
  assert margin.available_qty('buy', D(100), D(1)) == D('2.5')
  assert margin.hold(D('2.5'), D(100), D(0)).amount == 100
  # closing 1 at 10 below the mark loses 20 of the 100; the rest opens 80 / 60
  assert margin.available_qty('sell', D(90), D(1)) == (1 + D(80) / 60).quantize(
    D('1e-27'), ROUND_DOWN
  )
  limited = replace(margin, funding=funds('v:perp', '9000'))
  limited = replace(limited, limits=RemainingPositionLimit(long=D(300)))
  assert limited.available_qty('buy', D(100), D(1)) == 3


@pytest.mark.parametrize('before', ['2', '0', '-2'])
def test_an_order_only_closes_where_none_turns_around(before: str):
  """Whatever position the snapshot has; without one to close, it opens as ever."""
  margin = leveraged(before, turns_around=False)
  assert margin.available_qty('sell', D(100), D(1)) == 1
  assert margin.available_qty('buy', D(100), D(-1)) == 1
  assert margin.available_qty('buy', D(100), D(0)) == 5


@pytest.mark.parametrize('price', ['50', '100'])
def test_limits_count_at_the_mark(price: str):
  """300 of room at a mark of 100 is 3 base units, however low the order's price."""
  assert leveraged(long='300').available_qty('buy', D(price), D(0)) == 3


def test_no_free_collateral_only_closes():
  """An account under water can still close."""
  margin = leveraged('2', free='-50')
  assert margin.available_qty('buy', D(100), D(2)) == 0
  assert margin.available_qty('sell', D(100), D(2)) == 2


@pytest.mark.parametrize('margin', [cash(), leveraged()])
@pytest.mark.parametrize('price', ['0', '-1'])
def test_a_price_that_sizes_nothing_is_refused(margin: Any, price: str):
  """Rather than an infinite or negative quantity."""
  with pytest.raises(ValueError):
    margin.available_qty('buy', D(price), D(0))


def test_snapshots_are_immutable():
  """Down to the funds: nothing a caller does reaches the shared answers."""
  for obj, name in (
    (cash(), 'base'),
    (leveraged(), 'leverage'),
    (cash().base, 'equity'),
  ):
    with pytest.raises(FrozenInstanceError):
      setattr(obj, name, D(0))


def test_what_is_available_is_held_within_the_free_collateral():
  """For random prices, positions and sizes, on both sides and both kinds. An order that only
  closes is always offered, whatever it holds."""
  rng = random.Random(1395)

  def number(top: float) -> Decimal:
    """A random positive number of random precision."""
    return D(str(round(rng.uniform(0, top), rng.randrange(9)))) + D('0.00000001')

  for _ in range(20_000):
    price, free = number(rng.choice([0.01, 3, 90_000])), number(10_000)
    before, position = (
      number(50) * rng.choice([-1, 0, 1]),
      number(50) * rng.choice([-1, 1]),
    )
    leverage = rng.choice([D(1), D(3), D('12.5'), D(100), 1 / D('0.326')])
    margin = LeveragedMargin(
      as_of=NOW,
      funding=Funds(collateral_id='v:perp', equity=free, free_collateral=free),
      rate=rng.choice([D(1), D('0.9998'), 1 / D(3), number(2)]),
      leverage=leverage,
      counted_position=before,
      limits=RemainingPositionLimit(long=rng.choice([None, number(9_000)])),
      mark=rng.choice([price, price * number(2), number(90_000)]),
      turns_around=True,
      maintenance_ratio=D(0),
    )
    spot = CashMargin(as_of=NOW, base=margin.funding, quote=margin.funding)
    for side, sign in SIDES:
      for m in (margin, spot):
        qty = m.available_qty(side, price, position)
        assert qty >= 0
        if m is spot or qty > max(-sign * position, D(0)):
          assert m.hold(sign * qty, price, position).amount <= free
      closing = max(-sign * position, D(0))
      assert margin.available_qty(side, price, position) >= closing


def test_never_more_than_a_venue_that_margins_every_fill():
  """After fills since the snapshot, still within what the venue has left."""
  rng = random.Random(1395)
  for _ in range(5_000):
    price, leverage = D(rng.randint(1, 500)), D(rng.randint(1, 20))
    equity, cap = D(rng.randint(1, 9_999)), D(rng.randint(1, 9_999))
    before, position = D(rng.randint(-20, 20)), D(rng.randint(-20, 20))

    def left(p: Decimal, sign: int) -> tuple[Decimal, Decimal]:
      """The venue's free collateral and room for `sign`, with a position of `p`."""
      return equity - abs(p) * price / leverage, cap - max(sign * p, D(0)) * price

    margin = leveraged(
      str(before),
      free=str(left(before, 1)[0]),
      leverage=str(leverage),
      mark=str(price),
      long=str(max(left(before, 1)[1], D(0))),
      short=str(max(left(before, -1)[1], D(0))),
    )
    for side, sign in SIDES:
      free, room = left(position, sign)
      opening = margin.available_qty(side, price, position) - max(
        -sign * position, D(0)
      )
      ulp = D('1e-20')
      assert opening <= max(free * leverage / price, D(0)) + ulp or opening == 0
      assert opening <= max(room / price, D(0)) + ulp or opening == 0


# ── The reads behind it ──────────────────────────────────────────────────────


class Account:
  """A venue account with one read of positions and pool, and one of leverage."""

  def __init__(self):
    self.reads = SharedReads()
    self.sent: list[str] = []
    self.size, self.free = D(0), D(100)
    self.split = False
    self.isolated = False
    self.funding: Collateral | None = None
    self.mark: Decimal | None = D(100)

  async def read(self, key: str, ttl: timedelta | None) -> Any:
    """Ask for `key` through the shared reads, 10 ms away."""

    async def fetch():
      self.sent.append(key)
      await asyncio.sleep(0.005)
      state = (self.size, self.free)
      await asyncio.sleep(0.005)
      return state

    return await self.reads.read(key, fetch, ttl=ttl)


class Perp:
  """A margin market of `account`, reading as a venue's does."""

  id = 'v:perp:BTC'

  def __init__(self, account: Account, composes: bool = True):
    self.account = account
    self.COMPOSES_MARGIN = composes
    self.MARGIN_TURNS_AROUND = True

  async def position(self, *, ttl: timedelta | None = None) -> Position:
    return Position(size=(await self.account.read('account', ttl))[0])

  async def collateral(self, *, ttl: timedelta | None = None) -> PerpCollateral:
    key = 'balance' if self.account.split else 'account'
    return PerpCollateral(
      equity=D(100),
      free_collateral=(await self.account.read(key, ttl))[1],
      initial_margin=D(0),
      maintenance_margin=D(10),
      leverage=D(0),
      margin_mode='isolated' if self.account.isolated else 'cross',
    )

  async def leverage(self, *, ttl: timedelta | None = None) -> Decimal:
    await self.account.read('leverage', ttl)
    return D(5)

  async def remaining_position_limit(self, *, ttl: timedelta | None = None) -> Any:
    await self.account.read('account', ttl)
    return RemainingPositionLimit()

  async def collateral_id(self) -> str:
    return 'v:perp'

  async def margin_orders(self, *, ttl: timedelta | None):
    """The default."""
    await MarginMarket.margin_orders(cast(Any, self), ttl=ttl)

  async def margin_funding(self, *, ttl: timedelta | None) -> Collateral:
    if self.account.funding is not None:
      return self.account.funding
    else:
      return await MarginMarket.margin_funding(cast(Any, self), ttl=ttl)

  async def margin_maintenance_ratio(self, *, ttl: timedelta | None) -> Decimal:
    """The default."""
    return await MarginMarket.margin_maintenance_ratio(cast(Any, self), ttl=ttl)

  async def margin_rate(self, *, ttl: timedelta | None) -> Decimal:
    """The default."""
    return await MarginMarket.margin_rate(cast(Any, self), ttl=ttl)

  async def margin_limits(self, *, ttl: timedelta | None) -> RemainingPositionLimit:
    """The default."""
    return await MarginMarket.margin_limits(cast(Any, self), ttl=ttl)

  async def margin_mark(self, *, ttl: timedelta | None) -> Decimal:
    if self.account.mark is None:
      return await MarginMarket.margin_mark(cast(Any, self), ttl=ttl)
    else:
      return self.account.mark

  async def margin(self, ttl: timedelta | None = None) -> LeveragedMargin:
    return await MarginMarket.margin(cast(Any, self), ttl=ttl)


async def test_a_fresh_snapshot_asks_for_each_thing_once():
  """`None` takes nothing from before the call, and still does not repeat a request."""
  account = Account()
  market = Perp(account)
  await market.position(ttl=SECOND)
  account.free = D(50)
  margin = await market.margin()
  assert account.sent == ['account', 'account', 'leverage']
  assert margin.funding == Funds(
    collateral_id='v:perp', equity=D(100), free_collateral=D(50)
  )
  assert margin.leverage == 5 and margin.maintenance_ratio == D('0.1')
  assert timedelta(0) <= datetime.now(timezone.utc) - margin.as_of < SECOND


async def test_markets_of_one_account_share_their_requests():
  """Twenty markets at once cost what one does, also where the parts are read apart."""
  account = Account()
  account.split = True
  markets = [Perp(account) for _ in range(20)]
  await asyncio.gather(*(m.margin(SECOND) for m in markets))
  assert sorted(account.sent) == ['account', 'balance', 'leverage']


async def test_the_pool_is_never_older_than_the_position():
  """A fill after the balance was read, in the position but not in the free collateral,
  would be offered twice: the balance is read again."""
  account = Account()
  account.split = True
  market = Perp(account)
  await market.collateral(ttl=SECOND)
  account.size, account.free = D(4), D(20)
  margin = await market.margin(SECOND)
  assert (margin.counted_position, margin.funding.free_collateral) == (4, 20)
  assert account.sent.count('balance') == 2


@pytest.mark.parametrize('ttl', [None, SECOND])
async def test_resting_orders_are_read_before_the_position(ttl: timedelta | None):
  """A position stored from before them is read again: an order missing from the list may
  have filled since. Later parts get the same list, and markets share it."""

  class Resting(Perp):
    async def margin_orders(self, *, ttl: timedelta | None):
      await self.account.read('orders', ttl)
      answered.append(datetime.now(timezone.utc))

    async def margin_funding(self, *, ttl: timedelta | None) -> Collateral:
      await self.account.read('orders', ttl)
      return await super().margin_funding(ttl=ttl)

  answered: list[datetime] = []
  account = Account()
  await account.read('account', SECOND)
  account.sent.clear()
  margin = await Resting(account).margin(ttl)
  assert account.sent == ['orders', 'account', 'leverage']
  assert margin.as_of < answered[0]
  account.sent.clear()
  await asyncio.gather(*(Resting(account).margin(timedelta(0)) for _ in range(5)))
  assert account.sent == ['orders', 'account', 'leverage']


async def test_a_stored_pool_is_not_used_with_a_position_read_apart():
  """A position that does not go through `SharedReads` may count a fill the pool lacks."""

  class Apart(Perp):
    async def position(self, *, ttl: timedelta | None = None) -> Position:
      return Position(size=self.account.size)

  account = Account()
  await account.read('account', SECOND)
  account.size, account.free = D(4), D(20)
  margin = await Apart(account).margin(ttl=SECOND)
  assert (margin.counted_position, margin.funding.free_collateral) == (4, 20)


async def test_as_of_is_the_oldest_answer():
  """A shared answer from before the call dates the snapshot."""
  account = Account()
  market = Perp(account)
  before = datetime.now(timezone.utc)
  await market.position(ttl=SECOND)
  await asyncio.sleep(0.1)
  margin = await market.margin(SECOND)
  assert account.sent == ['account', 'leverage']
  assert abs(margin.as_of - before) < timedelta(seconds=0.05)


async def test_isolated_positions_are_refused():
  """Their bucket is not what funds new orders."""
  account = Account()
  account.isolated = True
  with pytest.raises(NotSupported, match='isolated'):
    await Perp(account).margin()


async def test_isolated_positions_open_from_the_pool_the_venue_names():
  """The pool funds the order; the bucket still gives the maintenance ratio."""
  account = Account()
  account.isolated = True
  account.funding = Collateral(equity=D(900), free_collateral=D(700))
  margin = await Perp(account).margin()
  assert (margin.funding.equity, margin.funding.free_collateral) == (900, 700)
  assert margin.maintenance_ratio == D('0.1')


async def test_a_market_without_a_mark_is_refused():
  """What opening costs is not known without it."""
  account = Account()
  account.mark = None
  with pytest.raises(NotSupported):
    await Perp(account).margin()


async def test_a_venue_opts_in():
  """Unchecked markets refuse, of every kind, before any request."""
  market = Perp(Account(), composes=False)
  for cls in (Market, SpotMarket, MarginMarket):
    assert cls.COMPOSES_MARGIN is False
    with pytest.raises(NotSupported, match='v:perp:BTC'):
      await cls.margin(cast(Any, market))
  assert market.account.sent == []


class Spot:
  """A spot market with 2 of 3 base and 40 of 50 quote free."""

  COMPOSES_MARGIN = True

  async def balances(self, *, ttl: timedelta | None = None) -> SpotBalances:
    """The balances, for the snapshot's own `ttl` only."""
    assert ttl == SECOND
    return SpotBalances(
      base=Balance(total=D(3), free=D(2)), quote=Balance(total=D(50), free=D(40))
    )

  async def margin_balances(self, *, ttl: timedelta | None) -> SpotBalances:
    """What a venue overrides."""
    return await SpotMarket.margin_balances(cast(Any, self), ttl=ttl)

  async def collateral_ids(self) -> SpotCollateralIds:
    """One pool per asset."""
    return SpotCollateralIds(base='v:spot:B', quote='v:spot:Q')


async def test_spot_snapshots_its_balances():
  """The free balances, with the collateral IDs orders reserve on."""
  margin = await SpotMarket.margin(cast(Any, Spot()), ttl=SECOND)
  assert margin.base == Funds(
    collateral_id='v:spot:B', equity=D(3), free_collateral=D(2)
  )
  assert margin.quote.free_collateral == 40


async def test_a_venue_may_refuse_the_balances_of_an_account():
  """E.g. when they back other positions too."""

  class Shared(Spot):
    async def margin_balances(self, *, ttl: timedelta | None) -> SpotBalances:
      raise NotSupported('Balances back open positions')

  with pytest.raises(NotSupported, match='back open positions'):
    await SpotMarket.margin(cast(Any, Shared()))
