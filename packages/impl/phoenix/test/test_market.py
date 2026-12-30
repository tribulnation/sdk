"""Discovery, books, statistics and the reads of the account's state."""

import asyncio
from datetime import timedelta
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from typed_phoenix import RateLimited as ClientRateLimited, SignedTransaction
from tribulnation.phoenix import PhoenixMarket
from tribulnation.phoenix.sender import Sent, Terms
from tribulnation.sdk.core import (
  ApiError,
  AuthError,
  MissingData,
  NotSupported,
  RateLimited,
)
from tribulnation.sdk.market import Fees, Order, PerpPosition

from .fake import (
  HOUR,
  T0,
  Row,
  Venue,
  market,
  pages,
  resting,
  subaccount,
  trade,
)

LIMIT = Order(type='LIMIT', price=Decimal(90), qty=Decimal(1))
BONK = 'kBONK'


async def test_markets_are_those_that_take_orders():
  """A market under another status is left out, and still opens. Ids are case-sensitive."""
  closed = market('OLD', marketStatus='closed')
  post_only = market('NEW', marketStatus='postOnly')
  venue = Venue(markets=[market('SOL'), closed, post_only]).market()
  assert await venue.perp.markets() == ['SOL', 'NEW']
  assert (await venue.perp.market('OLD')).id == 'phoenix:perp:OLD'
  with pytest.raises(ValueError, match="'sol'"):
    await venue.perp.market('sol')
  with pytest.raises(ValueError, match='spot'):
    await venue.exchange('spot')


@pytest.mark.parametrize(
  ('overrides', 'api'),
  [
    ({}, True),
    ({'marketStatus': 'postOnly'}, False),
    ({'isolatedOnly': True}, False),
  ],
)
async def test_rules(overrides: dict[str, object], api: bool):
  """Lots and ticks become units of the asset and USDC."""
  venue = Venue(markets=[market('SOL', **overrides)]).market()
  rules = await (await venue.perp.market('SOL')).rules()
  assert (rules.tick_size, rules.step_size) == (Decimal('0.01'), Decimal('0.01'))
  assert (rules.fee_asset, rules.api) == ('USDC', api)


async def test_fees_take_the_accounts_multipliers():
  """Half of the maker rate, and the whole taker one."""
  sol = await Venue().market().perp.market('SOL')
  assert await sol.fees() == Fees.symmetric(
    maker=Decimal('0.00005'), taker=Decimal('0.0004')
  )


async def test_depth():
  """Best first, trimmed, and without a time."""
  book = await (await Venue().market().perp.market('SOL')).depth(levels=1)
  assert [(x.price, x.qty) for x in book.bids] == [(99, 1)]
  assert [(x.price, x.qty) for x in book.asks] == [(100, 3)]
  assert book.time is None


async def test_statistics():
  """Funding is in percent, and is paid at the end of the interval under way."""
  venue = Venue().market()
  tickers = await venue.perp.tickers(['SOL'])
  assert list(tickers) == ['SOL']
  assert (tickers['SOL'].bid, tickers['SOL'].quote_volume_24h) == (None, 5000)
  stats = (await venue.perp.perp_stats())['kBONK']
  assert (stats.index, stats.mark, stats.open_interest) == (100, 101, 900)
  assert stats.funding == Decimal('0.00005')
  assert stats.next_funding_time == T0 + timedelta(minutes=40)
  sol = await venue.perp.market('SOL')
  assert (await sol.next_funding()).interval == HOUR
  assert await sol.index() == 100


async def test_a_market_without_statistics():
  """One listed minutes ago is missing data, not an unknown market."""
  fake = Venue()
  fake.exchange.latest_stats = AsyncMock(return_value={'markets': []})
  sol = await fake.market().perp.market('SOL')
  with pytest.raises(MissingData):
    await sol.index()


async def test_the_position_limit_is_the_room_under_the_cap():
  """1,000 units less the 900 open, at the mark."""
  limit = await (
    await Venue().market(address=None).perp.market('SOL')
  ).remaining_position_limit()
  assert (limit.long, limit.short) == (10100, 10100)


