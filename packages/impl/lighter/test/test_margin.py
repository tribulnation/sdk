"""`margin()` on perpetuals and spot: the figures, the accounts it refuses, its requests."""

import asyncio
import random
from dataclasses import dataclass, field, replace
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from typing_extensions import Any, AsyncIterator, Literal, cast

from typed_core.util import Stream, StreamManager
from typed_lighter import Lighter
from tribulnation.lighter.core import DETAILS_TTL, Shared
from tribulnation.lighter.market import stats
from tribulnation.lighter.market.markets import LighterPerpMarket, LighterSpotMarket
from tribulnation.sdk.core import MissingData, NotSupported

D = Decimal
TTL = timedelta(seconds=5)
UNCAPPED = D(2**56)
ETH, LIT, USDC = 1, 2, 3
SIDES: list[tuple[Literal['buy', 'sell'], int]] = [('buy', 1), ('sell', -1)]


def position(market: int = 1, *, size: str = '0', **fields: Any) -> dict[str, Any]:
  """A cross position entry at 10x, worth its size at a mark of 100."""
  qty = D(size)
  row: dict[str, Any] = {
    'market_id': market,
    'sign': -1 if qty < 0 else 1,
    'position': abs(qty),
    'position_value': abs(qty) * 100,
    'avg_entry_price': D(100),
    'liquidation_price': D(0),
    'initial_margin_fraction': D('10.00'),
    'margin_mode': 0,
    'allocated_margin': D(0),
    'unrealized_pnl': D(0),
  }
  return {**row, **fields}


def asset(asset_id: int, balance: str, **fields: Any) -> dict[str, Any]:
  """A balance: USDC counts as margin, other assets do not."""
  margin = asset_id == USDC
  row: dict[str, Any] = {
    'asset_id': asset_id,
    'margin_mode': 'enabled' if margin else 'disabled',
    'balance': D(0) if margin else D(balance),
    'margin_balance': D(balance) if margin else D(0),
    'locked_balance': D(0),
  }
  return {**row, **fields}


def order(
  qty: str, price: str = '100', market: int = 1, **fields: Any
) -> dict[str, Any]:
  """A limit order on the book: positive buys, negative sells."""
  row: dict[str, Any] = {
    'market_index': market,
    'initial_base_amount': abs(D(qty)),
    'remaining_base_amount': abs(D(qty)),
    'price': D(price),
    'is_ask': D(qty) < 0,
    'type': 'limit',
    'status': 'open',
    'reduce_only': False,
  }
  return {**row, **fields}


def waiting(qty: str, price: str, type: str, **fields: Any) -> dict[str, Any]:
  """An untriggered reduce-only order; `price` is the worst it accepts."""
  return order(qty, price, type=type, status='pending', reduce_only=True, **fields)


def unified(**fields: Any) -> dict[str, Any]:
  """A unified account: 1100 USDC of cross value, 1000 of it free, and 30 LIT."""
  row: dict[str, Any] = {
    'account_trading_mode': 1,
    'total_order_count': 0,
    'total_isolated_order_count': 0,
    'pending_order_count': 0,
    'available_balance': D(1000),
    'cross_asset_value': D(1100),
    'cross_initial_margin_requirement': D(100),
    'cross_maintenance_margin_requirement': D(55),
    'positions': [position()],
    'assets': [asset(USDC, '1100'), asset(LIT, '30')],
  }
  return {**row, **fields}


def perp_detail(market: int = 1) -> dict[str, Any]:
  """A perpetual allowing 50x and orders worth up to 20 000."""
  return {
    'market_id': market,
    'status': 'active',
    'min_initial_margin_fraction': 200,
    'default_initial_margin_fraction': 1_000,
    'maintenance_margin_fraction': 120,
    'order_quote_limit': D(20_000),
    'market_config': {'market_margin_mode': 0, 'force_reduce_only': False},
  }


def spot_detail(market: int, base: int) -> dict[str, Any]:
  """A spot pair quoted in USDC."""
  return {
    'market_id': market,
    'status': 'active',
    'base_asset_id': base,
    'quote_asset_id': USDC,
    'order_quote_limit': D(20_000),
    'is_maker_fee_enabled': False,
    'is_taker_fee_enabled': False,
    'supported_price_decimals': 2,
    'supported_size_decimals': 4,
    'min_base_amount': D(0),
    'min_quote_amount': D(0),
  }


