"""Placing, following and cancelling orders, against a contract on localhost."""

import asyncio
from collections.abc import Sequence
from datetime import timedelta
from decimal import Decimal

import pytest
from tribulnation.gtrade import GTradeMarket
from tribulnation.sdk.core import (
  ApiError,
  BadRequest,
  Error,
  LeverageNotSet,
  MissingData,
  NetworkError,
  OpenInterestCapped,
  OrderNotFound,
  OrderRejected,
)
from tribulnation.sdk.market import Order, Settings
from typed_gtrade.core import abi
from typing_extensions import cast

from .chain import EXPOSURE_LIMITS, SLIPPAGE, Action, Pending, Trade
from .conftest import ETH, Venue, buy, nonces, ready, sell
from .rows import AGENT_KEY, MARKET, market, price

REDUCE_ONLY: Settings = {'gtrade': {'reduce_only': True}}
WAIT = timedelta(seconds=2)


def amount(action: Action, position: int) -> int:
  """One integer argument of a call."""
  value = action.values[position]
  assert isinstance(value, int)
  return value


def opened(action: Action) -> tuple[Sequence[int], Decimal]:
  """The trade an open asks for, and its expected price."""
  assert action.function == abi.OPEN_TRADE
  trade = cast(Sequence[int], action.values[0])
  return trade, Decimal(trade[9]) / 10**10


def functions(actions: Sequence[Action]) -> list[str]:
  """The functions a transaction called."""
  return [action.function for action in actions]


async def test_an_open(venue: Venue):
  """A buy opens a long, whose price limit is the order's own."""
  response = await (await ready(venue.trader())).place_order(buy(), confirm=WAIT)
  assert response.filled_qty is not None
  assert abs(response.filled_qty - Decimal('0.001')) < Decimal('0.0000001')
  ((action,),) = venue.node.orders
  trade, expected = opened(action)
  assert tuple(trade[2:7]) == (0, 10_000, True, True, 3)
  assert action.values[1] == 1000
  assert Decimal(75999) < expected * Decimal('1.01') <= Decimal(76000)


async def test_a_sell_opens_a_short(venue: Venue):
  """Without a long, a sell opens a short, never under its price."""
  response = await (await ready(venue.trader())).place_order(sell(), confirm=WAIT)
  assert response.filled_qty is not None and response.filled_qty > 0
  ((action,),) = venue.node.orders
  trade, expected = opened(action)
  assert trade[4] is False
  assert Decimal(73000) <= expected * Decimal('0.99') < Decimal(73001)


@pytest.mark.parametrize(
  ('qty', 'function'),
  [
    ('0.001', abi.CLOSE_TRADE),
    ('5', abi.CLOSE_TRADE),
    ('0.000991', abi.CLOSE_TRADE),
    ('0.00098', abi.DECREASE_POSITION),
    ('0.00025', abi.DECREASE_POSITION),
  ],
)
async def test_a_sell_closes_the_long(venue: Venue, qty: str, function: str):
  """All of it, or the part asked for: never more, and never a dust position left."""
  venue.node.trades[4] = Trade()
  found = await venue.trader().perp.market(MARKET)
  response = await found.place_order(sell(qty), confirm=WAIT)
  ((slippage, action),) = venue.node.orders
  assert slippage == Action(abi.SET_CLOSING_SLIPPAGE, (4, 1000))
  assert action.function == function and action.values[0] == 4
  if function == abi.DECREASE_POSITION:
    asked = Decimal(qty)
    assert amount(action, 1) == int(7_450_400 * asked * 1000)
    assert response.filled_qty is not None
    assert abs(response.filled_qty - asked) < Decimal('0.0000001')
  else:
    assert response.filled_qty == Decimal('0.001') and not venue.node.trades


async def test_a_coarse_size_step_does_not_close_more(venue: Venue):
  """Of a position smaller than a step, or little larger, only what was asked for."""
  venue.answer('GET', '/markets', {'data': [market(sizePrecision=0)]})
  venue.node.trades[4] = Trade(size=Decimal('1.9'))
  found = await venue.trader().perp.market(MARKET)
  response = await found.place_order(sell('1'), confirm=WAIT)
  assert response.filled_qty is not None and response.filled_qty <= 1


