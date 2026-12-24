"""Placing, finding and cancelling orders through the public API: the fake venue
keeps orders and positions, and the client signs for the node on localhost."""

import asyncio
import json
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from tribulnation.gtrade.market import lookup
from tribulnation.sdk.core import (
  ApiError,
  AuthError,
  BadRequest,
  LeverageNotSet,
  MissingData,
  NetworkError,
  OpenInterestCapped,
  OrderNotFound,
  OrderRejected,
  RateLimited,
)
from tribulnation.sdk.market import OrderResponse, Settings
from typing_extensions import Literal

from .conftest import (
  ACCOUNT,
  Call,
  Desk,
  ETH,
  Reply,
  Venue,
  buy,
  nonces,
  ready,
  sell,
  tx_hash,
)
from .rows import (
  Json,
  MARKET,
  POSITION_ID,
  RECORDED_CLOSE,
  Row,
  TRADER,
  account,
  close_call,
  delegated,
  market,
  millis,
  open_trade,
  order,
  order_fill,
  prepared,
  price,
  refusal,
  transaction_of,
)


WAIT = timedelta(seconds=2)
"""More than any fake order takes to be final."""
REDUCE_ONLY: Settings = {'gtrade': {'reduce_only': True}}


@pytest.mark.parametrize(('client_order_id', 'reads'), [(None, 1), ('mine', 2)])
async def test_only_a_named_open_is_looked_for(
  venue: Venue, desk: Desk, client_order_id: str | None, reads: int
):
  """No other process can have used an id made up here, so it costs no extra read."""
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    named = {} if client_order_id is None else {'client_order_id': client_order_id}
    before = len(venue.calls)
    await btc.place_order(buy(**named), confirm=WAIT)
  created = venue.calls.index(venue.requests('POST', '/orders')[0])
  history = [
    call for call in venue.calls[before:created] if 'orders/history' in call.path
  ]
  assert len(history) == reads


async def test_an_open_is_bounded_by_the_price(venue: Venue, desk: Desk):
  """The band is centred on the mark and ends at the price, rounded inwards; one call
  reaches the node once the nonce is known."""
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    placed = await btc.place_order(buy(client_order_id='mine'), confirm=WAIT)
  (create,) = venue.requests('POST', '/orders')
  assert create.body == {
    'market': 'BTC/USD',
    'side': 'long',
    'type': 'market',
    'size': '0.001',
    'price': '74504',
    'slippage': '2.007',
    'leverage': '10',
    'collateral': 'USDC',
    'clientId': 'mine',
  }
  assert placed.filled_qty == Decimal('0.001')
  assert [name for name, _ in venue.node.calls] == [
    'eth_getTransactionCount',
    'eth_sendRawTransaction',
  ]
  (submit,) = venue.requests('POST', f'/orders/{placed.id}/submit')
  assert submit.body['txHash'] == tx_hash(venue.node.accepted[0])


async def test_a_sell_opens_a_short_without_a_long(venue: Venue, desk: Desk):
  """The bound is below the mark."""
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    await btc.place_order(sell())
  (create,) = venue.requests('POST', '/orders')
  assert (create.body['side'], create.body['slippage']) == ('short', '2.018')
  clientId = create.body['clientId']
  assert isinstance(clientId, str) and len(clientId) == 32


@pytest.mark.parametrize('type', ['LIMIT', 'POST_ONLY'])
async def test_only_market_orders_are_placed(
  venue: Venue, type: Literal['LIMIT', 'POST_ONLY']
):
  """The rest, and replaces, are refused before any request."""
  async with venue.trader() as gtrade:
    btc = await gtrade.perp.market(MARKET)
    venue.calls.clear()
    with pytest.raises(NotImplementedError):
      await btc.place_order({**buy(), 'type': type})
    with pytest.raises(NotImplementedError):
      await btc.replace_order('1', buy())
  assert venue.calls == []


async def test_orders_need_the_agent_key(venue: Venue, desk: Desk):
  """An API key only reads."""
  async with venue.reader() as gtrade:
    btc = await ready(gtrade)
    with pytest.raises(AuthError, match='agent_private_key'):
      await btc.place_order(buy())
    with pytest.raises(AuthError, match='agent_private_key'):
      await btc.cancel_order('1')


async def test_what_is_refused_before_preparing(venue: Venue, desk: Desk):
  """Nothing reaches the venue's writes nor the node."""
  venue.answer(
    'GET', '/markets', {'data': [market(), market('ETH/USD', maxLeverage='0.001')]}
  )
  async with venue.trader() as gtrade:
    btc = await gtrade.perp.market(MARKET)
    with pytest.raises(LeverageNotSet):
      await btc.place_order(buy())
    await btc.set_leverage(Decimal(10))
    for off_grid in (buy('0.0000015'), buy(price='76000.05'), buy('0')):
      with pytest.raises(ValueError):
        await btc.place_order(off_grid)
    with pytest.raises(OrderRejected, match='not within'):
      await btc.place_order(buy(price='74504'))
    with pytest.raises(OrderRejected, match='no position'):
      await btc.place_order(sell(), settings=REDUCE_ONLY)
    eth = await gtrade.perp.market(ETH)
    eth.shared.leverages['ETH/USD'] = Decimal(10)
    with pytest.raises(OrderRejected, match='no new positions'):
      await eth.place_order(buy('1', '3000'))
    venue.answer('GET', '/prices', {'data': []})
    with pytest.raises(ApiError, match='no price'):
      await btc.place_order(buy())
  assert [call for call in venue.calls if call.method != 'GET'] == []
  assert venue.node.calls == []


@pytest.mark.parametrize('closing', [False, True])
async def test_refused_before_signing(venue: Venue, desk: Desk, closing: bool):
  """The venue prepares nothing, so nothing is signed."""
  path = write_path(desk, closing)
  venue.refuse('POST', path, 'SIMULATION_REVERTED', status=422)
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    with pytest.raises(OrderRejected, match='SIMULATION_REVERTED'):
      await btc.place_order(sell() if closing else buy())
  assert venue.node.calls == []