@dataclass
class Venue:
  """The client's transports, recording each request."""

  account: dict[str, Any] = field(default_factory=unified)
  perp: dict[str, Any] = field(default_factory=perp_detail)
  spot: dict[str, Any] = field(default_factory=lambda: spot_detail(2049, LIT))
  open_interest_limit: Decimal = UNCAPPED
  orders: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
  listing: dict[str, Any] = field(default_factory=dict[str, Any])
  """What the orders answer has besides or instead of `orders`."""
  filled: dict[str, Any] | None = None
  """What the account becomes once the orders were listed."""
  marks: dict[int, Decimal] = field(default_factory=lambda: {1: D(100), 2: D(100)})
  account_index: int | None = 7
  """The credentials' account; `None` for a client that only knows the index."""
  requests: list[str] = field(default_factory=list[str])
  subscribed: bool = False

  async def get(self, request: Any) -> dict[str, Any]:
    """`/account`."""
    self.requests.append('account')
    await asyncio.sleep(0)
    return {'accounts': [self.account]}

  async def active(self, *, account_index: int) -> dict[str, Any]:
    """`/accountActiveOrders`, for every market."""
    self.requests.append('orders')
    await asyncio.sleep(0)
    self.account = self.filled or self.account
    return {'orders': list(self.orders), **self.listing}

  async def details(self) -> dict[str, Any]:
    """`/orderBookDetails`."""
    self.requests.append('details')
    await asyncio.sleep(0)
    return {
      'order_book_details': [dict(self.perp), perp_detail(2)],
      'spot_order_book_details': [dict(self.spot), spot_detail(2048, ETH)],
    }

  def market_stats(self, selector: Any) -> StreamManager[Any, Any, Any]:
    """`market_stats/all`, refusing a second subscription as the connection does."""
    row = {
      'open_interest': D(1_000),
      'open_interest_limit': self.open_interest_limit,
    }

    async def connect() -> Stream[Any, Any, Any]:
      """Subscribe."""
      if self.subscribed:
        raise RuntimeError('Already subscribed')
      self.subscribed = True
      self.requests.append(f'stats/{selector}')

      async def frames() -> AsyncIterator[Any]:
        """The snapshot."""
        await asyncio.sleep(0.01)
        yield {
          'market_stats': {
            str(i): {**row, 'market_id': i, 'mark_price': mark}
            for i, mark in self.marks.items()
          }
        }

      async def unsubscribe():
        """Leave the channel."""
        await asyncio.sleep(0)
        self.subscribed = False

      return Stream(None, frames(), unsubscribe)

    return StreamManager(connect)

  def shared(self) -> Shared:
    """One account over these transports."""
    client = SimpleNamespace(
      account_index=self.account_index,
      api=SimpleNamespace(
        account=SimpleNamespace(
          get=self.get, orders=SimpleNamespace(active=self.active)
        ),
        markets=SimpleNamespace(order_book_details=self.details),
      ),
      streams=SimpleNamespace(market_stats=self.market_stats),
    )
    return Shared(client=cast(Lighter, client), public_index=7)

  def rest(self, *orders: dict[str, Any]):
    """Rest these orders, and count them in the account."""
    self.orders = list(orders)
    self.account['total_order_count'] = len(orders)


async def opened(venue: Venue) -> Shared:
  """The account with its market details loaded, as opening any market does."""
  shared = venue.shared()
  await shared.load_details()
  venue.requests.clear()
  return shared


async def perp(venue: Venue) -> LighterPerpMarket:
  """The perpetual."""
  return LighterPerpMarket(shared=await opened(venue), market_index=1)


async def spot(
  venue: Venue, market: int = 2049, base: int = LIT, quote: int = USDC
) -> LighterSpotMarket:
  """A spot pair, LIT/USDC by default."""
  return LighterSpotMarket(
    shared=await opened(venue), market_index=market, base_asset=base, quote_asset=quote
  )


async def test_perp_figures_when_flat():
  """1000 free at 10x opens 100 at the mark; beyond it, the loss is paid as well."""
  margin = await (await perp(Venue())).margin()
  assert margin.funding.collateral_id == 'lighter:spot:3'
  assert (margin.funding.equity, margin.funding.free_collateral) == (1100, 1000)
  assert (margin.leverage, margin.mark, margin.counted_position) == (10, 100, 0)
  assert margin.maintenance_ratio == D('0.05')
  assert margin.available_qty('buy', D(100), D(0)) == 100
  assert margin.available_qty('sell', D(100), D(0)) == 100
  assert margin.available_qty('buy', D(105), D(0)) == pytest.approx(D(1000) / D('15.5'))
  assert margin.available_qty('sell', D(95), D(0)) == pytest.approx(D(1000) / D(15))


async def test_perp_close_and_turn_around():
  """A long closes with nothing free; what is free opens the other side."""
  venue = Venue()
  venue.account['positions'] = [position(size='20')]
  market = await perp(venue)
  margin = await market.margin()
  assert margin.available_qty('sell', D(100), D(20)) == 120
  assert margin.available_qty('buy', D(100), D(20)) == 100
  venue.account['cross_asset_value'] = D(100)
  margin = await market.margin()
  assert margin.available_qty('sell', D(100), D(20)) == 20
  assert margin.available_qty('buy', D(100), D(20)) == 0