async def test_open_orders():
  """Those of the cross account in the market, conditional ones left out."""
  orders: list[Row] = [
    {
      'symbol': 'SOL',
      'orders': [resting('100.0', 7), resting('9', 5, isStopLoss=True)],
    },
    {'symbol': BONK, 'orders': [resting('3', 9)]},
    {'symbol': 'SOL', 'orders': [resting('110', 8, side='ask')]},
  ]
  isolated = subaccount(1, orders=[{'symbol': 'SOL', 'orders': [resting('1', 1)]}])
  venue = Venue(isolated, subaccount(orders=orders)).market()
  bid, ask = await (await venue.perp.market('SOL')).open_orders()
  assert (bid.id, bid.qty, bid.filled_qty) == ('100:7', 5, 2)
  assert (ask.id, ask.qty, ask.filled_qty) == ('110:8', -5, -2)
  assert bid.active and ask.active


async def test_a_reduce_only_order_that_shrank():
  """It shrinks with the position, which is no fill: that is in the account's fills. They are
  read as far back as the one that opened the position."""
  shrunk = resting('110', 8, side='ask', reduceOnly=True)
  whole = resting('120', 9, side='ask', reduceOnly=True, sizeRemainingLots=500)
  account = subaccount(orders=[{'symbol': 'SOL', 'orders': [shrunk, whole]}])
  fake = Venue(account)
  sol = await fake.market().perp.market('SOL')
  taken = trade(T0, slot=9, baseLotsDelta=Decimal(-1), orderSequenceNumber=8)
  own: Row = {
    'liquidity': 'maker',
    'price': Decimal(110),
    'baseLotsDelta': Decimal('-0.5'),
    'orderSequenceNumber': 8,
  }
  opening = trade(T0, slot=1, baseLotsBefore=Decimal(0))
  too_old = AssertionError('No order is older than the position')
  fake.trader.trades_v2_paged = pages(
    [taken, trade(T0, slot=8, **own)], [opening], too_old
  )
  first, second = await sol.open_orders()
  assert (first.id, first.qty, first.filled_qty) == (
    '110:8',
    Decimal('-3.5'),
    Decimal('-0.5'),
  )
  assert (second.qty, second.filled_qty) == (-5, 0)
  # Once the fills are all that is gone, no more are read.
  own['baseLotsDelta'] = Decimal(-2)
  fake.trader.trades_v2_paged = pages([trade(T0, slot=8, **own)], too_old)
  found = await sol.query_order('110:8')
  assert found is not None and (found.qty, found.filled_qty) == (-5, -2)
  # One that came after the account was read is not in what is left, so it does not count.
  own['baseLotsDelta'] = Decimal(-3)
  fake.trader.trades_v2_paged = pages([trade(T0, slot=8, **own)], too_old)
  found = await sol.query_order('110:8')
  assert found is not None and (found.qty, found.filled_qty) == (-5, -2)


async def test_the_fills_of_a_reduce_only_order_sent_here():
  """They are read back to when it was signed, however old the position is."""
  shrunk = resting('110', 8, side='ask', reduceOnly=True)
  fake = Venue(subaccount(orders=[{'symbol': 'SOL', 'orders': [shrunk]}]))
  sol = await fake.market().perp.market('SOL')
  sol.shared.sender.found['110:8'] = Sent(
    client_order_id='1' * 32,
    terms=Terms(
      symbol='SOL', type='LIMIT', qty=Decimal(-5), price=Decimal(110), reduce_only=True
    ),
    signed=SignedTransaction(raw='', signature='s', last_valid_block_height=0),
    signed_on=T0,
  )
  too_old = AssertionError('No fill of the order is older than its signing')
  recent, old = trade(T0, slot=9), trade(T0 - timedelta(minutes=2), slot=8)
  fake.trader.trades_v2_paged = pages([recent], [old], too_old)
  [order] = await sol.open_orders()
  assert (order.qty, order.filled_qty) == (-3, 0)


@pytest.mark.parametrize(
  ('price', 'expected'), [('40.5', Decimal('40.5')), ('-1', None)]
)
async def test_position(price: str, expected: Decimal | None):
  """Phoenix writes -1 when no price would liquidate it."""
  account = subaccount()
  account['margin']['positions']['SOL']['liquidationPrice']['ui'] = Decimal(price)
  venue = Venue(account).market()
  position = await (await venue.perp.market('SOL')).perp_position()
  assert position == PerpPosition(
    size=Decimal(3), entry_price=Decimal(90), liquidation_price=expected
  )
  assert (await (await venue.perp.market(BONK)).perp_position()).size == 0