async def test_a_buy_closes_the_short(venue: Venue):
  """A buy closes a short first, and its fill counts as bought."""
  venue.node.trades[4] = Trade(long=False)
  found = await venue.trader().perp.market(MARKET)
  response = await found.place_order(buy(), confirm=WAIT)
  state = await found.query_order(response.id)
  assert state is not None and state.filled_qty == Decimal('0.001')
  assert not venue.node.trades


async def test_the_largest_position_is_closed(venue: Venue):
  """Of several, in USDC and on this market only."""
  venue.node.trades = {
    1: Trade(size=Decimal('0.002')),
    2: Trade(size=Decimal('0.003')),
    3: Trade(size=Decimal(9), collateral_index=1),
    4: Trade(size=Decimal(9), pair=1),
    5: Trade(size=Decimal(9), kind=1),
    6: Trade(size=Decimal(9), long=False),
  }
  found = await venue.trader().perp.market(MARKET)
  await found.place_order(sell('9'), confirm=WAIT)
  assert sorted(venue.node.trades) == [1, 3, 4, 5, 6]


async def test_a_long_in_another_collateral_is_not_hedged(venue: Venue):
  """A sell does not open a short beside it."""
  venue.node.trades[3] = Trade(collateral_index=1)
  with pytest.raises(ApiError, match='not in USDC'):
    await (await ready(venue.trader())).place_order(sell())
  assert not venue.node.sent


@pytest.mark.parametrize(
  ('order', 'settings', 'error'),
  [
    ({**buy(), 'type': 'LIMIT'}, {}, NotImplementedError),
    (buy('0'), {}, ValueError),
    (buy(price='-1'), {}, ValueError),
    (buy(), {'gtrade': {'reduce': True}}, ValueError),
    (buy(), REDUCE_ONLY, OrderRejected),
    (buy(price='74000'), {}, OrderRejected),
    (sell(price='75000'), {}, OrderRejected),
  ],
)
async def test_what_is_refused_before_signing(
  venue: Venue, order: Order, settings: Settings, error: type[Exception]
):
  """Malformed orders, one with nothing to close, and prices already missed."""
  with pytest.raises(error):
    await (await ready(venue.trader())).place_order(order, settings=settings)
  assert not venue.node.sent


async def test_opens_need_a_leverage_and_a_price(venue: Venue):
  """And closes need neither."""
  found = await venue.trader().perp.market(MARKET)
  with pytest.raises(LeverageNotSet):
    await found.place_order(buy())
  await found.set_leverage(Decimal(10))
  venue.answer('GET', '/prices', {'data': []})
  with pytest.raises(ApiError, match='no price'):
    await found.place_order(buy())
  assert not venue.node.sent
  venue.node.trades[4] = Trade()
  await found.place_order(sell(), confirm=WAIT)
  assert not venue.node.trades


async def test_a_position_closes_while_the_api_is_down(venue: Venue):
  """Once the market is known, only the node is needed."""
  venue.node.trades[4] = Trade()
  trader = venue.trader()
  found = await trader.perp.market(MARKET)
  trader.shared.reads.forget('markets')
  venue.answers.clear()
  venue.calls.clear()
  await found.place_order(sell(), confirm=WAIT)
  assert not venue.calls
  assert not venue.node.trades


async def test_a_delisted_market_only_closes(venue: Venue):
  """gTrade takes no opens there."""
  found = await ready(venue.trader())
  venue.answer('GET', '/markets', {'data': [market(maxLeverage='1')]})
  found.shared.reads.forget('markets')
  with pytest.raises(OrderRejected, match='no new positions'):
    await found.place_order(buy())
  assert not venue.node.sent


@pytest.mark.parametrize(('usd', 'leverage'), [('74', '10'), ('75', '9')])
async def test_the_accounts_limits(venue: Venue, usd: str, leverage: str):
  """They refuse an open, never a close."""
  shared = venue.shared(
    agent_private_key=AGENT_KEY,
    max_order_usd=Decimal(usd),
    max_leverage=Decimal(leverage),
  )
  found = await ready(GTradeMarket(shared=shared))
  with pytest.raises(OrderRejected, match='over the account'):
    await found.place_order(buy())
  assert not venue.node.sent
  venue.node.trades[4] = Trade(size=Decimal(3))
  await found.place_order(sell('3'), confirm=WAIT)
  assert not venue.node.trades


