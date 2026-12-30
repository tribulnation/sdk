"""Placing, cancelling and replacing orders: what each outcome on the chain becomes."""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, Mock

import pytest
from solders.keypair import Keypair
from typing_extensions import Any
from typed_phoenix import (
  NetworkError as ClientNetworkError,
  RateLimited as ClientRateLimited,
  Receipt,
)
from tribulnation.phoenix import core
from tribulnation.phoenix.market.markets import PhoenixPerpMarket
from tribulnation.sdk.core import (
  ApiError,
  AuthError,
  BadRequest,
  Error,
  NetworkError,
  NotSupported,
  OpenInterestCapped,
  OrderNotFound,
  OrderRejected,
  RateLimited,
)
from tribulnation.sdk.market import Order, OrderResponse, Settings

from .chain import (
  Chain,
  Json,
  node_error,
  other_account,
  placed,
  program_error,
  summary,
)
from .fake import (
  BOOK,
  KEY,
  HOUR,
  T0,
  Row,
  Trading,
  account,
  market,
  order,
  pages,
  resting,
  subaccount,
)

D = Decimal
REDUCE_ONLY: Settings = {'phoenix': {'reduce_only': True}}
PLAIN: Settings = {}
ID = '0123456789abcdef0123456789abcdef'


def limit(qty: str = '0.1', price: str = '20', id: str | None = None) -> Order:
  """A limit order; a negative size sells."""
  return {'type': 'LIMIT', 'qty': D(qty), 'price': D(price), 'client_order_id': id}


def at_market(qty: str = '1', price: str = '100', id: str | None = None) -> Order:
  """A market order."""
  return {'type': 'MARKET', 'qty': D(qty), 'price': D(price), 'client_order_id': id}


async def test_an_order_that_rests(trading: Trading):
  """Its id is what cancels it, and nothing filled. A bid counts down from the top."""
  sol = trading.market()
  bid, ask = await sol.place_order(limit()), await sol.place_order(limit('-1', '30.50'))
  assert (bid.id, bid.filled_qty) == (f'20:{BOOK - 1}', 0)
  assert (ask.id, ask.filled_qty) == ('30.5:2', 0)
  assert [(o.side, o.ticks, o.lots) for o in trading.chain.orders] == [
    (0, 2000, 10),
    (1, 3050, 100),
  ]


@pytest.mark.parametrize('kind', ['LIMIT', 'MARKET'])
async def test_an_order_that_fills_whole(trading: Trading, kind: Any):
  """Its id is the signature of its transaction, and the fill is final."""
  trading.chain.offered = D(5)
  response = await trading.market().place_order({**at_market('-1'), 'type': kind})
  assert response.id in trading.chain.landed
  assert response.filled_qty == 1


async def test_an_order_that_fills_in_part_and_rests(trading: Trading):
  """The id of what rests, with what filled on arrival."""
  trading.chain.offered = D('0.4')
  response = await trading.market().place_order(limit('1'))
  assert (response.id, response.filled_qty) == (f'20:{BOOK - 1}', D('0.4'))


@pytest.mark.parametrize('offered', ['0', '0.4'])
async def test_a_market_order_that_does_not_fill_whole(trading: Trading, offered: str):
  """What filled, none included, and nothing rests."""
  trading.chain.offered = D(offered)
  response = await trading.market().place_order(at_market())
  assert response.id in trading.chain.landed
  assert response.filled_qty == D(offered)
  assert trading.chain.resting == {}


async def test_types_and_settings(trading: Trading):
  """Post-only and reduce-only reach the program, and a market order has a worst price."""
  sol = trading.market()
  for kind in ('LIMIT', 'POST_ONLY'):
    for settings in (PLAIN, REDUCE_ONLY):
      await sol.place_order({**limit(), 'type': kind}, settings=settings)
  assert [(o.post_only, o.reduce_only) for o in trading.chain.orders] == [
    (False, False),
    (False, True),
    (True, False),
    (True, True),
  ]
  await sol.place_order(at_market('1', '99.5'), settings=REDUCE_ONLY)
  reducing = trading.chain.orders[-1]
  assert (reducing.market, reducing.ticks, reducing.reduce_only) == (True, 9950, True)