@pytest.mark.parametrize('closing', [False, True])
@pytest.mark.parametrize('status', [400, 404, 408, 409])
async def test_an_error_without_a_venue_code_is_not_a_rejection(
  venue: Venue, desk: Desk, closing: bool, status: int
):
  """A proxy's page says nothing about the order."""
  venue.answer('POST', write_path(desk, closing), '<html>', status=status)
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    with pytest.raises(ApiError) as error:
      await btc.place_order(sell() if closing else buy())
    assert not isinstance(error.value, OrderRejected)
  assert venue.node.calls == []


def write_path(desk: Desk, closing: bool) -> str:
  """Where an order is prepared: an open, or the close of the long it adds."""
  if closing:
    desk.hold()
    return f'/positions/{POSITION_ID}/close'
  else:
    return '/orders'


async def test_an_order_that_expired_is_not_signed(venue: Venue, desk: Desk):
  """It was prepared, but too long ago."""
  past = millis(datetime.now(timezone.utc) - timedelta(seconds=1))
  answer = prepared(order(price='74504', slippage='0.5'))
  transaction = answer['transaction']
  assert isinstance(transaction, Mapping)
  answer['transaction'] = {**transaction, 'expiresAt': past}
  venue.answer('POST', '/orders', answer)
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    with pytest.raises(OrderRejected, match='expired'):
      await btc.place_order(buy())
  assert venue.node.sent == []


async def test_a_conflicting_client_id_is_the_venues_error(venue: Venue, desk: Desk):
  """The other order may well be alive, so this is not a rejection."""
  venue.refuse('POST', '/orders', 'IDEMPOTENCY_CONFLICT', status=409)
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    with pytest.raises(BadRequest):
      await btc.place_order(buy(client_order_id='mine'))


@pytest.mark.parametrize(
  ('qty', 'sent'),
  [
    ('0.0004', '0.0004'),
    ('0.00123', '0.00124'),
    ('0.00124', '0.00124'),
    ('0.001234', '0.00124'),
    ('0.5', '0.00124'),
  ],
)
async def test_a_sell_closes_the_long(venue: Venue, desk: Desk, qty: str, sent: str):
  """In part, or whole from within one step of it: a position's size is not on the grid, so
  a whole close names it rounded up. A sell larger than the long opens nothing."""
  desk.hold(size='0.001234')
  async with venue.trader() as gtrade:
    btc = await gtrade.perp.market(MARKET)
    placed = await btc.place_order(sell(qty), confirm=WAIT)
    state = await btc.query_order(placed.id)
  (close,) = venue.requests('POST', f'/positions/{POSITION_ID}/close')
  assert close.body['size'] == sent
  # 2.018% from the mark, less 0.1% for it to move before the venue prices the close
  assert close.body['slippage'] == '1.918'
  filled = min(Decimal(sent), Decimal('0.001234'))
  assert placed.filled_qty == filled
  assert state is not None and not state.active
  assert state.filled_qty == -filled
  assert venue.requests('POST', '/orders') == []


async def test_a_partial_close_keeps_to_the_grid(venue: Venue, desk: Desk):
  """The size of a partial close is refused as an open's is."""
  desk.hold(size='1')
  async with venue.trader() as gtrade:
    btc = await gtrade.perp.market(MARKET)
    with pytest.raises(ValueError):
      await btc.place_order(sell('0.0010001'))


async def test_the_largest_opposite_usdc_trade_is_closed(venue: Venue, desk: Desk):
  """Same-side trades, other markets and other collaterals are not touched."""
  desk.hold(id='1', size='0.001')
  desk.hold(id='2', size='0.002')
  desk.hold(id='3', size='5', side='short')
  desk.hold(id='4', size='5', market='ETH/USD')
  desk.hold(id='5', size='5', collateralSymbol='DAI')
  async with venue.trader() as gtrade:
    btc = await gtrade.perp.market(MARKET)
    await btc.place_order(sell('0.002'))
  assert len(venue.requests('POST', '/positions/2/close')) == 1


async def test_a_long_in_another_collateral_is_not_hedged(venue: Venue, desk: Desk):
  """This exchange cannot close it, and must not open a short beside it."""
  desk.hold(collateralSymbol='DAI')
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    with pytest.raises(ApiError, match='DAI'):
      await btc.place_order(sell())
  assert venue.node.sent == []


async def test_an_open_that_could_fill_worse_is_withdrawn(venue: Venue, desk: Desk):
  """The venue centres the band on another price than the one asked for."""

  def reprice(call: Call) -> Reply:
    """Prepare the order at the caller's limit, from where it can fill 2% worse."""
    changed: Row = {**call.body, 'price': '76000'}
    return desk.write(**changed)

  venue.on('POST', '/orders', reprice)
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    with pytest.raises(OrderRejected, match='worse'):
      await btc.place_order(buy(price='76000'))
  assert venue.node.calls == []
  assert [row['status'] for row in desk.orders.values()] == ['expired']


def stored_trade(slippage: int, *, long: bool = True) -> Row:
  """An open BTC/USD trade that stores a closing slippage, in thousandths of a percent."""
  trade = open_trade(trade={'pairIndex': '0', 'long': long})
  info = trade['tradeInfo']
  assert isinstance(info, Mapping)
  return {**trade, 'tradeInfo': {**info, 'maxSlippageP': str(slippage)}}


@pytest.mark.parametrize(
  ('reply', 'stored', 'limit'),
  [
    ('73500', 0, '73000'),
    (None, 0, '73000'),
    ('74504', 0, '74000'),
    ('74504', 3000, '73000'),
  ],
)
async def test_a_close_that_could_fill_worse_is_withdrawn(
  venue: Venue, desk: Desk, reply: str | None, stored: int, limit: str
):
  """The venue's price moved or is missing, the contracts' 1% passes the price asked,
  or the position stores a wider slippage: nothing is signed."""
  desk.hold()
  desk.close_price = reply
  venue.answer('GET', f'/open-trades/{TRADER}', [stored_trade(stored)])
  async with venue.trader() as gtrade:
    btc = await gtrade.perp.market(MARKET)
    with pytest.raises(OrderRejected, match='worse'):
      await btc.place_order(sell(price=limit))
  assert venue.node.calls == []
  assert [row['status'] for row in desk.orders.values()] == ['expired']