async def test_an_isolated_position_is_not_the_markets():
  """The market surface is about the cross account only."""
  sol = await Venue(subaccount(1)).market().perp.market('SOL')
  assert await sol.perp_position() == PerpPosition()


async def test_collateral():
  """One cross pool, whose leverage is the positions' value over it."""
  venue = Venue(subaccount()).market()
  sol = await venue.perp.market('SOL')
  assert await sol.collateral_id() == 'phoenix:perp'
  found = await sol.perp_collateral()
  assert (found.equity, found.free_collateral) == (1010, 950)
  assert (found.initial_margin, found.maintenance_margin) == (60, 30)
  assert found.leverage == Decimal('0.3')


async def test_a_wallet_without_an_account_has_no_collateral():
  """Zeros, not an error."""
  assert (await Venue().market().perp.perp_collateral()).equity == 0


async def test_a_margin_phoenix_cannot_work_out_is_not_zero():
  """A missing margin raises."""
  account = subaccount(marginError='stale price')
  del account['margin']
  with pytest.raises(ApiError, match='stale price'):
    await Venue(account).market().perp.perp_collateral()


@pytest.mark.parametrize(('lots', 'expected'), [(0, 20), (-10_000, 20), (10_001, 10)])
async def test_leverage_falls_with_size(lots: int, expected: int):
  """The tier of the size held, long or short."""
  position: Row = {
    'symbol': 'SOL',
    'basePositionLots': lots,
    'entryPriceUsd': Decimal(90),
  }
  venue = Venue(subaccount(positions=[position])).market()
  assert await (await venue.perp.market('SOL')).leverage() == expected


async def test_account_reads_need_the_wallet():
  """Without one, nothing is asked of Phoenix."""
  fake = Venue()
  fake.trader.state = AsyncMock()
  sol = await fake.market(address=None).perp.market('SOL')
  with pytest.raises(AuthError):
    await sol.perp_position()
  with pytest.raises(AuthError):
    await sol.trades_history(T0, T0)
  with pytest.raises(AuthError):
    async with sol.trades_stream():
      pass
  fake.trader.state.assert_not_awaited()


async def test_orders_need_a_key():
  """An address reads and does not trade: nothing is asked of Phoenix. A leverage cannot be
  set at all."""
  fake = Venue(subaccount())
  sol = await fake.market().perp.market('SOL')
  fake.exchange.get = AsyncMock()
  for call in (
    sol.place_order(LIMIT),
    sol.cancel_order('100:7'),
    sol.cancel_open_orders(),
    sol.replace_order('100:7', LIMIT),
  ):
    with pytest.raises(AuthError, match='private_key'):
      await call
  fake.exchange.get.assert_not_awaited()
  with pytest.raises(NotSupported):
    await sol.set_leverage(Decimal(2))


async def test_a_read_over_the_rate_limit_waits_as_asked(
  monkeypatch: pytest.MonkeyPatch,
):
  """The read is sent again after what Phoenix asks for, and gives up when that is more
  than a minute."""
  sleep = AsyncMock()
  fake = Venue()
  fake.exchange.get = AsyncMock(
    side_effect=[ClientRateLimited(429, 'slow down', 7), {'markets': [market('SOL')]}]
  )
  venue = fake.market()
  with monkeypatch.context() as patch:
    patch.setattr(asyncio, 'sleep', sleep)
    assert await venue.perp.markets() == ['SOL']
    sleep.assert_awaited_once_with(8)
    fake.exchange.orderbook = AsyncMock(
      side_effect=ClientRateLimited(429, 'slow down', 60)
    )
    sol = await venue.perp.market('SOL')
    with pytest.raises(RateLimited):
      await sol.depth()


def test_the_environment_is_never_read(monkeypatch: pytest.MonkeyPatch):
  """Neither for the node, nor for the key or the wallet."""
  monkeypatch.setenv('PHOENIX_PRIVATE_KEY', 'not a key')
  monkeypatch.setenv('PHOENIX_RPC_URL', 'http://node.invalid')
  venue = PhoenixMarket.new(address='wallet')
  assert venue.shared.address == 'wallet'
  assert 'node.invalid' not in repr(venue)
  with pytest.raises(ValueError, match='rpc_url'):
    PhoenixMarket.new(private_key='key')