@pytest.mark.parametrize('closing', [False, True], ids=['open', 'close'])
async def test_refused_by_the_contract(venue: Venue, closing: bool):
  """The call is tried on the node first: nothing is signed."""
  if closing:
    venue.node.trades[4] = Trade()
  venue.node.revert = 'InsufficientCollateral'
  with pytest.raises(OrderRejected, match='InsufficientCollateral'):
    await (await ready(venue.trader())).place_order(sell())
  assert not venue.node.sent


async def test_a_node_that_cannot_try_it_is_no_rejection(venue: Venue):
  """The node's own errors say nothing about the order."""
  found = await ready(venue.trader())
  venue.node.down = True
  with pytest.raises(NetworkError):
    await found.place_order(buy())
  assert not venue.node.sent


async def test_an_upgraded_contract_takes_closes_only(
  venue: Venue, caplog: pytest.LogCaptureFixture
):
  """Opens are refused; whole and partial closes go on, with a warning."""
  venue.node.upgraded = abi.TRADING
  venue.node.trades[4] = Trade()
  found = await ready(venue.trader())
  with pytest.raises(OrderRejected):
    await found.place_order(buy())
  assert not venue.node.sent
  await found.place_order(sell('0.0005'), confirm=WAIT)
  await found.place_order(sell(), confirm=WAIT)
  assert not venue.node.trades
  assert 'upgraded' in caplog.text or 'changed' in caplog.text


async def test_closes_go_on_when_the_events_changed(venue: Venue):
  """How the first close ended is unknown, and the second one is still sent."""
  venue.node.upgraded, venue.node.hidden = abi.CALLBACKS, [abi.MARKET_EXECUTED]
  venue.node.trades = {4: Trade(), 5: Trade()}
  found = await venue.trader().perp.market(MARKET)
  first = await found.place_order(sell())
  await found.place_order(sell())
  assert len(venue.node.accepted) == 2
  with pytest.raises(MissingData):
    await found.query_order(first.id)


@pytest.mark.parametrize('restart', [False, True])
async def test_an_order_whose_event_changed(venue: Venue, restart: bool):
  """It ran, and how is unknown: that is said, and its retry does not run too."""
  venue.node.upgraded = abi.TRADING
  venue.node.hidden = [abi.MARKET_ORDER_INITIATED, abi.SIZE_UPDATE_INITIATED]
  venue.node.trades[4] = Trade()
  found = await venue.trader().perp.market(MARKET)
  order = sell('0.0002', client_order_id='a')
  response = await found.place_order(order, confirm=timedelta(milliseconds=200))
  assert response.filled_qty is None
  with pytest.raises(MissingData):
    await found.query_order(response.id)
  if restart:
    found = await venue.trader().perp.market(MARKET)
    with pytest.raises(NetworkError, match='gTrade changed the event'):
      await found.place_order(order)
  else:
    await found.place_order(order)
  assert len(venue.node.accepted) == 1
  await found.place_order(sell(), confirm=timedelta(milliseconds=200))
  while await found.open_orders():
    pass
  assert not venue.node.trades


@pytest.mark.parametrize(
  'function', [abi.GET_TIMEOUT, abi.GET_DELEGATE, abi.DECREASE_POSITION, abi.OPEN_TRADE]
)
async def test_a_close_without_a_function_it_does_not_use(venue: Venue, function: str):
  """The loss of another one does not stop it."""
  venue.node.removed = [function]
  venue.node.trades[4] = Trade()
  found = await venue.trader().perp.market(MARKET)
  await found.place_order(sell(), confirm=WAIT)
  assert not venue.node.trades


async def test_a_function_that_is_gone(venue: Venue):
  """Not even a close is sent to a contract that no longer has it."""
  venue.node.removed = [abi.CLOSE_TRADE]
  venue.node.trades[4] = Trade()
  with pytest.raises(OrderRejected):
    await (await venue.trader().perp.market(MARKET)).place_order(sell())
  assert not venue.node.sent


@pytest.mark.parametrize('closing', [False, True], ids=['open', 'close'])
async def test_cancelled_by_the_contract(venue: Venue, closing: bool):
  """The price moved away: nothing filled, and a retry of the id says why."""
  if closing:
    venue.node.trades[4] = Trade()
  venue.node.reason = SLIPPAGE
  found = await ready(venue.trader())
  order = sell(client_order_id='a')
  response = await found.place_order(order, confirm=WAIT)
  assert response.filled_qty == 0
  state = await found.query_order(response.id)
  assert state is not None and not state.active and state.filled_qty == 0
  with pytest.raises(OrderRejected, match='SLIPPAGE'):
    await found.place_order(order)
  assert len(venue.node.accepted) == 1
  venue.node.reason = EXPOSURE_LIMITS
  capped = sell(client_order_id='b')
  await found.place_order(capped, confirm=WAIT)
  if not closing:
    with pytest.raises(OpenInterestCapped):
      await found.place_order(capped)