@pytest.mark.parametrize(('limit', 'closes'), [('48064.3', True), ('48064.4', False)])
async def test_a_close_recorded_on_the_venue(
  venue: Venue, desk: Desk, limit: str, closes: bool
):
  """Its order has no price: 1% below the one in its transaction is the worst fill. The
  position shows more decimals than the venue takes, so the size is named, rounded up."""
  desk.hold(size='0.00009999')
  prices: list[Json] = [price(mark='48549.8', index='48549.8')]
  venue.answer('GET', '/prices', {'data': prices})
  desk.answer_close(RECORDED_CLOSE, size='0.00009999')
  async with venue.trader() as gtrade:
    btc = await gtrade.perp.market(MARKET)
    if closes:
      await btc.place_order(sell('0.000100020366716504', limit))
    else:
      with pytest.raises(OrderRejected, match='worse'):
        await btc.place_order(sell('0.000100020366716504', limit))
  (close,) = venue.requests('POST', f'/positions/{POSITION_ID}/close')
  assert close.body['size'] == '0.0001'
  assert len(venue.node.accepted) == closes


@pytest.mark.parametrize(
  ('held', 'call'),
  [('0.001', close_call('74504', size='0.0009')), ('0.002', close_call('74504'))],
)
async def test_another_close_than_the_one_asked_for_is_not_signed(
  venue: Venue, desk: Desk, held: str, call: bytes
):
  """A part when the whole was asked for would leave a rest, and the whole when a part
  was would close too much."""
  desk.hold(size=held)
  desk.answer_close(delegated(call), size='0.001')
  async with venue.trader() as gtrade:
    btc = await gtrade.perp.market(MARKET)
    with pytest.raises(OrderRejected, match='another close'):
      await btc.place_order(sell('0.001'))
  assert venue.node.calls == []


async def test_a_close_right_after_an_open(venue: Venue, desk: Desk):
  """The open fills once it is pending, and then shows the oracle's hash: it is still
  ours. The close takes the whole position at once, and says what it filled."""
  desk.status = 'pending'
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    opened = await btc.place_order(buy())
    desk.status = 'filled'
    desk.land(opened.id, tx_hash(venue.node.accepted[0]))
    desk.hold()
    state = await btc.query_order(opened.id)
    assert state is not None and (state.active, state.filled_qty) == (
      False,
      Decimal('0.001'),
    )
    closed = await btc.place_order(sell(), confirm=WAIT)
    state = await btc.query_order(closed.id)
  assert closed.filled_qty == Decimal('0.001')
  assert state is not None and (state.active, state.price) == (False, Decimal(73000))
  (close,) = venue.requests('POST', f'/positions/{POSITION_ID}/close')
  assert close.body['size'] == '0.001'


async def test_the_slippage_of_the_other_side_does_not_hold_up_a_close(
  venue: Venue, desk: Desk
):
  """Only what the longs store bounds the close of a long."""
  desk.hold()
  venue.answer('GET', f'/open-trades/{TRADER}', [stored_trade(9000, long=False)])
  async with venue.trader() as gtrade:
    btc = await gtrade.perp.market(MARKET)
    await btc.place_order(sell())
  assert len(venue.node.accepted) == 1


async def test_a_close_without_a_mark_uses_its_expected_price(venue: Venue, desk: Desk):
  """A disabled market can lose its price; its positions can still be closed."""
  desk.hold()
  venue.answer('GET', '/prices', {'data': []})
  async with venue.trader() as gtrade:
    btc = await gtrade.perp.market(MARKET)
    await btc.place_order(sell())
  (close,) = venue.requests('POST', f'/positions/{POSITION_ID}/close')
  assert close.body == {'size': '0.001'}


async def test_the_id_can_change_after_submit(venue: Venue, desk: Desk):
  """The order is found by the id the caller was given, by its final one, and by its
  transaction hash. Only this client knows that it sells."""
  desk.hold()
  desk.status = 'prepared'
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    placed = await btc.place_order(sell())
    desk.status, desk.final_id = 'filled', '77'
    hash = tx_hash(venue.node.accepted[0])
    desk.land(placed.id, hash)
    states = [await btc.query_order(id) for id in (placed.id, '77', hash)]
  assert [state and (state.id, state.filled_qty) for state in states] == [
    ('77', Decimal('-0.001'))
  ] * 3


async def test_an_id_of_two_orders_names_neither(venue: Venue, desk: Desk):
  """The first never landed, and the venue gave the id it predicted for it to the next.
  Neither's fill is reported as the other's, and each is found by its hash."""
  async with venue.trader() as gtrade:
    btc, eth = await ready(gtrade), await ready(gtrade, ETH)
    await eth.place_order(buy('0.01', '2200'))
    venue.node.down = True
    with pytest.raises(NetworkError):
      await btc.place_order(buy())
    lost, id = tx_hash(venue.node.sent[-1]), list(desk.orders)[-1]
    venue.node.down = False
    desk.final_id = id
    placed = await btc.place_order(buy('0.003'), confirm=WAIT)
    assert (placed.id, placed.filled_qty) == (id, Decimal('0.003'))
    for ask in (btc.query_order, btc.cancel_order):
      with pytest.raises(ApiError, match=lost):
        await ask(id)
    first = await btc.query_order(lost)
    second = await btc.query_order(tx_hash(venue.node.accepted[-1]))
  assert first is not None and (first.active, first.filled_qty) == (False, 0)
  assert second is not None and second.filled_qty == Decimal('0.003')


async def test_a_lost_submit_does_not_lose_the_order(venue: Venue, desk: Desk):
  """The venue watches the chain: the order is found by its hash under its new id."""
  desk.final_id = '77'

  def create(call: Call) -> Reply:
    """Prepare the order, whose submit answer gets lost."""
    reply = desk.create(call)
    venue.on('POST', f'/orders/{desk.next_id}/submit', lose)
    return reply

  def lose(call: Call) -> Reply:
    """Take the hash, and fail to answer."""
    desk.submit(call)
    return Reply(body=None, status=502)

  venue.on('POST', '/orders', create)
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    placed = await btc.place_order(buy(), confirm=WAIT)
  assert (placed.id, placed.filled_qty) == ('77', Decimal('0.001'))