@pytest.mark.parametrize(
  ('error', 'kind'),
  [
    ('MarginInsufficient', OrderRejected),
    ('OrderReduceOnlyIncreaseExposure', OrderRejected),
    ('OrderOpenInterestCapExceeded', OpenInterestCapped),
  ],
)
async def test_refused_by_phoenix_before_sending(
  trading: Trading, error: str, kind: type[Error]
):
  """A rejection with Phoenix's own name for it: nothing lands, and the id is free."""
  sol, trading.chain.error = trading.market(), error
  with pytest.raises(OrderRejected, match=error) as raised:
    await sol.place_order(limit(id=ID))
  assert type(raised.value) is kind
  assert trading.chain.landed == {}
  trading.chain.error = None
  assert (await sol.place_order(limit(id=ID))).id in trading.chain.ids()


@pytest.mark.parametrize(
  ('failure', 'kind'),
  [
    (program_error('OrderReduceOnlyIncreaseExposure'), OrderRejected),
    (node_error({'InstructionError': [0, 'ProgramFailedToComplete']}), ApiError),
    (node_error('InsufficientFundsForFee'), ApiError),
  ],
)
async def test_an_order_that_fails_on_the_chain(
  trading: Trading, failure: Json, kind: type[Error]
):
  """It passes the node's trial and then fails: a rejection only when Phoenix names the
  error. The id is free again."""
  data = failure['error']['data']

  def fail(method: str, params: list[Any]) -> Json | None:
    """Land the order as a failure."""
    if method == 'sendTransaction':
      return trading.chain.fail_landed(params, data['err'], data['logs'])

  sol = trading.market()
  trading.chain.faults.append(fail)
  with pytest.raises(kind, match='failed on the chain and did nothing') as raised:
    await sol.place_order(limit(id=ID))
  assert type(raised.value) is kind
  trading.chain.faults.clear()
  await sol.place_order(limit(id=ID))


@pytest.mark.parametrize(
  ('err', 'kind'),
  [
    ('AccountNotFound', ApiError),
    ({'InstructionError': [0, 'IncorrectAuthority']}, AuthError),
  ],
)
async def test_refused_by_solana(trading: Trading, err: object, kind: type[Error]):
  """A wallet without SOL is no rejection, and a key that may not trade is `AuthError`."""
  trading.chain.faults.append(
    lambda method, params: node_error(err) if method == 'sendTransaction' else None
  )
  with pytest.raises(kind, match='nothing was sent') as raised:
    await trading.market().place_order(limit())
  assert type(raised.value) is kind


@pytest.mark.parametrize(
  ('drops', 'kind', 'reason'),
  [
    ('reject', OrderRejected, 'Why'),
    ('discard', OrderRejected, 'OutsideExecutionPriceBand'),
    ('silence', ApiError, 'nothing rests'),
  ],
)
async def test_an_order_that_lands_and_is_not_placed(
  trading: Trading, drops: str, kind: type[Error], reason: str
):
  """A rejection when Phoenix says why, and otherwise not. The id is free again."""
  sol, trading.chain.drops = trading.market(), drops
  with pytest.raises(kind, match=reason) as raised:
    await sol.place_order(limit(id=ID))
  assert type(raised.value) is kind
  trading.chain.drops = None
  assert (await sol.place_order(limit(id=ID))).id in trading.chain.ids()


@pytest.mark.parametrize(('status', 'kind'), [(429, RateLimited), (401, AuthError)])
@pytest.mark.parametrize('method', ['getLatestBlockhash', 'sendTransaction'])
async def test_the_node_refuses(
  trading: Trading, method: str, status: int, kind: type[Error]
):
  """Its limit and its key, signing and sending: nothing was sent."""
  trading.chain.faults.append(lambda called, _: status if called == method else None)
  with pytest.raises(kind, match='othing was sent'):
    await trading.market().place_order(limit())
  assert trading.chain.landed == {}