async def test_a_sell_right_after_a_buy_closes_it(venue: Venue):
  """It waits for the buy to fill, then closes what that opened."""
  found = await ready(venue.trader())
  await asyncio.gather(
    found.place_order(buy()), found.place_order(sell('1'), confirm=WAIT)
  )
  assert functions(venue.node.orders[1])[-1] == abi.CLOSE_TRADE
  assert nonces(venue) == [7, 8]


@pytest.mark.parametrize('mining', [True, False], ids=['pending', 'not mined'])
async def test_a_sell_never_opens_beside_a_waiting_buy(venue: Venue, mining: bool):
  """The buy may still open a long: a short beside it would hedge."""
  venue.node.answers, venue.node.mining = False, mining
  found = await ready(venue.trader())
  await found.place_order(buy())
  with pytest.raises(ApiError, match='may still open a long'):
    await found.place_order(sell())
  await found.place_order(buy())
  assert len(venue.node.accepted) == 2


@pytest.mark.parametrize('mining', [True, False], ids=['pending', 'not mined'])
async def test_a_position_is_not_closed_twice(venue: Venue, mining: bool):
  """While its close is unresolved; another position can be closed."""
  venue.node.trades[4] = Trade()
  venue.node.answers, venue.node.mining = False, mining
  found = await venue.trader().perp.market(MARKET)
  await found.place_order(sell())
  with pytest.raises(ApiError, match='may still change the long position 4'):
    await found.place_order(sell())
  venue.node.trades[5] = Trade()
  await found.place_order(sell())
  assert len(venue.node.accepted) == 2


async def test_orders_placed_elsewhere_count(venue: Venue):
  """Another program's waiting buy is not hedged, nor its close repeated."""
  venue.node.place(Pending(answered=False))
  found = await ready(venue.trader())
  with pytest.raises(ApiError, match='may still open a long'):
    await found.place_order(sell())
  venue.node.trades[4] = Trade()
  venue.node.place(Pending(kind=1, index=4, answered=False))
  with pytest.raises(ApiError, match='may still change the long position 4'):
    await found.place_order(sell())
  assert not venue.node.sent


async def test_a_lagging_node_is_not_believed(venue: Venue):
  """A state older than one seen before is read again."""
  venue.node.trades[4] = Trade()
  found = await venue.trader().perp.market(MARKET)
  response = await found.place_order(sell(), confirm=WAIT)
  venue.node.behind = 2
  assert not await found.open_orders()
  venue.node.behind = 1000
  with pytest.raises(NetworkError, match='behind'):
    await found.open_orders()
  venue.node.behind = 0
  assert (await found.query_order(response.id)) is not None


async def test_other_markets_do_not_wait(venue: Venue):
  """An unresolved order holds up its own market only."""
  venue.node.answers = False
  trader = venue.trader()
  await (await ready(trader)).place_order(buy())
  other = await ready(trader, ETH)
  await other.place_order(sell('0.01', '2000'))
  assert len(venue.node.accepted) == 2


async def test_orders_need_the_agent_key(venue: Venue):
  """An API key reads only."""
  found = await venue.reader().perp.market(MARKET)
  with pytest.raises(Error):
    await found.place_order(buy())
  with pytest.raises(Error):
    await found.cancel_order('trade:4')


async def test_open_orders(venue: Venue):
  """Ours by hash, others by number, resting ones too; the other markets' are left out."""
  venue.node.answers = False
  found = await ready(venue.trader())
  mine = await found.place_order(buy())
  await found.open_orders()
  venue.node.place(Pending(answered=False))
  venue.node.trades[4] = Trade()
  venue.node.place(Pending(kind=1, index=4, answered=False))
  venue.node.trades[5] = Trade(kind=1, price=Decimal(70000), long=False)
  venue.node.trades[6] = Trade(kind=1, pair=1)
  rows = {row.id: row for row in await found.open_orders()}
  assert list(rows) == [mine.id, 'order:10', 'order:11', 'trade:5']
  assert rows[mine.id].qty == Decimal('0.001')
  assert rows['order:11'].qty == -Decimal('0.001')
  assert rows['trade:5'].price == 70000 and rows['trade:5'].qty < 0
  assert await found.query_order('trade:5') == rows['trade:5']
  assert await found.query_order('trade:6') is None
  assert await found.query_order('0x' + '12' * 32) is None