async def test_a_predicted_id_that_went_to_another_order(venue: Venue, desk: Desk):
  """An order under our id with another hash is not ours: ours is looked up."""
  desk.status = 'pending'
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    placed = await btc.place_order(buy())
    ours = desk.orders.pop(placed.id)
    desk.add({**ours, 'id': '77'})
    desk.add(order(id=placed.id, txHash='0x' + 'ab' * 32, status='filled'))
    state = await btc.query_order(placed.id)
  assert state is not None
  assert (state.id, state.active) == ('77', True)


@pytest.mark.parametrize(
  ('status', 'reason', 'error'),
  [
    ('rejected', 'EXPOSURE_LIMITS', OpenInterestCapped),
    ('rejected', 'SLIPPAGE', OrderRejected),
  ],
)
async def test_rejected_at_submit(
  venue: Venue,
  desk: Desk,
  status: str,
  reason: str,
  error: type[OrderRejected],
):
  """The venue already says why."""
  desk.status, desk.reason = status, reason
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    with pytest.raises(error, match=reason):
      await btc.place_order(buy())


@pytest.mark.parametrize('closing', [False, True])
async def test_cancelled_by_the_venue_later(venue: Venue, desk: Desk, closing: bool):
  """`confirm` answers that nothing filled, and the next order is not held up."""
  if closing:
    desk.hold()
  desk.status = 'pending'

  async def reject():
    """Let the oracle refuse the order once it is pending."""
    while not any(row['status'] == 'pending' for row in desk.orders.values()):
      await asyncio.sleep(0.01)
    for row in desk.orders.values():
      row.update(status='rejected', reason='SLIPPAGE')

  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    wanted = sell() if closing else buy()
    placed, _ = await asyncio.gather(btc.place_order(wanted, confirm=WAIT), reject())
    assert placed.filled_qty == 0
    state = await btc.query_order(placed.id)
    assert state is not None and not state.active
    desk.status = 'filled'
    await btc.place_order(wanted)
  assert nonces(venue) == [7, 8]


async def test_a_sell_right_after_a_buy_waits_for_the_position(
  venue: Venue, desk: Desk
):
  """Positions lag behind the fill: the sell closes the new long, and opens nothing."""
  stale = 3

  def read_positions(_: Call) -> Reply:
    """No position for a few reads."""
    nonlocal stale
    if venue.node.accepted:
      stale -= 1
    if stale == 0:
      desk.hold()
    return Reply(body={'data': desk.positions})

  venue.on('GET', f'{ACCOUNT}/positions', read_positions)
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    await btc.place_order(buy())
    await btc.place_order(sell())
  assert len(venue.requests('POST', '/orders')) == 1
  assert len(venue.requests('POST', f'/positions/{POSITION_ID}/close')) == 1


@pytest.mark.parametrize('status', ['filled', 'pending', 'timed_out'])
async def test_a_sell_never_opens_beside_an_unseen_buy(
  venue: Venue, desk: Desk, status: str
):
  """The position never shows, or the buy may still fill: the sell sends nothing. An
  existing long can still be closed, by a named size since it may have grown."""
  desk.status = status
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    bought = await btc.place_order(buy())
    with pytest.raises(ApiError, match=bought.id):
      await btc.place_order(sell())
    assert len(venue.node.sent) == 1
    desk.hold(id='8', size='0.0010049')
    if status != 'filled':
      await btc.place_order(sell('1'))
      (close,) = venue.requests('POST', '/positions/8/close')
      assert Decimal(str(close.body['size'])) == Decimal('0.001')


@pytest.mark.parametrize('status', ['pending', 'timed_out'])
async def test_a_position_is_not_closed_twice(venue: Venue, desk: Desk, status: str):
  """While a close is unresolved another long can be closed, but not the same one. The
  node has the close, so the error does not say to repeat it."""
  desk.hold(id='1', size='0.002')
  desk.hold(id='2', size='0.001')
  desk.status = status
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    await btc.place_order(sell('0.002'))
    await btc.place_order(sell('0.002'))
    with pytest.raises(ApiError, match='may still close') as error:
      await btc.place_order(sell('0.002'))
    assert ('cancel_order ends' in str(error.value)) == (status == 'timed_out')
    assert 'sent again' not in str(error.value)
  assert len(venue.requests('POST', '/positions/1/close')) == 1
  assert len(venue.requests('POST', '/positions/2/close')) == 1


async def test_two_orders_at_once_take_consecutive_nonces(venue: Venue, desk: Desk):
  """On different markets, from one wallet: the nonce is read once."""
  async with venue.trader() as gtrade:
    btc, eth = await ready(gtrade), await ready(gtrade, ETH)
    await asyncio.gather(
      btc.place_order(buy()), eth.place_order(buy('0.01', price='2200'))
    )
  assert nonces(venue) == [7, 8]
  names = [name for name, _ in venue.node.calls]
  assert names.count('eth_getTransactionCount') == 1


async def test_place_orders_answers_each(venue: Venue, desk: Desk):
  """A refused one does not stop the others."""
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    first, second = await btc.place_orders([buy(), buy(price='1')])
  assert isinstance(first, OrderResponse)
  assert isinstance(second, OrderRejected)


@pytest.mark.parametrize('status', ['prepared', 'pending', 'filled'])
async def test_an_order_of_another_process_is_not_signed(
  venue: Venue, desk: Desk, status: str
):
  """After a restart its bytes are gone, and it may have been sent, however recently.
  Asking again changes nothing."""
  desk.add(order(id='5', clientId='mine', status=status, price='74504'))
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    for _ in range(2):
      with pytest.raises(ApiError, match='order 5 .* not signed by this') as error:
        await btc.place_order(buy(client_order_id='mine'))
      assert not isinstance(error.value, OrderRejected)
  assert venue.node.calls == []


async def test_an_order_somebody_sent_is_not_signed(venue: Venue, desk: Desk):
  """The venue answers one that has a transaction already."""
  venue.answer('POST', '/orders', prepared(order(txHash='0x' + 'ab' * 32)))
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    with pytest.raises(ApiError, match='not signed by this process'):
      await btc.place_order(buy(client_order_id='mine'))
  assert venue.node.calls == []