async def test_perp_does_not_count_an_isolated_positions_free_margin():
  """`available_balance` adds it; the cross figures leave it out."""
  venue = Venue()
  venue.account['available_balance'] = D(5000)
  venue.account['positions'] = [position(), position(2, margin_mode=1)]
  margin = await (await perp(venue)).margin()
  assert margin.funding.free_collateral == 1000


async def test_perp_limits():
  """The open-interest room both ways, and what one order may be worth, of which turning
  around first uses what it closes, at the highest price a buy may have."""
  venue = Venue()
  venue.account['cross_asset_value'] = D(100_000)
  market = await perp(venue)
  assert (await market.margin()).available_qty('buy', D(100), D(0)) == 200
  venue.account['positions'] = [position(size='-50')]
  margin = await market.margin()
  assert (margin.limits.long, margin.limits.short) == (14_750, 20_000)
  assert margin.available_qty('buy', D(105), D(-50)) * 105 <= 20_000
  venue.account['positions'] = [position(size='50')]
  margin = await market.margin()
  assert (margin.limits.long, margin.limits.short) == (20_000, 14_750)
  venue.open_interest_limit = D(4_000_000_000)
  margin = await market.margin()
  assert (margin.limits.long, margin.limits.short) == (3_000, 3_000)


async def test_perp_refuses_a_position_one_order_cannot_close():
  """Its closing part alone is worth more than one order may be."""
  venue = Venue()
  venue.account['positions'] = [position(size='190')]
  market = await perp(venue)
  await market.margin()
  venue.account['positions'] = [position(size='191')]
  with pytest.raises(NotSupported, match='one order'):
    await market.margin()


@pytest.mark.parametrize(
  ('fields', 'reason'),
  [
    ({'positions': [position(margin_mode=1)]}, 'isolated'),
    ({'cross_asset_value': D('99.99')}, 'initial margin'),
    (
      {'assets': [asset(ETH, '0', margin_mode='enabled', margin_balance=D(1))]},
      'other than USDC',
    ),
    ({'positions': [position(initial_margin_fraction=D('1.99'))]}, 'at most'),
  ],
)
async def test_perp_refuses_accounts(fields: dict[str, Any], reason: str):
  """Accounts whose figures do not say what a new order can use."""
  venue = Venue(account=unified(**fields))
  market = await perp(venue)
  with pytest.raises(NotSupported, match=reason):
    await market.margin()


async def test_perp_accepts_an_asset_that_backs_nothing():
  """One that may count as margin, but does not."""
  venue = Venue()
  venue.account['assets'] = [
    asset(USDC, '1100'),
    asset(ETH, '0', margin_mode='enabled'),
  ]
  assert (await (await perp(venue)).margin()).funding.free_collateral == 1000


@pytest.mark.parametrize(
  ('fields', 'reason'),
  [
    ({'status': 'inactive'}, 'every order'),
    ({'market_config': {'force_reduce_only': True}}, 'every order'),
    ({'market_config': {'market_margin_mode': 1}}, 'isolated'),
    ({'min_initial_margin_fraction': 2_000}, 'at most'),
  ],
)
async def test_perp_refuses_markets_as_they_are_now(
  fields: dict[str, Any], reason: str
):
  """What changed since the details were cached is noticed: they are read again."""
  venue = Venue()
  market = await perp(venue)
  venue.perp.update(fields)
  with pytest.raises(NotSupported, match=reason):
    await market.margin()


async def test_perp_refuses_a_default_leverage_that_was_lowered():
  """On a market never configured, `leverage()` may still say the default of before; the
  next snapshot has the new one."""
  venue = Venue(account=unified(positions=[]))
  market = await perp(venue)
  venue.perp['default_initial_margin_fraction'] = 2_000
  with pytest.raises(NotSupported, match='5x at most'):
    await market.margin()
  assert (await market.margin()).leverage == 5


async def test_the_collateral_id_follows_the_accounts_mode():
  """A switch to classic changes the pool that the same snapshot names."""
  venue = Venue()
  market = await perp(venue)
  assert (await market.margin()).funding.collateral_id == 'lighter:spot:3'
  venue.account['account_trading_mode'] = 0
  assert (await market.margin()).funding.collateral_id == 'lighter:perp'