async def test_a_position_authority(trading: Trading):
  """Its key signs, and the order is the wallet's."""
  sol = trading.market(Keypair(), wallet=str(KEY.pubkey()))
  trading.chain.offered = D(1)
  assert (await sol.place_order(at_market())).filled_qty == 1


async def test_only_our_own_trades_count(trading: Trading):
  """Another trader's summary can be in the same receipt, and an order that is not ours."""
  trading.chain.offered = D(1)
  trading.chain.extra = [
    summary(other_account(), side=0, lots=700),
    placed(b'theirs', 9, ticks=2000, lots=700),
  ]
  response = await trading.market().place_order(at_market())
  assert response.id in trading.chain.landed
  assert response.filled_qty == 1


async def test_events_that_cannot_be_read(trading: Trading):
  """The order may rest: no rejection, and its id stays taken."""
  sol = trading.market()
  trading.chain.extra = [b'\xff']
  for _ in range(2):
    with pytest.raises(ApiError, match='may rest') as raised:
      await sol.place_order(limit(id=ID))
    assert type(raised.value) is ApiError
  assert len(trading.chain.sent) == 1


def hide_events(chain: Chain):
  """Leave out what the program did, in every receipt: as no node should."""

  def fault(method: str, params: list[Any]) -> Json | None:
    """A receipt without them."""
    if method == 'getTransaction' and (found := chain.landed.get(params[0])):
      return {'result': {**found, 'meta': {**found['meta'], 'innerInstructions': []}}}

  chain.faults.append(fault)


@pytest.mark.parametrize('order', [limit(id=ID), at_market(id=ID)])
async def test_a_receipt_without_events(trading: Trading, order: Order):
  """Phoenix logs some for every order, so it proves nothing: neither that none was placed
  nor that none filled. The id stays taken until the events can be read."""
  sol, trading.chain.offered = trading.market(), D('0.05')
  hide_events(trading.chain)
  with pytest.raises(ApiError, match='may rest or have filled') as raised:
    await sol.place_order(order)
  assert type(raised.value) is ApiError
  trading.chain.faults.clear()
  assert (await sol.place_order(order)).filled_qty == D('0.05')
  assert len(trading.chain.sent) == 1


@pytest.mark.parametrize('cut', [True, False])
async def test_a_signature_whose_events_cannot_be_read(trading: Trading, cut: bool):
  """The order may rest, so it is not reported as gone and nothing replaces it."""
  sol, trading.chain.cut = trading.market(), cut
  if not cut:
    hide_events(trading.chain)
  with pytest.raises(ApiError, match='may rest'):
    await sol.place_order(limit())
  signature = next(iter(trading.chain.landed))
  for call in (
    sol.query_order(signature),
    sol.cancel_order(signature),
    sol.replace_order(signature, limit(price='21')),
  ):
    with pytest.raises(ApiError, match='may rest') as raised:
      await call
    assert type(raised.value) is ApiError
  assert len(trading.chain.resting) == 1


async def test_a_cancel_whose_events_cannot_be_read(trading: Trading):
  """It proves nothing, not even that the order was not there."""
  sol = trading.market()
  placed = await sol.place_order(limit())
  trading.chain.cut = True
  with pytest.raises(ApiError, match='not proven cancelled') as raised:
    await sol.cancel_order(placed.id)
  assert type(raised.value) is ApiError and placed.id in str(raised.value)