async def test_an_order_whose_preparation_was_lost_is_signed(venue: Venue, desk: Desk):
  """This process asked for it and never signed it, so a retry may: it asks for the same
  order even though the mark moved, since the venue refuses another one."""

  def lose(call: Call) -> Reply:
    """Prepare the order, and fail to answer."""
    desk.create(call)
    return Reply(body=None, status=502)

  venue.on('POST', '/orders', lose)
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    with pytest.raises(ApiError):
      await btc.place_order(buy(client_order_id='mine'))
    assert venue.node.calls == []
    venue.on('POST', '/orders', desk.create)
    venue.answer('GET', '/prices', {'data': [price(mark='74600')]})
    with pytest.raises(ValueError):
      await btc.place_order(buy('0.002', client_order_id='mine'))
    placed = await btc.place_order(buy(client_order_id='mine'))
  assert list(desk.orders) == [placed.id]
  assert len(venue.node.accepted) == 1


async def test_a_lost_preparation_that_expired_is_not_signed(venue: Venue, desk: Desk):
  """The retry came too late: the venue answers the order as it is now."""

  def lose(call: Call) -> Reply:
    """Prepare the order, fail to answer, and let it expire."""
    desk.create(call)
    desk.orders[str(desk.next_id)]['status'] = 'expired'
    return Reply(body=None, status=502)

  venue.on('POST', '/orders', lose)
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    with pytest.raises(ApiError):
      await btc.place_order(buy(client_order_id='mine'))
    venue.on('POST', '/orders', desk.create)
    with pytest.raises(ApiError, match='expired'):
      await btc.place_order(buy(client_order_id='mine'))
  assert venue.node.calls == []


@pytest.mark.parametrize(
  ('code', 'status', 'raised'),
  [
    ('SIMULATION_REVERTED', 422, OrderRejected),
    ('SCOPE_LEVERAGE_EXCEEDED', 403, AuthError),
    ('RATE_LIMITED', 429, RateLimited),
  ],
)
async def test_a_refused_order_is_asked_for_anew(
  venue: Venue, desk: Desk, code: str, status: int, raised: type[ApiError]
):
  """Nothing exists under its client order id: the retry has the leverage and the mark of
  its own time."""
  venue.refuse('POST', '/orders', code, status=status)
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    with pytest.raises(raised):
      await btc.place_order(buy(client_order_id='mine'))
    venue.on('POST', '/orders', desk.create)
    venue.answer('GET', '/prices', {'data': [price(mark='70000')]})
    await btc.set_leverage(Decimal(2))
    await btc.place_order(buy(price='71000', client_order_id='mine'))
  body = venue.requests('POST', '/orders')[-1].body
  assert (body['leverage'], body['price']) == ('2', '70000')
  assert len(venue.node.accepted) == 1


async def test_a_lost_preparation_keeps_its_leverage(venue: Venue, desk: Desk):
  """The venue may have the order at the old one, so the new one cannot be honoured."""
  venue.answer('POST', '/orders', None, status=502)
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    with pytest.raises(ApiError):
      await btc.place_order(buy(client_order_id='mine'))
    venue.on('POST', '/orders', desk.create)
    await btc.set_leverage(Decimal(2))
    with pytest.raises(ValueError, match='leverage 10'):
      await btc.place_order(buy(client_order_id='mine'))
    await btc.set_leverage(Decimal(10))
    await btc.place_order(buy(client_order_id='mine'))
  assert len(venue.node.accepted) == 1


async def test_a_refused_retry_keeps_a_lost_preparation(venue: Venue, desk: Desk):
  """The refusal is of the retry: the order whose answer was lost can still be signed."""

  def lose(call: Call) -> Reply:
    """Prepare the order, but lose the answer."""
    desk.create(call)
    return Reply(body=None, status=502)

  venue.on('POST', '/orders', lose)
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    with pytest.raises(ApiError):
      await btc.place_order(buy(client_order_id='mine'))
    venue.refuse('POST', '/orders', 'RATE_LIMITED', status=429)
    with pytest.raises(RateLimited):
      await btc.place_order(buy(client_order_id='mine'))
    venue.on('POST', '/orders', desk.create)
    await btc.place_order(buy(client_order_id='mine'))
  assert len(desk.orders) == len(venue.node.accepted) == 1


async def test_a_withdrawn_order_stays_rejected(venue: Venue, desk: Desk):
  """This client prepared it and gave it up: a repeat is no more ambiguous than the first
  answer."""

  def reprice(call: Call) -> Reply:
    """Prepare the order at the caller's limit, from where it can fill worse."""
    reply = desk.create(call)
    desk.orders[str(desk.next_id)]['price'] = '76000'
    return reply

  def existing(_: Call) -> Reply:
    """The order that has the client id."""
    return Reply(body=prepared(desk.orders[str(desk.next_id)]))

  venue.on('POST', '/orders', reprice)
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    with pytest.raises(OrderRejected, match='worse'):
      await btc.place_order(buy(client_order_id='mine'))
    venue.on('POST', '/orders', existing)
    for _ in range(2):
      with pytest.raises(OrderRejected, match='never sent'):
        await btc.place_order(buy(client_order_id='mine'))
  assert venue.node.calls == []


async def test_the_same_client_id_is_the_same_order(venue: Venue, desk: Desk):
  """A repeat answers the order placed; another order cannot take its id."""
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    first = await btc.place_order(buy(client_order_id='mine'))
    again = await btc.place_order(buy(client_order_id='mine'))
    assert again.id == first.id
    with pytest.raises(ValueError):
      await btc.place_order(buy('0.002', client_order_id='mine'))
  assert len(venue.node.sent) == 1


async def test_a_misspelled_setting_is_refused(venue: Venue):
  """Ignored, it would open a position that was only to be closed."""
  misspelled: Settings = json.loads('{"gtrade": {"reduce_onli": true}}')
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    venue.calls.clear()
    with pytest.raises(ValueError, match='reduce_onli'):
      await btc.place_order(sell(), settings=misspelled)
  assert (venue.calls, venue.node.calls) == ([], [])