@pytest.mark.parametrize('ttl', [None, TTL])
async def test_perp_requests(ttl: timedelta | None, monkeypatch: pytest.MonkeyPatch):
  """The orders, then the account, then the statistics, and the details once a minute."""
  now = [1000.0]
  monkeypatch.setattr(asyncio.get_running_loop(), 'time', lambda: now[0])
  venue = Venue()
  monkeypatch.setattr(asyncio, 'sleep', no_sleep(asyncio.sleep))
  market = await perp(venue)
  await market.margin(ttl=ttl)
  assert venue.requests[:2] == ['orders', 'account']
  assert sorted(venue.requests) == ['account', 'details', 'orders', 'stats/all']
  venue.requests.clear()
  now[0] += 10
  await market.margin(ttl=ttl)
  assert sorted(venue.requests) == ['account', 'orders', 'stats/all']
  venue.requests.clear()
  now[0] += DETAILS_TTL.total_seconds()
  await market.margin(ttl=ttl)
  assert sorted(venue.requests) == ['account', 'details', 'orders', 'stats/all']


def no_sleep(sleep: Any) -> Any:
  """`asyncio.sleep` that only yields, for a loop whose clock is stopped."""

  async def pause(_: float):
    """Yield once."""
    await sleep(0)

  return pause


async def test_markets_share_the_requests_of_one_ttl():
  """Perpetuals of one account send no more than one does, and a pair read after them
  nothing; without a `ttl` each reads for itself, in turn."""
  venue = Venue()
  shared = await opened(venue)
  markets = [LighterPerpMarket(shared=shared, market_index=i) for i in (1, 2)]
  pair = LighterSpotMarket(
    shared=shared, market_index=2049, base_asset=LIT, quote_asset=USDC
  )
  await asyncio.gather(*(m.margin(ttl=TTL) for m in markets))
  await pair.margin(ttl=TTL)
  assert sorted(venue.requests) == ['account', 'details', 'orders', 'stats/all']
  venue.requests.clear()
  await asyncio.gather(*(m.margin() for m in markets))
  assert sorted(venue.requests) == sorted(2 * ['account', 'orders', 'stats/all'])


async def test_a_perpetual_after_a_pair_reads_the_account_again():
  """What the pair stored is older than the orders."""
  venue = Venue()
  market = await perp(venue)
  pair = LighterSpotMarket(
    shared=market.shared, market_index=2049, base_asset=LIT, quote_asset=USDC
  )
  await pair.margin(ttl=TTL)
  assert sorted(venue.requests) == ['account', 'details']
  venue.requests.clear()
  await market.margin(ttl=TTL)
  assert venue.requests == ['orders', 'account', 'stats/all']


async def test_requests_do_not_depend_on_what_rests():
  """The same for one market and for two, with orders in both."""
  venue = Venue(account=unified(positions=[position(1), position(2)]))
  venue.rest(order('1'), order('-1', market=2))
  shared = await opened(venue)
  markets = [LighterPerpMarket(shared=shared, market_index=i) for i in (1, 2)]
  await markets[0].margin()
  assert sorted(venue.requests) == ['account', 'details', 'orders', 'stats/all']
  venue.requests.clear()
  await asyncio.gather(*(m.margin(ttl=timedelta(0)) for m in markets))
  assert sorted(venue.requests) == ['account', 'orders', 'stats/all']


@pytest.mark.parametrize('ttl', [None, TTL])
async def test_a_snapshot_waits_for_the_subscription_of_an_older_read(
  ttl: timedelta | None,
):
  """A `margin()` needs statistics asked for after its position. While older ones are in
  flight it waits for the channel, which refuses a second subscription."""
  venue = Venue()
  market = await perp(venue)
  older = asyncio.create_task(stats.perp_snapshot(market.shared, 'all', ttl=TTL))
  await asyncio.sleep(0.001)
  assert venue.requests == ['stats/all']
  await market.margin(ttl=ttl)
  await older
  assert venue.requests.count('stats/all') == 2


async def sized(
  venue: Venue, price: str = '100', position: str = '0'
) -> tuple[Decimal, Decimal]:
  """What a buy and a sell can have on the perpetual."""
  margin = await (await perp(venue)).margin()
  buy, sell = (margin.available_qty(side, D(price), D(position)) for side, _ in SIDES)
  return buy, sell


@pytest.mark.parametrize(
  ('orders', 'buy', 'sell'),
  [
    ([order('60')], 40, 100),
    ([order('-60')], 100, 40),
    ([order('60'), order('-30')], 40, 70),
    ([order('60', '99'), order('-60', '101')], 40, D('39.4')),
    ([order('100')], 0, 100),
    ([order('100'), order('-100')], 0, 0),
    ([order('120'), order('-110')], 0, 0),  # the mark rose since they were placed
  ],
)
async def test_resting_bids_and_asks_count_apart(orders: Any, buy: Any, sell: Any):
  """1000 free at 10x opens 100 at the mark on each side, less what rests on that side, at
  the higher of its price and the mark."""
  venue = Venue()
  venue.rest(*orders)
  assert await sized(venue) == (buy, sell)