@pytest.mark.parametrize(
  'wrong',
  [
    {**limit(), 'type': 'market'},
    {**limit(), 'type': 'IOC'},
    limit('0'),
    limit('NaN'),
    limit('0.001'),
    limit(price='20.001'),
    limit(price='0'),
    limit(id='mine'),
    limit(id=ID.upper()),
    limit(id='0' * 32),
  ],
)
async def test_an_order_that_is_not_valid(trading: Trading, wrong: Order):
  """The node is never asked, and a replacement leaves the old order."""
  sol = trading.market()
  old = await sol.place_order(limit())
  calls = len(trading.chain.calls)
  for call in (sol.place_order(wrong), sol.replace_order(old.id, wrong)):
    with pytest.raises(BadRequest):
      await call
  assert len(trading.chain.calls) == calls


@pytest.mark.parametrize(
  'own',
  [
    {'nope': 1},
    {'reduce_only': 'yes'},
    {'valid_for': timedelta(0)},
    {'priority_fee': D(-1)},
    None,
  ],
)
async def test_settings_that_are_not_phoenixs(trading: Trading, own: Any):
  """An order meant to only reduce is never sent as another."""
  settings: Any = {'phoenix': own}
  sol = trading.market()
  for call in (
    sol.place_order(limit(), settings=settings),
    sol.replace_order('20:7', limit(), settings=settings),
    sol.cancel_order('20:7', settings=settings),
    sol.cancel_open_orders(settings=settings),
  ):
    with pytest.raises(ValueError):
      await call
  assert trading.chain.calls == []


async def test_an_isolated_only_market(trading: Trading):
  """It takes no orders on the cross account."""
  fresh: Row = {'keys': {}, 'markets': [market('SOL', isolatedOnly=True)]}
  trading.venue.exchange.get = AsyncMock(return_value=fresh)
  with pytest.raises(NotSupported):
    await trading.market().place_order(limit())
  assert trading.chain.calls == []


async def test_orders_use_the_market_as_it_is_now(
  trading: Trading, monkeypatch: pytest.MonkeyPatch
):
  """The list is read again for each order. While Phoenix limits that read the last one
  serves, and without one nothing is sent."""
  monkeypatch.setattr(core, 'FRESH', timedelta(0))
  sol = trading.market()
  read = trading.venue.exchange.get
  listed = await read()
  relisted: Row = {
    **listed,
    'markets': [market('SOL', tickSize=200, marketPubkey=account(8))],
  }
  await sol.rules()
  trading.venue.exchange.get = AsyncMock(return_value=relisted)
  await sol.place_order(limit())
  assert trading.chain.orders[-1].ticks == 1000
  trading.venue.exchange.get = AsyncMock(side_effect=ClientRateLimited(429, 'no', 30))
  await sol.place_order(limit())
  assert trading.chain.orders[-1].ticks == 1000
  with pytest.raises(RateLimited):
    await trading.market().place_order(limit())
  assert len(trading.chain.sent) == 2


@pytest.mark.parametrize(
  'refusal', [ClientRateLimited(429, 'no', 30), ClientNetworkError('no answer')]
)
async def test_the_last_market_list_serves(
  trading: Trading, monkeypatch: pytest.MonkeyPatch, refusal: Exception
):
  """For a minute to place, and at any age to cancel. Nothing waits for a rate limit."""
  monkeypatch.setattr(core, 'FRESH', timedelta(0))
  sol = trading.market()
  first, second = await sol.place_order(limit()), await sol.place_order(limit())
  trading.venue.exchange.get = AsyncMock(side_effect=refusal)
  third = await sol.place_order(limit())
  answers = sol.shared.reads.answers
  read_at, listed = answers['exchange']
  answers['exchange'] = read_at - 61, listed
  sleep = AsyncMock()
  with monkeypatch.context() as patch:
    patch.setattr(asyncio, 'sleep', sleep)
    with pytest.raises((RateLimited, NetworkError)):
      await sol.place_order(limit())
  sleep.assert_not_awaited()
  await sol.cancel_order(first.id)
  assert trading.chain.ids() == [second.id, third.id]
  await sol.cancel_open_orders()
  assert trading.chain.ids() == []