async def test_reduce_only_never_opens(venue: Venue, desk: Desk):
  """It closes what there is, however large the order; it refuses to repeat an order that
  opened; and it does not close a position twice."""
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    await btc.place_order(sell(client_order_id='open'))
    with pytest.raises(ValueError, match='without reduce_only'):
      await btc.place_order(sell(client_order_id='open'), settings=REDUCE_ONLY)
    assert len(venue.node.sent) == 1
    desk.hold(side='short')
    desk.status = 'pending'
    await btc.place_order(buy('5'), settings=REDUCE_ONLY)
    with pytest.raises(ApiError, match='may still close'):
      await btc.place_order(buy('5'), settings=REDUCE_ONLY)
  assert len(venue.requests('POST', '/orders')) == 1
  assert len(venue.node.sent) == 2


@pytest.mark.parametrize(
  ('held', 'closed'), [('0.0010049', '0.001'), ('0.001', '0.00099')]
)
@pytest.mark.parametrize('status', ['pending', 'timed_out'])
async def test_a_buy_placed_elsewhere_is_not_hedged(
  venue: Venue, desk: Desk, status: str, held: str, closed: str
):
  """Another program, or this one before a restart, may be opening a long. A long that is
  already there can still be closed, but not all of it since it may have
  grown."""
  desk.add(order(id='5', status=status, txHash='0x' + 'ab' * 32))
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    with pytest.raises(ApiError, match='order 5.* may still open a long') as error:
      await btc.place_order(sell())
    assert ('cancel_order' in str(error.value)) == (status == 'timed_out')
    assert venue.node.calls == []
    desk.hold(size=held)
    await btc.place_order(sell('1'))
  (close,) = venue.requests('POST', f'/positions/{POSITION_ID}/close')
  assert Decimal(str(close.body['size'])) == Decimal(closed)


async def test_a_position_closed_elsewhere_is_not_closed_twice(
  venue: Venue, desk: Desk
):
  """The venue does not say which position a pending close is of. A close timed out and
  reclaimed is over."""
  row = desk.add(
    order(id='5', status='pending', reduceOnly=True, txHash='0x' + 'ab' * 32)
  )
  desk.hold()
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    with pytest.raises(ApiError, match='order 5 may be closing'):
      await btc.place_order(sell())
    assert venue.node.calls == []
    row.update(status='timed_out', reclaimTxHash='0x' + 'cd' * 32)
    await btc.place_order(sell())


@pytest.mark.parametrize('closing', [False, True])
@pytest.mark.parametrize('status', ['prepared', 'timed_out', 'filled'])
async def test_an_order_from_before_a_restart_counts(
  venue: Venue, desk: Desk, status: str, closing: bool
):
  """Sent but not on the chain yet, timed out, or filled a moment ago while positions
  still miss it: a new client neither hedges the buy nor repeats the close."""
  if closing:
    desk.hold(size='1')
  desk.status = status
  async with venue.trader() as gtrade:
    await (await ready(gtrade)).place_order(sell('0.4') if closing else buy())
  async with venue.trader() as gtrade:
    with pytest.raises(ApiError, match=f'{desk.next_id}.* (closing|hedge)'):
      await (await ready(gtrade)).place_order(sell('0.4'))
  assert len(venue.node.sent) == 1


@pytest.mark.parametrize('status', ['prepared', 'expired', 'filled'])
async def test_an_old_order_from_elsewhere_does_not_count(
  venue: Venue, desk: Desk, status: str
):
  """One the chain did not take within a minute never got there, and positions show an
  old fill. Nor does an order nobody sent count."""
  old = millis(datetime.now(timezone.utc) - timedelta(minutes=2))
  desk.add(
    order(
      id='5',
      status=status,
      txHash='0x' + 'ab' * 32,
      updatedAt=old,
      fill=order_fill(timestamp=old) if status == 'filled' else None,
    )
  )
  desk.add(order(id='6'))
  async with venue.trader() as gtrade:
    await (await ready(gtrade)).place_order(sell())
  assert len(venue.node.accepted) == 1


async def test_a_position_too_small_to_close_in_part(venue: Venue, desk: Desk):
  """A buy that may have grown it is unresolved, so all of it cannot be closed either."""
  desk.status = 'pending'
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    await btc.place_order(buy())
    desk.hold(size='0.000004')
    with pytest.raises(ApiError, match='too small'):
      await btc.place_order(sell())
  assert len(venue.node.sent) == 1


async def test_an_old_unresolved_order_is_not_waited_for(
  venue: Venue, desk: Desk, monkeypatch: pytest.MonkeyPatch
):
  """It had its time: the next order goes on at once."""
  monkeypatch.setattr(lookup, 'LAG', timedelta(0))
  monkeypatch.setattr(lookup, 'SETTLE_WAIT', 60)
  desk.status = 'pending'
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    await btc.place_order(buy())
    async with asyncio.timeout(5):
      await btc.place_order(buy())
  assert len(venue.node.sent) == 2


async def test_an_old_fill_has_shown(
  venue: Venue, desk: Desk, monkeypatch: pytest.MonkeyPatch
):
  """Its position may have been closed since, elsewhere: a sell then opens a short."""
  monkeypatch.setattr(lookup, 'LAG', timedelta(0))
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    await btc.place_order(buy())
    await btc.place_order(sell())
  assert [call.body['side'] for call in venue.requests('POST', '/orders')] == [
    'long',
    'short',
  ]


async def test_shared_reads_are_fresh_after_a_fill(venue: Venue, desk: Desk):
  """Whatever the age the caller accepts."""
  hour = timedelta(hours=1)
  venue.answer('GET', ACCOUNT, account(balance='100'))
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    assert (await btc.perp_position(ttl=hour)).size == 0
    assert await btc.available_notional(ttl=hour) == 1000
    placed = await btc.place_order(sell())
    assert placed.filled_qty == Decimal('0.001')
    desk.hold(side='short')
    venue.answer('GET', ACCOUNT, account(balance='90'))
    assert (await btc.perp_position(ttl=hour)).size == Decimal('-0.001')
    assert await btc.available_notional(ttl=hour) == 900


async def test_a_transaction_that_created_no_order(venue: Venue, desk: Desk):
  """The venue says so at once: nothing filled, and nothing is left unresolved."""
  desk.mismatch = True
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    with pytest.raises(OrderRejected, match='created no order'):
      await btc.place_order(buy())
    desk.mismatch = False
    await btc.place_order(sell())
  assert nonces(venue) == [7, 8]