@pytest.mark.parametrize(
  ('resting', 'used'),
  [
    (order('10', '110'), 210),  # margined at its price, and loses 10 a unit on filling
    (order('10', '90'), 100),
    (order('10', filled_base_amount=D(4), remaining_base_amount=D(6)), 100),
    (order('10', remaining_base_amount=D(60)), 600),  # a modify raised it
    (order('10', reduce_only=True), 100),
    (waiting('10', '110', 'stop-loss-limit'), 110),  # not what it could lose
    (waiting('10', '110', 'stop-loss'), 110),
    (waiting('10', '90', 'take-profit-limit'), 100),
    (waiting('10', '90', 'take-profit'), 100),
    (order('10', '110', status='pending'), 110),
    (order('10', '110', type='twap'), 110),
  ],
)
async def test_what_each_kind_of_order_uses(resting: dict[str, Any], used: int):
  """Untriggered ones count too, and all at the size they were placed with."""
  venue = Venue()
  venue.rest(resting)
  margin = await (await perp(venue)).margin()
  assert margin.funding.free_collateral == 1000
  assert margin.limits.long == (1000 - used) * 10
  assert margin.available_qty('sell', D(100), D(0)) == 100


@pytest.mark.parametrize('sign', [1, -1])
async def test_orders_that_close_the_position_use_its_margin(sign: int):
  """Up to the position they use nothing at the mark; past it, what they open."""
  venue = Venue(account=unified(positions=[position(size=str(20 * sign))]))

  async def used(*orders: dict[str, Any]) -> Decimal:
    """What the closing side uses, where the other one is full."""
    venue.rest(order(str(100 * sign)), *orders)
    margin = await (await perp(venue)).margin()
    return 1000 - margin.funding.free_collateral

  assert await used(order(str(-20 * sign))) == 0
  assert await used(order(str(-20 * sign), '105')) == (10 if sign > 0 else 110)
  assert await used(order(str(-12 * sign)), order(str(-12 * sign))) == 40
  # A take-profit and a stop for the whole position: one of them counts in full.
  take = waiting(str(-20 * sign), '100', 'take-profit')
  stop = waiting('0', '100', 'stop-loss', is_ask=sign > 0)
  assert await used(take, stop) == 200


async def test_a_stop_for_the_whole_position_uses_nothing_without_one():
  """Size 0 is the position's size."""
  venue = Venue()
  venue.rest(order('60'), waiting('0', '110', 'stop-loss', is_ask=False))
  assert await sized(venue) == (40, 100)


async def test_closing_stays_possible_with_the_adding_side_full():
  """The testnet accepted it; what rests to close is left out of the position given."""
  venue = Venue(account=unified(positions=[position(size='20')]))
  venue.rest(order('100'))
  assert await sized(venue, position='20') == (0, 120)
  venue.rest(order('100'), order('-20'))
  assert (await sized(venue, position='0'))[1] == 100


async def test_a_heavier_side_and_the_order_cap_hold_together():
  """The lower of the two; what rests does not count towards one order's value."""
  venue = Venue(account=unified(cross_asset_value=D(10_100)))
  venue.rest(order('300'))
  assert await sized(venue) == (200, 200)
  venue.rest(order('900'))
  assert await sized(venue) == (100, 200)
  venue.account['positions'] = [position(size='-50')]
  venue.rest(order('900'))
  margin = await (await perp(venue)).margin()
  assert (margin.limits.long, margin.limits.short) == (14_750, 20_000)


async def test_resting_orders_come_off_the_open_interest_room():
  """Each side's own, as `limits` asks of orders sized together."""
  venue = Venue(open_interest_limit=D(4_000_000_000))
  venue.rest(order('10'), order('-20'))
  margin = await (await perp(venue)).margin()
  assert (margin.limits.long, margin.limits.short) == (2_000, 1_000)


@pytest.mark.parametrize(
  ('entry', 'orders', 'used'),
  [
    (position(2), [order('30', market=2), order('-10', market=2)], 300),
    (position(2), [order('30', market=2), order('-40', market=2)], 400),
    (position(2, size='20'), [order('-50', market=2)], 300),
    (position(2, initial_margin_fraction=D(20)), [order('30', market=2)], 600),
    # Isolated: the position closes nothing for free.
    (position(2, size='20', margin_mode=1), [order('-50', market=2)], 500),
    # Its maximum fell to 50x since the account set 100x.
    (position(2, initial_margin_fraction=D(1)), [order('50', market=2)], 100),
  ],
)
async def test_other_markets_take_their_larger_side(
  entry: dict[str, Any], orders: Any, used: int
):
  """Off both sides here."""
  venue = Venue(account=unified(positions=[position(), entry]))
  venue.rest(*orders)
  assert await sized(venue) == (100 - D(used) / 10, 100 - D(used) / 10)