async def test_a_burst_reads_the_market_list_once(trading: Trading):
  """Phoenix would refuse most of twenty reads, and with them their orders."""
  read = trading.venue.exchange.get
  listed = await read()
  trading.venue.exchange.get = AsyncMock(
    side_effect=[listed, *[ClientRateLimited(429, 'no', 30)] * 40]
  )
  results = await trading.market().place_orders([limit()] * 20)
  assert all(isinstance(result, OrderResponse) for result in results)
  assert trading.venue.exchange.get.await_count == 1


async def test_two_orders_in_one_call(trading: Trading):
  """Each has its own transaction and result, equal ones too."""
  bad = limit(price='20.001')
  results = await trading.market().place_orders([limit(), bad, limit()])
  first, error, second = results
  assert isinstance(first, OrderResponse) and isinstance(second, OrderResponse)
  assert isinstance(error, BadRequest)
  assert sorted([first.id, second.id]) == sorted(trading.chain.ids())
  assert len(set(trading.chain.sent)) == 2


async def test_confirm(trading: Trading):
  """An order that never rested is final. One that rests is read until it ends, and its fill
  is then whole; still resting when the time is over, it is unknown."""
  sol, state = trading.market(), trading.venue.trader
  trading.chain.offered = D('0.4')
  filled = await sol.place_order(at_market(), confirm=timedelta(seconds=9))
  assert filled.filled_qty == D('0.4')
  wait = timedelta(milliseconds=150)
  part = await sol.place_order(limit('1', id=ID), confirm=wait)
  assert part.filled_qty is None
  sequence = int(part.id.split(':')[1])
  ended = order(BOOK - sequence, slot=1, created=T0)
  ended['placedOrder']['price'] = D(20)
  ended['fillBeforePlacement']['totalBaseQtyFilled'] = D('0.4')
  ended['currentOrderState']['filledBaseQty'] = D('0.6')
  state.orders_v2_paged = pages([ended])
  part = await sol.place_order(limit('1', id=ID), confirm=wait)
  assert part.filled_qty == 1
  assert len(trading.chain.sent) == 2


async def test_confirm_reads_only_what_ended_since(trading: Trading):
  """An order that is not shown yet is not looked for among those that ended before it."""
  sol, now = trading.market(), datetime.now(timezone.utc)
  before = order(1, slot=1, created=now - 2 * HOUR)
  trading.venue.trader.orders_v2_paged = Mock(
    side_effect=pages([before], AssertionError('An older page is not read'))
  )
  placed = await sol.place_order(limit())
  assert await sol.query_order(placed.id) is None
  trading.venue.trader.orders_v2_paged.assert_called_once()


async def test_what_filled_on_arrival_while_the_rest_rests(trading: Trading):
  """The state lacks it, so it is known for orders of this client only, by either id."""
  sol = trading.market()
  trading.chain.offered = D('0.4')
  placed = await sol.place_order(limit('1'))
  row = resting('20', int(placed.id.split(':')[1]))
  row.update(initialSizeLots=60, sizeRemainingLots=50)
  snapshot = {'subaccounts': [subaccount(orders=[{'symbol': 'SOL', 'orders': [row]}])]}
  trading.venue.trader.state = AsyncMock(return_value={'snapshot': snapshot})
  signature = next(iter(trading.chain.landed))
  for found in (await sol.query_order(placed.id), await sol.query_order(signature)):
    assert found is not None and found.active
    assert (found.id, found.qty, found.filled_qty) == (placed.id, 1, D('0.5'))
  [other] = await trading.market().open_orders()
  assert (other.qty, other.filled_qty) == (D('0.6'), D('0.1'))