@pytest.mark.parametrize('answer', ['mismatch', 'row'])
async def test_the_answer_about_another_order_is_not_ours(
  venue: Venue, desk: Desk, answer: str
):
  """The id predicted for our order went to another one, and ours landed under its own:
  whatever the venue answers about the first, ours is pending."""

  def create(call: Call) -> Reply:
    """Prepare our order, whose id goes to another one before it lands."""
    reply = desk.create(call)
    id = str(desk.next_id)
    ours = desk.orders.pop(id)
    filled = order_fill()
    other = desk.add(
      order(
        id=id, market='ETH/USD', status='filled', txHash='0x' + 'ab' * 32, fill=filled
      )
    )

    def submit(call: Call) -> Reply:
      """Land ours, and answer about the other."""
      desk.add({**ours, 'id': '77', 'txHash': call.body['txHash'], 'status': 'pending'})
      if answer == 'mismatch':
        return Reply(body=refusal('SUBMISSION_MISMATCH'), status=422)
      else:
        return Reply(body=other)

    venue.on('POST', f'/orders/{id}/submit', submit)
    return reply

  venue.on('POST', '/orders', create)
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    placed = await btc.place_order(buy())
    assert (placed.id, placed.filled_qty) == ('77', None)
    with pytest.raises(ApiError, match='order 77 .*hedge'):
      await btc.place_order(sell())
  assert len(venue.node.sent) == 1


async def test_an_order_that_landed_under_another_id_beside_its_old_record(
  venue: Venue, desk: Desk
):
  """The record under the predicted id still says that nothing was sent: ours is pending,
  and must not be reported as never placed."""

  def create(call: Call) -> Reply:
    """Prepare our order, which lands under its own id."""
    reply = desk.create(call)
    id = str(desk.next_id)

    def submit(call: Call) -> Reply:
      """Land it, leaving the old record, and answer about that one."""
      ours: Row = {**desk.orders[id], 'id': '77', 'status': 'pending'}
      desk.add({**ours, 'txHash': call.body['txHash']})
      return Reply(body=refusal('SUBMISSION_MISMATCH'), status=422)

    venue.on('POST', f'/orders/{id}/submit', submit)
    return reply

  venue.on('POST', '/orders', create)
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    placed = await btc.place_order(buy())
  assert (placed.id, placed.filled_qty) == ('77', None)


async def test_a_mismatch_leaves_an_order_nobody_shows_unresolved(
  venue: Venue, desk: Desk
):
  """The id went to another order and ours is not listed yet: it may still fill."""
  desk.mismatch = True

  def create(call: Call) -> Reply:
    """Prepare our order, and give its id to another."""
    reply = desk.create(call)
    desk.orders[str(desk.next_id)] = order(
      id=str(desk.next_id), market='ETH/USD', status='filled', txHash='0x' + 'ab' * 32
    )
    return reply

  venue.on('POST', '/orders', create)
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    placed = await btc.place_order(buy())
    state = await btc.query_order(tx_hash(venue.node.accepted[0]))
    assert state is not None and state.active
    with pytest.raises(ApiError, match=placed.id):
      await btc.place_order(sell())


async def test_a_transaction_that_reverted_later(
  venue: Venue, desk: Desk, monkeypatch: pytest.MonkeyPatch
):
  """The receipt was missing when the hash was reported. The venue is told again, and the
  order no longer blocks its market."""
  monkeypatch.setattr(lookup, 'REPORT_AGAIN', 0.3)
  desk.status = 'prepared'
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    placed = await btc.place_order(buy())
    state = await btc.query_order(placed.id)
    assert state is not None and state.active
    assert len(venue.requests('POST', f'/orders/{placed.id}/submit')) == 1
    with pytest.raises(ApiError, match=placed.id):
      await btc.place_order(sell())
    desk.status, desk.mismatch = 'filled', True
    await asyncio.sleep(0.3)
    state = await btc.query_order(placed.id)
    assert state is not None and (state.active, state.filled_qty) == (False, 0)
    desk.mismatch = False
    await btc.place_order(sell())
  assert nonces(venue) == [7, 8]


async def test_open_orders_and_unknown_ids(venue: Venue, desk: Desk):
  """Resting orders placed elsewhere show, on this market and in USDC only."""
  desk.add(order(id='1', type='limit', status='open', side='short', price='80000'))
  desk.add(order(id='2', type='limit', status='open', market='ETH/USD'))
  desk.add(order(id='3', type='limit', status='open', collateral='DAI'))
  async with venue.reader() as gtrade:
    btc = await gtrade.perp.market(MARKET)
    (resting,) = await btc.open_orders()
    assert (resting.id, resting.qty, resting.price, resting.active) == (
      '1',
      Decimal('-0.001'),
      Decimal(80000),
      True,
    )
    assert await btc.query_order('2') is None
    venue.refuse('GET', '/orders/4', 'ORDER_NOT_FOUND', status=404)
    assert await btc.query_order('4') is None
    venue.refuse('GET', '/orders/4', 'NOT_READY', status=503)
    with pytest.raises(ApiError):
      await btc.query_order('4')


async def test_a_pending_order_shows_as_open(venue: Venue, desk: Desk):
  """An order sent here says whether it buys, even a close."""
  desk.hold()
  desk.status = 'pending'
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    placed = await btc.place_order(sell())
    (pending,) = await btc.open_orders()
  assert (pending.id, pending.qty) == (placed.id, Decimal('-0.001'))


async def test_a_close_placed_elsewhere_raises(venue: Venue, desk: Desk):
  """The venue does not say whether it buys or sells."""
  desk.add(order(id='1', status='pending', reduceOnly=True))
  async with venue.reader() as gtrade:
    btc = await gtrade.perp.market(MARKET)
    with pytest.raises(ApiError, match='buys or sells'):
      await btc.open_orders()
    with pytest.raises(ApiError, match='buys or sells'):
      await btc.query_order('1')


async def test_an_expired_order_placed_elsewhere_is_done(venue: Venue, desk: Desk):
  """It was never sent."""
  desk.add(order(id='1', status='expired'))
  async with venue.reader() as gtrade:
    state = await (await gtrade.perp.market(MARKET)).query_order('1')
  assert state is not None and not state.active