async def test_an_order_of_another_client(venue: Venue):
  """Its hash finds it, waiting and filled."""
  venue.node.answers = False
  response = await (await ready(venue.trader())).place_order(buy())
  other = await venue.trader().perp.market(MARKET)
  state = await other.query_order(response.id)
  assert state is not None and state.active and state.qty > 0
  with pytest.raises(BadRequest, match='can be cancelled in'):
    await other.cancel_order(response.id)
  for order in venue.node.pending.values():
    order.answered = True
  venue.node.answer_orders()
  venue.node.answer_orders()
  state = await other.query_order(response.id)
  assert state is not None and not state.active and state.filled_qty > 0


async def test_a_timed_out_order_is_reclaimed(venue: Venue):
  """Only after the contract's timeout, and then nothing filled."""
  venue.node.answers = False
  found = await ready(venue.trader())
  response = await found.place_order(buy())
  with pytest.raises(BadRequest):
    await found.cancel_order(response.id)
  venue.node.block += 201
  assert await found.cancel_order(response.id)
  state = await found.query_order(response.id)
  assert state is not None and not state.active and state.filled_qty == 0
  with pytest.raises(OrderNotFound):
    await found.cancel_order(response.id)
  venue.node.answers = True
  await found.place_order(sell(), confirm=WAIT)
  assert [trade.long for trade in venue.node.trades.values()] == [False]


async def test_cancel_open_orders_leaves_market_orders(venue: Venue):
  """Resting ones only, on this market only."""
  found = await ready(venue.trader())
  venue.node.answers = False
  await found.place_order(buy())
  venue.node.trades = {
    4: Trade(kind=1),
    5: Trade(kind=2),
    6: Trade(kind=1, pair=1),
    7: Trade(),
  }
  await found.cancel_open_orders()
  assert sorted(venue.node.trades) == [6, 7] and len(venue.node.pending) == 1


async def test_cancels_that_cannot_happen(venue: Venue):
  """Unknown ids, positions, and a contract or a chain that refuses."""
  found = await ready(venue.trader())
  venue.node.trades = {4: Trade(), 5: Trade(kind=1)}
  for id in ('trade:4', 'trade:9', 'order:3', '0x' + '12' * 32):
    with pytest.raises(OrderNotFound):
      await found.cancel_order(id)
  venue.node.revert = 'WrongOrderType'
  with pytest.raises(ApiError):
    await found.cancel_order('trade:5')
  assert not venue.node.sent
  venue.node.revert, venue.node.reverts_later = None, True
  with pytest.raises(OrderNotFound):
    await found.cancel_order('trade:5')
  venue.node.mining = False
  with pytest.raises(NetworkError, match='not mined yet'):
    await found.cancel_order('trade:5')


async def test_a_transaction_that_reverts_places_nothing(venue: Venue):
  """It passed when tried, and failed on the chain."""
  venue.node.reverts_later = True
  found = await ready(venue.trader())
  response = await found.place_order(buy(client_order_id='a'), confirm=WAIT)
  state = await found.query_order(response.id)
  assert state is not None and not state.active and state.filled_qty == 0
  venue.node.reverts_later = False
  again = await found.place_order(buy(client_order_id='a'), confirm=WAIT)
  assert again.id != response.id and len(venue.node.trades) == 1


async def test_what_an_order_costs(venue: Venue):
  """The calls to the node, as the docs tell them."""
  found = await ready(venue.trader())
  await found.place_order(buy(), confirm=WAIT)
  venue.node.calls.clear()
  await found.place_order(sell())
  assert len(venue.node.calls) == 3
  await found.place_order(buy(), confirm=WAIT)
  assert len(venue.node.calls) <= 3 + 12


async def test_each_open_reads_the_price(venue: Venue):
  """One that a cache kept is not used."""
  found = await ready(venue.trader())
  await found.place_order(buy(), confirm=WAIT)
  venue.answer('GET', '/prices', {'data': [price(mark='90000')]})
  with pytest.raises(OrderRejected, match='90000'):
    await found.place_order(buy())