async def test_query_by_signature(trading: Trading):
  """An order that never rested is read from its receipt, as it was asked for: changing the
  caller's order later changes nothing. Another client does not know its size."""
  sol, asked = trading.market(), at_market('-1')
  trading.chain.offered = D('0.4')
  placed = await sol.place_order(asked)
  asked['qty'], asked['price'] = D(7), D(1)
  found = await sol.query_order(placed.id)
  assert found is not None and not found.active
  assert (found.id, found.price, found.qty) == (placed.id, 100, -1)
  assert found.filled_qty == D('-0.4')
  assert await trading.market().query_order(placed.id) is None


async def test_the_signature_of_another_market(trading: Trading):
  """Its order is not one of this market, resting or not."""
  sol = trading.market()
  bonk = PhoenixPerpMarket(shared=sol.shared, symbol='kBONK')
  await sol.place_order(limit())
  rested = next(iter(trading.chain.landed))
  trading.chain.offered = D(1)
  filled = await sol.place_order(at_market())
  for signature in (rested, filled.id):
    assert await bonk.query_order(signature) is None
    with pytest.raises(OrderNotFound):
      await bonk.cancel_order(signature)
  assert len(trading.chain.resting) == 1


async def test_a_signature_that_failed(trading: Trading):
  """It placed nothing, also when this client does not know yet what became of it."""
  chain, sol = trading.chain, trading.market()
  data = program_error('MarginInsufficient')['error']['data']

  def fail(method: str, params: list[Any]) -> Json | int:
    """Land the order as a failure, and answer nothing."""
    if method == 'sendTransaction' and not chain.landed:
      chain.fail_landed(params, data['err'], data['logs'])
    return 502 if chain.landed else chain.truth(method, params)

  chain.faults.append(fail)
  with pytest.raises(NetworkError, match='Outcome unknown'):
    await sol.place_order(limit())
  chain.faults.clear()
  signature = next(iter(chain.landed))
  assert await sol.query_order(signature) is None
  with pytest.raises(OrderNotFound):
    await sol.cancel_order(signature)


async def test_cancel_order(trading: Trading):
  """One, and the others stay. The second time, or for an order that never rested, it is
  not found."""
  sol = trading.market()
  first, second = await sol.place_order(limit()), await sol.place_order(limit())
  await sol.cancel_order(first.id)
  assert trading.chain.ids() == [second.id]
  trading.chain.offered = D(1)
  filled = await sol.place_order(at_market())
  for id in (first.id, filled.id):
    with pytest.raises(OrderNotFound, match=id):
      await sol.cancel_order(id)
  assert trading.chain.ids() == [second.id]


@pytest.mark.parametrize('id', ['', '*', '20', '20:', '20:0', '0:0', '20:07', '20:7 '])
async def test_nothing_but_an_id_cancels(trading: Trading, id: str):
  """Not even beside a valid one."""
  sol = trading.market()
  placed = await sol.place_order(limit())
  calls = len(trading.chain.calls)
  with pytest.raises(ValueError):
    await sol.cancel_orders([placed.id, id])
  assert len(trading.chain.calls) == calls


async def test_the_order_of_another_trader(trading: Trading):
  """Its id cancels nothing, and neither does cancelling all of ours."""
  theirs = await trading.market(Keypair()).place_order(limit())
  sol = trading.market()
  with pytest.raises(OrderNotFound):
    await sol.cancel_order(theirs.id)
  await sol.place_order(limit())
  await sol.cancel_open_orders()
  assert trading.chain.ids() == [theirs.id]


async def test_many_at_once(trading: Trading):
  """Equal orders at once are as many orders, cancelled 20 at a time."""
  sol = trading.market()
  placed = await asyncio.gather(*[sol.place_order(limit()) for _ in range(35)])
  ids = [response.id for response in placed]
  assert sorted(ids) == sorted(trading.chain.ids())
  sent = len(trading.chain.sent)
  await sol.cancel_orders([*ids, ids[0]])
  assert trading.chain.resting == {}
  assert len(trading.chain.sent) == sent + 2