@pytest.mark.parametrize(
  ('row', 'field'),
  [(order(id='1', status='filled'), 'fill'), (order(id='1', price=None), 'price')],
)
async def test_an_order_with_a_part_missing_raises(
  venue: Venue, desk: Desk, row: Row, field: str
):
  """Never a guess."""
  desk.add(row)
  async with venue.reader() as gtrade:
    with pytest.raises(MissingData) as error:
      await (await gtrade.perp.market(MARKET)).query_order('1')
  assert (error.value.market_id, error.value.field) == (MARKET, field)


async def test_a_prepared_order_is_withdrawn_without_a_transaction(
  venue: Venue, desk: Desk
):
  """There is nothing on the chain to cancel."""
  desk.add(order(id='1'))
  async with venue.trader() as gtrade:
    await (await gtrade.perp.market(MARKET)).cancel_order('1')
  assert desk.orders['1']['status'] == 'expired'
  assert venue.node.calls == []


def resting(desk: Desk, id: str, **changes: Json):
  """A limit order whose cancel is a transaction, shown once the node has it."""
  row = desk.add(order(id=id, type='limit', status='open', **changes))

  def cancel(_: Call) -> Reply:
    """Prepare the cancel."""
    return Reply(body=transaction_of(row))

  def read(_: Call) -> Reply:
    """The order, cancelled once a transaction for it was sent."""
    data = f'{int(id):064x}'
    if any(data in raw for raw in desk.venue.node.accepted):
      row['status'] = 'canceled'
    return Reply(body=row)

  desk.venue.on('DELETE', f'/orders/{id}', cancel)
  desk.venue.on('GET', f'/orders/{id}', read)


async def test_cancels_wait_until_they_show(venue: Venue, desk: Desk):
  """Each is a transaction of the same sender."""
  resting(desk, '1')
  resting(desk, '2')
  async with venue.trader() as gtrade:
    btc = await gtrade.perp.market(MARKET)
    await btc.cancel_orders(['1', '2'])
    assert await btc.open_orders() == []
  assert nonces(venue) == [7, 8]


async def test_cancel_open_orders_leaves_pending_ones(venue: Venue, desk: Desk):
  """The venue cancels no pending market order, nor does this touch other markets."""
  resting(desk, '1')
  resting(desk, '2', market='ETH/USD')
  desk.add(order(id='3', status='pending'))
  async with venue.trader() as gtrade:
    btc = await gtrade.perp.market(MARKET)
    await btc.cancel_open_orders()
  assert [id for id, row in desk.orders.items() if row['status'] == 'canceled'] == ['1']
  assert len(venue.node.sent) == 1


@pytest.mark.parametrize('gone', [False, True], ids=['one', 'and one gone'])
async def test_a_cancel_that_fails_does_not_stop_the_others(
  venue: Venue, desk: Desk, gone: bool
):
  """The error comes once every other cancel is done, and an order that is gone does not
  hide it."""
  for id in ('1', '2', '3', '4'):
    resting(desk, id)
  if gone:
    venue.refuse('DELETE', '/orders/1', 'ORDER_NOT_FOUND', status=404)
  venue.refuse('DELETE', '/orders/2', 'NO_REASON', status=503)
  async with venue.trader() as gtrade:
    btc = await gtrade.perp.market(MARKET)
    with pytest.raises(ApiError, match='NO_REASON') as error:
      await btc.cancel_open_orders()
    assert not isinstance(error.value, OrderNotFound)
    done = [id for id, row in desk.orders.items() if row['status'] == 'canceled']
  assert done == (['3', '4'] if gone else ['1', '3', '4'])


async def test_cancels_that_cannot_happen(venue: Venue, desk: Desk):
  """Unknown or done is `OrderNotFound`; a pending order is not; a refused cancel is not
  a rejected order; and one that does not show is unknown."""
  for id, status in (('1', 'filled'), ('2', 'pending')):
    desk.add(order(id=id, status=status, fill=order_fill()))
    venue.refuse('DELETE', f'/orders/{id}', 'ORDER_NOT_MODIFIABLE', status=409)
  venue.refuse('DELETE', '/orders/3', 'ORDER_NOT_FOUND', status=404)
  resting(desk, '4')
  async with venue.trader() as gtrade:
    btc = await gtrade.perp.market(MARKET)
    for id in ('1', '3'):
      with pytest.raises(OrderNotFound):
        await btc.cancel_order(id)
    with pytest.raises(BadRequest):
      await btc.cancel_order('2')
    venue.node.refuse = 'insufficient funds'
    with pytest.raises(ApiError) as error:
      await btc.cancel_order('4')
    assert not isinstance(error.value, OrderRejected)
    venue.node.refuse = None
    venue.answer('GET', '/orders/4', desk.orders['4'])
    with pytest.raises(NetworkError, match='does not show'):
      await btc.cancel_order('4')


async def test_a_timed_out_buy_is_reclaimed_by_a_cancel(venue: Venue, desk: Desk):
  """Until then it can fill, so it is active; after, it no longer blocks a sell."""
  desk.status = 'timed_out'
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    placed = await btc.place_order(buy(), confirm=timedelta(milliseconds=150))
    assert placed.filled_qty is None
    state = await btc.query_order(placed.id)
    assert state is not None and state.active
    row = desk.orders[placed.id]

    def reclaim(_: Call) -> Reply:
      """Prepare the reclaim, and show it."""
      answer = transaction_of({**row, 'id': '99'})
      row['reclaimTxHash'] = '0x' + 'ee' * 32
      return Reply(body={**answer, 'order': row})

    venue.on('DELETE', f'/orders/{placed.id}', reclaim)
    await btc.cancel_order(placed.id)
    state = await btc.query_order(placed.id)
    assert state is not None and not state.active
    desk.status = 'filled'
    await btc.place_order(sell())
  assert nonces(venue) == [7, 8, 9]


async def test_a_random_client_order_id_is_one_the_venue_takes(venue: Venue):
  """At most 64 characters, and never the same."""
  async with venue.public() as gtrade:
    btc = await gtrade.perp.market(MARKET)
    first, second = btc.random_client_order_id(), btc.random_client_order_id()
  assert first != second and len(first) == 32