async def test_another_markets_orders_count_at_its_own_mark():
  """Not at this one's."""
  venue = Venue(account=unified(positions=[position(), position(2)]))
  venue.marks[2] = D(500)
  venue.rest(order('10', '400', market=2))
  assert await sized(venue) == (50, 50)


async def test_resting_spot_bids_take_what_they_lock():
  """Their USDC, which the cross figures still have; asks lock no USDC."""
  venue = Venue()
  venue.account['assets'] = [asset(USDC, '1100', locked_balance=D(300))]
  venue.rest(order('150', '2', market=2049), order('-9', '2', market=2049))
  assert await sized(venue) == (70, 70)


@pytest.mark.parametrize(
  ('account', 'orders', 'reason'),
  [
    ({'positions': [position(), position(2)]}, [order('101', market=2)], 'more margin'),
    ({'positions': [position(size='20')]}, [order('-121')], 'more margin'),
    ({'positions': [position(size='-20')]}, [order('121')], 'more margin'),
    ({}, [order('1', '0.5', market=70_000)], 'binary option'),
  ],
)
async def test_refuses_orders_that_leave_no_sound_figure(
  account: dict[str, Any], orders: Any, reason: str
):
  """With more used than is free, Lighter may refuse even an order that closes."""
  venue = Venue(account=unified(**account))
  venue.rest(*orders)
  market = await perp(venue)
  with pytest.raises(NotSupported, match=reason):
    await market.margin()


async def test_more_on_the_adding_side_than_is_free_does_not_stop_a_close():
  """Only the side that closes has to fit."""
  venue = Venue(account=unified(positions=[position(size='20')]))
  venue.rest(order('150'))
  assert await sized(venue, position='20') == (0, 120)


@pytest.mark.parametrize(
  ('account', 'listing', 'orders'),
  [
    ({}, {'next_cursor': 'more'}, [order('1')]),
    ({}, {'orders': []}, [order('1')]),
    ({'positions': []}, {}, [order('1')]),
    ({}, {}, [order('1', market=2)]),  # no entry for that market
    ({'positions': [position(initial_margin_fraction=D(0))]}, {}, [order('1')]),
  ],
)
async def test_incomplete_answers_raise(
  account: dict[str, Any], listing: dict[str, Any], orders: Any
):
  """An order, or the leverage of its market, is missing."""
  venue = Venue(account=unified(**account), listing=listing)
  venue.rest(*orders)
  market = await perp(venue)
  with pytest.raises(MissingData):
    await market.margin()


async def test_a_market_with_orders_needs_its_mark():
  """The statistics lack the other market."""
  venue = Venue(account=unified(positions=[position(), position(2)]))
  del venue.marks[2]
  venue.rest(order('1', market=2))
  with pytest.raises(MissingData):
    await (await perp(venue)).margin()


async def test_without_credentials_only_accounts_without_orders():
  """Their list is private: it is not asked for, and an account with any is refused."""
  venue = Venue(account_index=None)
  assert await sized(venue) == (100, 100)
  assert 'orders' not in venue.requests
  venue.rest(order('1'))
  with pytest.raises(NotSupported, match='API key'):
    await (await perp(venue)).margin()


@pytest.mark.parametrize('ttl', [None, TTL])
async def test_a_fill_between_the_reads_counts_twice(ttl: timedelta | None):
  """The orders are older than the account, also with an account answer that could be reused:
  what filled is in the list and in the position, never in neither."""
  venue = Venue()
  venue.rest(order('30'), order('10'))
  market = await perp(venue)
  await market.shared.account(ttl=TTL)
  venue.filled = unified(  # the bid for 30
    positions=[position(size='30')],
    cross_initial_margin_requirement=D(400),
    total_order_count=1,
  )
  margin = await market.margin(ttl=ttl)
  assert margin.counted_position == 30
  assert margin.available_qty('buy', D(100), D(30)) == 30  # 60 with the new list
  assert margin.available_qty('sell', D(100), D(30)) == 30 + 70


@pytest.mark.parametrize('count', ['total_isolated_order_count', 'pending_order_count'])
async def test_orders_that_the_total_leaves_out_count(count: str):
  """Lighter does not say that its total has the isolated and the untriggered ones."""
  venue = Venue(
    account=unified(positions=[position(), position(2, margin_mode=1)], **{count: 1})
  )
  venue.orders = [order('90', market=2)]
  assert await sized(venue) == (10, 10)
  venue.orders = []
  with pytest.raises(MissingData):
    await (await perp(venue)).margin()