async def test_a_cancel_that_fails_in_part(trading: Trading):
  """The error names the orders that still rest, and only those."""
  sol = trading.market()
  placed = await asyncio.gather(*[sol.place_order(limit()) for _ in range(35)])
  sent = len(trading.chain.sent)
  trading.chain.faults.append(
    lambda method, _: (
      429
      if method == 'sendTransaction' and len(trading.chain.sent) == sent + 2
      else None
    )
  )
  with pytest.raises(ApiError) as raised:
    await sol.cancel_orders([response.id for response in placed])
  left = trading.chain.ids()
  assert len(left) in (15, 20)
  named = {response.id for response in placed if response.id in str(raised.value)}
  assert named == set(left)


async def test_a_signature_the_node_does_not_know_among_others(trading: Trading):
  """The others are cancelled, and the error names the one that may still land."""
  sol, unknown = trading.market(), '1' * 88
  first, second = await sol.place_order(limit()), await sol.place_order(limit())
  with pytest.raises(NetworkError, match='may still land') as raised:
    await sol.cancel_orders([first.id, unknown, second.id])
  assert trading.chain.ids() == []
  assert unknown in str(raised.value)
  assert first.id not in str(raised.value) and second.id not in str(raised.value)


async def test_a_replacement_that_the_node_refuses(trading: Trading):
  """The old order is gone by then, whatever the error says of the new one."""
  chain, sol = trading.chain, trading.market()
  old = await sol.place_order(limit())
  chain.faults.append(
    lambda method, _: (
      429 if method == 'sendTransaction' and len(chain.sent) == 3 else None
    )
  )
  with pytest.raises(RateLimited, match='nothing was sent'):
    await sol.replace_order(old.id, limit(price='21'))
  assert chain.ids() == []


async def test_a_cancel_that_phoenix_refuses(trading: Trading):
  """Never a rejection, which would say that the order is gone."""
  sol = trading.market()
  placed = await sol.place_order(limit())
  trading.chain.error = 'MarketStateDisallowsAction'
  for call in (sol.cancel_order(placed.id), sol.cancel_open_orders()):
    with pytest.raises(ApiError, match='MarketStateDisallowsAction') as raised:
      await call
    assert type(raised.value) is ApiError


async def test_cancel_open_orders_twice_in_one_block(trading: Trading):
  """They are two transactions, so what was placed in between is cancelled too."""
  sol = trading.market()
  for _ in range(2):
    await sol.place_order(limit())
    receipt = await sol.cancel_open_orders()
    assert isinstance(receipt, Receipt)
    assert trading.chain.resting == {}


async def test_replace_order(trading: Trading):
  """The old one goes, and the new one is another order. It is placed too when the old one
  has already ended."""
  sol = trading.market()
  old = await sol.place_order(limit())
  new = await sol.replace_order(old.id, limit('0.2', '21'))
  assert trading.chain.ids() == [new.id]
  await sol.cancel_order(new.id)
  again = await sol.replace_order(new.id, limit())
  assert trading.chain.ids() == [again.id]


async def test_a_replacement_with_a_used_id(trading: Trading):
  """It would give the order just cancelled: refused, and the old one stays."""
  sol = trading.market()
  old = await sol.place_order(limit(id=ID))
  with pytest.raises(BadRequest, match='already'):
    await sol.replace_order(old.id, limit(id=ID))
  assert trading.chain.ids() == [old.id]


async def test_the_client_order_id_of_another_order(trading: Trading):
  """Used for an order that asks for something else, it is refused."""
  sol = trading.market()
  first = await sol.place_order(limit(id=ID))
  post_only: Order = {**limit(id=ID), 'type': 'POST_ONLY'}
  for other in (limit('0.2', id=ID), post_only):
    with pytest.raises(BadRequest, match='already'):
      await sol.place_order(other)
  with pytest.raises(BadRequest, match='already'):
    await sol.place_order(limit(id=ID), settings=REDUCE_ONLY)
  assert first == await sol.place_order(limit(id=ID))