async def test_orders_that_all_filled_do_not_count():
  """The account answer is the newer one, and has none left."""
  venue = Venue()
  venue.orders = [order('60')]
  assert await sized(venue) == (100, 100)


def placed(venue: Venue, sign: int, qty: Decimal, price: Decimal) -> Decimal:
  """What Lighter's published formula leaves after an order on market 1: `TAV - IMR - M_other
  - M_current`, with twice the position off the side against it."""
  account = venue.account
  left = account['cross_asset_value'] - account['cross_initial_margin_requirement']
  for p in account['positions']:
    market, mark = p['market_id'], venue.marks[p['market_id']]
    fraction = p['initial_margin_fraction'] / 100
    sides = {1: D(0), -1: D(0)}
    for o in venue.orders:
      if o['market_index'] == market:
        size = o['initial_base_amount'] or p['position']
        sides[-1 if o['is_ask'] else 1] += size * o['price'] * fraction
    if market == 1:
      sides[sign] += qty * price * fraction
    sides[-p['sign']] -= 2 * p['position'] * mark * fraction
    left -= sides[sign] if market == 1 else max(sides.values())
  return left


async def test_never_more_than_the_published_formula(monkeypatch: pytest.MonkeyPatch):
  """Random accounts: each side alone, and what opens leaves the account healthy if it fills
  at once, also with a bid and an ask from one snapshot."""
  monkeypatch.setattr(asyncio, 'sleep', no_sleep(asyncio.sleep))
  rng = random.Random(1401)
  tolerance, opened_some, at_limit = D('1e-15'), 0, 0

  def number(low: float, high: float) -> Decimal:
    """A random figure."""
    return D(str(round(rng.uniform(low, high), 3)))

  for _ in range(1_500):
    marks = {1: number(50, 150), 2: number(50, 150)}
    rows, requirement = list[dict[str, Any]](), D(0)
    for market, mark in marks.items():
      size, percent = (
        number(-20, 20) * rng.choice([0, 1]),
        D(rng.choice([2, 5, 10, 20])),
      )
      requirement += abs(size) * mark * percent / 100
      rows.append(
        position(
          market,
          size=str(size),
          position_value=abs(size) * mark,
          initial_margin_fraction=percent,
        )
      )
    venue = Venue(marks=marks)
    venue.account = unified(
      positions=rows,
      cross_initial_margin_requirement=requirement,
      cross_asset_value=requirement + number(0, 1_000),
    )
    orders = list[dict[str, Any]]()
    for _ in range(rng.randrange(6)):
      market = rng.choice([1, 2])
      qty, price = str(number(-30, 30)), str(marks[market] * number(0.8, 1.2))
      kind = rng.choice(['limit', 'limit', 'stop-loss-limit', 'take-profit'])
      orders.append(
        order(qty, price, market)
        if kind == 'limit'
        else waiting(
          rng.choice([qty, '0']),
          price,
          kind,
          market=market,
          is_ask=rng.choice([True, False]),
        )
      )
    venue.rest(*orders)
    try:
      margin = await (await perp(venue)).margin()
    except NotSupported:
      continue
    mark, size = marks[1], rows[0]['position'] * rows[0]['sign']
    fraction = rows[0]['initial_margin_fraction'] / 100
    free = venue.account['cross_asset_value'] - requirement
    quotes = list[tuple[Decimal, Decimal, Decimal, Decimal, Decimal]]()
    for side, sign in SIDES:
      price = mark * number(0.6, 1.9)
      resting = sum(
        (
          o['initial_base_amount'] or abs(size)
          for o in orders
          if o['market_index'] == 1 and o['is_ask'] == (sign < 0)
        ),
        D(0),
      )
      against = max(-sign * size - resting, D(0))
      given = -sign * against if against or sign * size < 0 else size
      qty = margin.available_qty(side, price, given)
      opening = max(qty - against, D(0))
      cost = mark * fraction + max(sign * (price - mark), D(0))
      if qty > 0:
        assert placed(venue, sign, qty, price) >= -tolerance
      if opening > 0:
        opened_some += 1
        at_limit += placed(venue, sign, qty * D('1.02'), price) < 0
        assert free - opening * cost >= -tolerance
      quotes.append((qty, price, given, against, opening * cost))
    (bid, bid_price, bid_given, _, bid_used), (_, price, given, against, _) = quotes
    held = margin.hold(bid, bid_price, bid_given).amount
    rest = replace(
      margin,
      funding=replace(
        margin.funding, free_collateral=margin.funding.free_collateral - held
      ),
    )
    opening = rest.available_qty('sell', price, given) - against
    if opening > 0:
      cost = mark * fraction + max(mark - price, D(0))
      assert free - bid_used - opening * cost >= -tolerance
  assert opened_some > 1_000 and at_limit > 100


async def test_spot_figures():
  """A buy spends the free USDC; a sell what is held, up to the caller's position."""
  margin = await (await spot(Venue())).margin()
  assert (margin.base.collateral_id, margin.quote.collateral_id) == (
    'lighter:spot:2',
    'lighter:spot:3',
  )
  assert (margin.quote.equity, margin.quote.free_collateral) == (1100, 1000)
  assert margin.available_qty('buy', D(2), D(0)) == 500
  assert margin.available_qty('sell', D(2), D(10)) == 10
  assert margin.available_qty('sell', D(2), D(50)) == 30


def pnl(amount: int) -> dict[str, Any]:
  """A cross position with that unrealized PnL."""
  return position(unrealized_pnl=D(amount), margin_mode=0)


WITH_ETH: dict[str, Any] = {
  'cross_asset_value': D(1100 + 900),
  'cross_initial_margin_requirement': D(900),
  'assets': [
    asset(USDC, '1100'),
    asset(LIT, '30'),
    asset(ETH, '0', margin_mode='enabled', margin_balance=D(1)),
  ],
}
"""ETH that Lighter values at 900 backs the account too, and positions need 900."""


@pytest.mark.parametrize(
  ('fields', 'free'),
  [
    ({'available_balance': D(400)}, 400),
    ({'available_balance': D(5000), 'positions': [pnl(-600)]}, 400),
    ({'available_balance': D(5000), 'positions': [pnl(3900)]}, 1100),
    ({'available_balance': D(5000), **WITH_ETH}, 200),
    ({'assets': [asset(USDC, '1100', locked_balance=D(300))]}, 700),
    ({'positions': [pnl(-1050)]}, 0),
  ],
)
async def test_spot_spends_the_least_of_the_usdc_figures(fields: Any, free: int):
  """Unrealized profit, isolated positions' free margin and coins used as margin do not
  buy."""
  margin = await (await spot(Venue(account=unified(**fields)))).margin()
  assert margin.quote.free_collateral == free


async def test_spot_buy_is_worth_at_most_the_order_cap():
  """`order_quote_limit` bounds one order."""
  venue = Venue()
  venue.spot['order_quote_limit'] = D(600)
  margin = await (await spot(venue)).margin()
  assert margin.quote.free_collateral == 600


async def test_spot_refuses_an_asset_that_also_backs_perpetuals():
  """`balances()` gives such an asset the account's free USDC as its free quantity, so
  `margin()` refuses the pair, whichever side it is on."""
  row = asset(ETH, '0', margin_mode='enabled', margin_balance=D(2))
  venue = Venue(account=unified(assets=[asset(USDC, '1100'), row]))
  with pytest.raises(NotSupported, match='also counts for perpetuals'):
    await (await spot(venue, 2048, ETH)).margin()
  with pytest.raises(NotSupported, match='also counts for perpetuals'):
    await (await spot(venue, 2048, LIT, ETH)).margin()
  row['margin_mode'] = 'priced_only'
  with pytest.raises(NotSupported, match='also counts for perpetuals'):
    await (await spot(venue, 2048, ETH)).margin()


@pytest.mark.parametrize(
  ('fields', 'reason'),
  [
    ({'total_order_count': 1}, 'open orders'),
    ({'total_isolated_order_count': 1}, 'open orders'),
    ({'pending_order_count': 1}, 'open orders'),
    ({'account_trading_mode': 0}, 'classic'),
  ],
)
async def test_spot_refuses_accounts(fields: dict[str, Any], reason: str):
  """Open orders may hold perpetual margin; classic balances are not read."""
  market = await spot(Venue(account=unified(**fields)))
  with pytest.raises(NotSupported, match=reason):
    await market.margin()


async def test_spot_refuses_a_market_that_became_inactive():
  """The details are read again."""
  venue = Venue()
  market = await spot(venue)
  venue.spot['status'] = 'inactive'
  with pytest.raises(NotSupported, match='take orders'):
    await market.margin()


async def test_spot_requests():
  """The account, and the details once a minute."""
  venue = Venue()
  market = await spot(venue)
  await market.margin()
  assert sorted(venue.requests) == ['account', 'details']
  await market.margin()
  assert sorted(venue.requests) == ['account', 'account', 'details']


async def test_balances_are_unchanged():
  """`balances()` still says what the venue's available balance does."""
  venue = Venue(account=unified(available_balance=D(5000)))
  balances = await (await spot(venue)).balances()
  assert (balances.base.free, balances.quote.free) == (30, 5000)
