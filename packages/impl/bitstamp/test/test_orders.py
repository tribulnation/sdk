"""Spot orders: placing at most once, settings, fills, replacing and looking up.

Nothing here is sent to Bitstamp. The replies are made up, except those of `recorded`.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import logging

import pytest
from typing_extensions import Awaitable, Callable, cast
from typed_bitstamp import AuthError as ClientAuthError
from typed_bitstamp import NetworkError as ClientNetworkError
from typed_bitstamp import RateLimited as ClientRateLimited
from typed_bitstamp import ValidationError as ClientValidationError
from typed_bitstamp.core.exc import ApiError as ClientApiError
from typed_bitstamp.core.exc import BadRequest as ClientBadRequest
from typed_bitstamp.market.markets import MarketInfo
from typed_bitstamp.orders.order_status import OrderStatus
from typed_bitstamp.schemas import OrderEvent

from tribulnation.bitstamp import BitstampMarket
from tribulnation.bitstamp.market import orders
from tribulnation.bitstamp.market.markets import BitstampSpotMarket
from tribulnation.sdk import ApiError, AuthError, BadRequest, NetworkError
from tribulnation.sdk import RateLimited, ValidationError
from tribulnation.sdk.core import (
  Context,
  MissingData,
  OrderNotFound,
  OrderRejected,
)
from tribulnation.sdk.market import Market, Order, Settings

from .conftest import Fake, not_found, open_order, order_event, recorded

SPOT = 'BTC/USD'
BUY: Order = {
  'type': 'LIMIT',
  'qty': Decimal('0.01'),
  'price': Decimal(10000),
  'client_order_id': 'mine',
}
MARKET_BUY: Order = {**BUY, 'type': 'MARKET'}


async def spot(venue: BitstampMarket) -> Market:
  """The spot market."""
  return await venue.market(f'spot:{SPOT}')


def operations(fake: Fake) -> list[str]:
  """Every private operation requested, in order."""
  return [operation for operation, _ in fake.private.requests]


def refusal(code: str) -> ClientBadRequest:
  """A refusal with one of Bitstamp's own codes."""
  body = {'status': 'error', 'reason': 'made up', 'response_code': code}
  return ClientBadRequest(400, body, code=code)


# Refusals: `OrderRejected` only with Bitstamp's own code.


async def test_a_refusal_with_a_code_is_a_rejection(venue: BitstampMarket, fake: Fake):
  """Nothing rests, so nothing is looked up."""
  fake.private.errors['buy_limit'] = [refusal('400.009')]
  with pytest.raises(OrderRejected, match='made up'):
    await (await spot(venue)).place_order(BUY)
  assert operations(fake) == ['buy_limit']


# A `client_order_id` that exists already.


async def test_a_repeated_client_order_id_is_not_a_rejection(
  venue: BitstampMarket, fake: Fake
):
  """The first order with the ID may be open: the error passes through."""
  error = refusal('400.019')
  fake.private.errors['buy_limit'] = [error]
  with pytest.raises(BadRequest) as raised:
    await (await spot(venue)).place_order(BUY)
  assert type(raised.value) is BadRequest
  assert raised.value.args == error.args
  assert raised.value.__cause__ is error
  assert operations(fake) == ['buy_limit']


# Errors that prove that no order exists.


@pytest.mark.parametrize(
  'error, expected',
  [
    (ClientBadRequest('Invalid request, not sent'), BadRequest),
    (ClientAuthError(403, {}, code='API0005'), AuthError),
    (ClientRateLimited(400, {}, code='400.002'), RateLimited),
    (ClientAuthError(401, '<html>Unauthorized</html>'), AuthError),
    (ClientRateLimited(429, ''), RateLimited),
    (ClientNetworkError('no connection', sent=False), NetworkError),
  ],
)
async def test_an_order_that_cannot_exist_is_not_looked_up(
  venue: BitstampMarket, fake: Fake, error: Exception, expected: type[Exception]
):
  """The error stands, and it is not `OrderRejected`."""
  fake.private.errors['buy_limit'] = [error]
  with pytest.raises(expected) as raised:
    await (await spot(venue)).place_order(BUY)
  assert type(raised.value) is expected
  assert operations(fake) == ['buy_limit']


# An open outcome is looked up once, and the order is never sent again.

OPEN_OUTCOMES: list[tuple[Exception, type[Exception]]] = [
  (ClientApiError(400, '<html>Bad Request</html>'), ApiError),
  (ClientApiError(404, '<html>Not Found</html>'), ApiError),
  (ClientApiError(408, ''), ApiError),
  (ClientApiError(409, ''), ApiError),
  (ClientApiError(502, '<html>Bad Gateway</html>'), ApiError),
  (ClientApiError(400, {}, code='API5005'), ApiError),
  (ClientNetworkError('reply lost', sent=True), NetworkError),
  (ClientNetworkError('unknown', sent=None), NetworkError),
  (ClientValidationError('not JSON'), ValidationError),
  (RuntimeError('unexpected'), RuntimeError),
]
"""What a client raises although the order may exist, and what the caller gets."""


@pytest.mark.parametrize('error, expected', OPEN_OUTCOMES)
async def test_an_order_not_found_raises_the_original_error(
  venue: BitstampMarket,
  fake: Fake,
  caplog: pytest.LogCaptureFixture,
  error: Exception,
  expected: type[Exception],
):
  """One send, one lookup, and the ID in the log."""
  fake.private.errors['buy_limit'] = [error]
  with caplog.at_level(logging.WARNING), pytest.raises(expected) as raised:
    await (await spot(venue)).place_order(BUY)
  assert type(raised.value) is expected
  assert raised.value.args == error.args
  assert operations(fake) == ['buy_limit', 'order_status']
  assert fake.private.requested('order_status') == [{'client_order_id': 'mine'}]
  assert 'mine' in caplog.text


@pytest.mark.parametrize('error, expected', OPEN_OUTCOMES)
async def test_an_order_found_is_returned(
  venue: BitstampMarket, fake: Fake, error: Exception, expected: type[Exception]
):
  """The reply was lost, but the order rests: its ID comes from the lookup."""
  fake.private.lost = [error]
  response = await (await spot(venue)).place_order(BUY)
  assert response.id == '9001'
  assert response.details == fake.private.statuses[0]
  assert operations(fake) == ['buy_limit', 'order_status']


async def test_an_order_without_an_id_is_found_by_the_one_it_was_given(
  venue: BitstampMarket, fake: Fake
):
  """Every order carries a new ID when the caller gives none."""
  fake.private.lost = [ClientNetworkError('reply lost', sent=True)]
  market = await spot(venue)
  order: Order = {**BUY, 'client_order_id': None}
  assert (await market.place_order(order)).id == '9001'
  await market.place_order(order)
  first, second = [r['client_order_id'] for r in fake.private.requested('buy_limit')]
  assert first and second and first != second
  assert fake.private.requested('order_status') == [{'client_order_id': first}]


@pytest.mark.parametrize('error', [ClientNetworkError('down'), RuntimeError('broken')])
async def test_a_failed_lookup_raises_the_error_of_the_order(
  venue: BitstampMarket, fake: Fake, error: Exception
):
  """Not that of the lookup, which is not repeated."""
  fake.private.lost = [ClientApiError(502, 'first')]
  fake.private.errors['order_status'] = [error]
  with pytest.raises(ApiError, match='first'):
    await (await spot(venue)).place_order(BUY)
  assert operations(fake) == ['buy_limit', 'order_status']


@pytest.mark.parametrize('difference', ['older', 'side', 'market'])
async def test_another_order_with_the_same_id_is_not_taken_for_it(
  venue: BitstampMarket, fake: Fake, difference: str
):
  """An order placed before, on the other side or in another market does not count."""
  market = await spot(venue)
  await market.place_order(BUY)
  earlier = fake.private.statuses[0]
  if difference == 'older':
    earlier['datetime'] = datetime.now(timezone.utc) - timedelta(minutes=2)
  elif difference == 'side':
    earlier['type'] = '1'
  else:
    earlier['market'] = 'EUR/USD'
  fake.private.errors['buy_limit'] = [ClientApiError(502, '')]
  with pytest.raises(ApiError):
    await market.place_order(BUY)


async def test_sdk_retries_do_not_send_an_order_found_again(
  venue: BitstampMarket, fake: Fake
):
  """The call succeeds, so a retrying context has nothing to repeat."""
  fake.private.lost = [ClientNetworkError('reply lost', sent=True)]
  market = await spot(venue)
  with Context().retried(max_retries=3, base_delay=0).use():
    assert (await market.place_order(BUY)).id == '9001'
  assert operations(fake) == ['buy_limit', 'order_status']


async def test_sdk_retries_do_not_repeat_the_request_nor_its_lookup(
  venue: BitstampMarket, fake: Fake
):
  """Below the market's own method, which a retrying context does call again."""
  fake.private.errors['buy_limit'] = [ClientNetworkError('reply lost', sent=True)]
  fake.private.errors['order_status'] = [ClientNetworkError('down', sent=False)]
  with (
    Context().retried(max_retries=3, base_delay=0).use(),
    pytest.raises(NetworkError, match='reply lost'),
  ):
    await orders.place_order(venue.shared, SPOT, BUY)
  assert operations(fake) == ['buy_limit', 'order_status']


# Settings.


async def test_settings_are_refused_before_any_request(
  venue: BitstampMarket, fake: Fake
):
  """Bitstamp has none, and an unknown one is not ignored. Nothing is sent."""
  market = await spot(venue)
  settings = cast(Settings, {'bitstamp': {'reduce_only': False}})
  with pytest.raises(ValueError, match='no order settings'):
    await market.place_order(BUY, settings=settings)
  with pytest.raises(ValueError, match='no order settings'):
    await market.replace_order('9001', BUY, settings=settings)
  assert operations(fake) == []


async def test_settings_never_stop_a_cancel(venue: BitstampMarket, fake: Fake):
  """No order is left resting for them. Empty ones place an order too."""
  market = await spot(venue)
  settings = cast(Settings, {'bitstamp': {'reduce_only': False}})
  empty = cast(Settings, {'bitstamp': {}})
  placed = await market.place_order(BUY, settings=empty)
  await market.cancel_order(placed.id, settings=settings)
  await market.cancel_open_orders(settings=settings)
  assert operations(fake) == ['buy_limit', 'cancel_order', 'cancel_market_orders']


async def test_the_spot_class_refuses_a_perpetual(venue: BitstampMarket, fake: Fake):
  """Also when built directly, without the exchange's own check."""
  market = BitstampSpotMarket(shared=venue.shared, name='BTC/USD-PERP')
  calls: list[Callable[[], Awaitable[object]]] = [
    lambda: market.place_order(BUY),
    lambda: market.replace_order('9001', BUY),
    lambda: market.query_order('9001'),
    market.open_orders,
    market.cancel_open_orders,
    market.fees,
    market.balances,
  ]
  for call in calls:
    with pytest.raises(ValueError, match='Unknown Bitstamp spot market'):
      await call()
  assert operations(fake) == []


# What is sent: size, price and type.


@pytest.mark.parametrize(
  'change',
  [
    {'qty': 0},
    {'qty': 'NaN'},
    {'qty': 'Infinity'},
    {'qty': '0.0100000001'},
    {'price': 0},
    {'price': -1},
    {'price': '10000.123456'},
    {'price': 'NaN'},
    {'price': 'Infinity', 'type': 'MARKET'},
    {'price': '0.001', 'type': 'MARKET'},  # Rounds down to 0.
  ],
)
async def test_a_bad_size_or_price_is_refused_before_any_request(
  venue: BitstampMarket, fake: Fake, change: dict[str, object]
):
  """Nothing is sent, and nothing cancelled when replacing."""
  market = await spot(venue)
  order = cast(Order, {**BUY, **change})
  with pytest.raises(ValueError, match='Invalid order'):
    await market.place_order(order)
  with pytest.raises(ValueError, match='Invalid order'):
    await market.replace_order('9001', order)
  assert operations(fake) == []


async def test_the_sign_of_the_size_is_the_side(venue: BitstampMarket, fake: Fake):
  """Nothing else is sent."""
  market = await spot(venue)
  bought = await market.place_order(BUY)
  await market.place_order({**BUY, 'qty': Decimal('-0.02')})
  assert (bought.id, bought.filled_qty) == ('9001', None)
  sent: dict[str, object] = {
    'market_symbol': 'btcusd',
    'price': Decimal(10000),
    'client_order_id': 'mine',
  }
  assert fake.private.requests == [
    ('buy_limit', {**sent, 'amount': Decimal('0.01')}),
    ('sell_limit', {**sent, 'amount': Decimal('0.02')}),
  ]


async def test_post_only_is_maker_or_cancel(venue: BitstampMarket, fake: Fake):
  """Its price is sent as given."""
  market = await spot(venue)
  await market.place_order({**BUY, 'type': 'POST_ONLY', 'price': '10000.12'})
  (sent,) = fake.private.requested('buy_limit')
  assert sent['moc_order'] is True and 'ioc_order' not in sent
  assert sent['price'] == Decimal('10000.12')


@pytest.mark.parametrize('qty, price', [('0.01', '10000.12'), ('-0.01', '10000.13')])
async def test_market_is_immediate_and_rounded_in_the_callers_favour(
  venue: BitstampMarket, fake: Fake, qty: str, price: str
):
  """A buy never pays more than `price` and a sell never accepts less."""
  market = await spot(venue)
  await market.place_order({**MARKET_BUY, 'qty': qty, 'price': '10000.125'})
  sent = fake.private.requests[-1][1]
  assert sent['ioc_order'] is True and 'moc_order' not in sent
  assert sent['price'] == Decimal(price)


async def test_market_uses_the_tick_that_bitstamp_lists(
  venue: BitstampMarket, fake: Fake
):
  """The decimals of the price are only used without one."""
  for row in fake.market.market_rows:
    row['tick_size'] = Decimal('0.5')
  await (await spot(venue)).place_order({**MARKET_BUY, 'price': '10000.99'})
  assert fake.private.requested('buy_limit')[0]['price'] == Decimal('10000.5')


# A fill is reported only when it adds up.


@pytest.mark.parametrize('executes', ['0.01', '0.004', '0'])
async def test_confirm_reports_the_total_fill(
  venue: BitstampMarket, fake: Fake, executes: str
):
  """In full, in part or none, once the order is final."""
  fake.private.executes = Decimal(executes)
  market = await spot(venue)
  response = await market.place_order(MARKET_BUY, confirm=timedelta(seconds=1))
  assert (response.id, response.filled_qty) == ('9001', Decimal(executes))


async def test_confirm_reports_the_fill_of_an_order_that_was_looked_up(
  venue: BitstampMarket, fake: Fake
):
  """The fill is read by the ID found."""
  fake.private.executes = Decimal('0.01')
  fake.private.lost = [ClientApiError(502, '')]
  market = await spot(venue)
  response = await market.place_order(MARKET_BUY, confirm=timedelta(seconds=1))
  assert response.filled_qty == Decimal('0.01')
  assert fake.private.requested('order_status') == [
    {'client_order_id': 'mine'},
    {'id': '9001'},
  ]


async def test_confirm_reports_no_fill_that_does_not_add_up(
  venue: BitstampMarket, fake: Fake
):
  """Executions missing from a final order leave the fill unknown."""
  fake.private.executes = Decimal('0.004')
  market = await spot(venue)
  placing = asyncio.create_task(
    market.place_order(MARKET_BUY, confirm=timedelta(milliseconds=150))
  )
  while not fake.private.statuses:
    await asyncio.sleep(0)
  fake.private.statuses[0]['amount_remaining'] = Decimal(0)
  response = await placing
  assert (response.id, response.filled_qty) == ('9001', None)


async def test_confirm_reports_no_fill_of_an_order_still_open(
  venue: BitstampMarket, fake: Fake
):
  """It may fill later."""
  fake.private.executes = Decimal('0.004')
  market = await spot(venue)
  response = await market.place_order(BUY, confirm=timedelta(milliseconds=150))
  assert (response.id, response.filled_qty) == ('9001', None)


# Replacing.


async def test_replace_cancels_and_then_places(venue: BitstampMarket, fake: Fake):
  """The new order has its own ID and price."""
  market = await spot(venue)
  await market.place_order(BUY)
  fake.private.requests.clear()
  new: Order = {**BUY, 'price': Decimal(11000), 'client_order_id': 'new'}
  response = await market.replace_order('9001', new)
  assert response.id == '9002'
  assert operations(fake) == ['cancel_order', 'buy_limit']
  assert fake.private.requested('cancel_order') == [{'id': '9001'}]
  (sent,) = fake.private.requested('buy_limit')
  assert (sent['price'], sent['client_order_id']) == (Decimal(11000), 'new')


async def test_replace_places_nothing_while_the_cancel_is_pending(
  venue: BitstampMarket, fake: Fake
):
  """Both orders could rest."""
  market = await spot(venue)
  await market.place_order(BUY)
  fake.private.cancel_status = 'Cancel pending'
  with pytest.raises(ApiError, match='Cancel pending'):
    await market.replace_order('9001', BUY)
  assert operations(fake) == ['buy_limit', 'cancel_order']


async def test_replace_places_nothing_when_the_cancel_fails(
  venue: BitstampMarket, fake: Fake
):
  """The old order may still rest."""
  fake.private.errors['cancel_order'] = [ClientNetworkError('lost', sent=True)]
  with pytest.raises(NetworkError):
    await (await spot(venue)).replace_order('9001', BUY)
  assert operations(fake) == ['cancel_order']


async def test_replace_places_the_order_when_the_old_one_is_gone(
  venue: BitstampMarket, fake: Fake
):
  """As the SDK's default does."""
  response = await (await spot(venue)).replace_order('8000', BUY)
  assert response.id == '9001'
  assert operations(fake) == ['cancel_order', 'buy_limit']


# Orders that do not exist.

UNKNOWN: list[Exception] = [
  not_found(),
  ClientApiError(404, {'status': 'error', 'reason': 'Order not found'}),
]


@pytest.mark.parametrize('error', UNKNOWN)
async def test_an_unknown_order_is_none_and_not_cancelled(
  venue: BitstampMarket, fake: Fake, error: Exception
):
  """By the code, or by the text of a reply without one."""
  market = await spot(venue)
  fake.private.errors['order_status'] = [error]
  assert await market.query_order('1') is None
  fake.private.errors['cancel_order'] = [error]
  with pytest.raises(OrderNotFound):
    await market.cancel_order('1')


async def test_other_errors_do_not_mean_that_an_order_is_unknown(
  venue: BitstampMarket, fake: Fake
):
  """A page of a proxy says nothing about the order."""
  market = await spot(venue)
  fake.private.errors['order_status'] = [ClientApiError(404, '<html>Not Found</html>')]
  with pytest.raises(ApiError):
    await market.query_order('1')
  fake.private.errors['cancel_order'] = [ClientApiError(502, '')]
  with pytest.raises(ApiError) as raised:
    await market.cancel_order('1')
  assert not isinstance(raised.value, OrderNotFound)


# Cancelling and reading.


async def test_cancel_returns_bitstamps_answer(venue: BitstampMarket, fake: Fake):
  """A pending cancel is an answer, not an error."""
  market = await spot(venue)
  await market.place_order(BUY)
  fake.private.cancel_status = 'Cancel pending'
  assert (await market.cancel_order('9001'))['status'] == 'Cancel pending'
  fake.private.cancel_status = 'Canceled'
  assert (await market.cancel_order('9001'))['status'] == 'Canceled'


async def test_cancel_open_orders_cancels_one_market(venue: BitstampMarket, fake: Fake):
  """In one request. Orders left open raise."""
  market = await spot(venue)
  await market.place_order(BUY)
  await (await venue.market('spot:EUR/USD')).place_order({**BUY, 'qty': 1, 'price': 1})
  await market.cancel_open_orders()
  assert [row['status'] for row in fake.private.statuses] == ['Canceled', 'Open']
  assert fake.private.requested('cancel_market_orders') == [{'market_symbol': 'btcusd'}]
  fake.private.cancels_all = False
  with pytest.raises(ApiError, match='left orders open'):
    await market.cancel_open_orders()


async def test_open_orders_have_signed_sizes(venue: BitstampMarket, fake: Fake):
  """`amount` is what is left. A price that is missing reads as zero."""
  fake.private.open = [
    open_order(id='1', left=Decimal('0.004')),
    open_order(id='2', side='1', price=None),
    open_order(id='3', market='EUR/USD'),
  ]
  bought, sold = await (await spot(venue)).open_orders()
  assert (bought.id, bought.price, bought.active) == ('1', Decimal(10000), True)
  assert (bought.qty, bought.filled_qty) == (Decimal('0.01'), Decimal('0.006'))
  assert (sold.id, sold.price) == ('2', 0)
  assert (sold.qty, sold.filled_qty) == (Decimal('-0.01'), 0)


async def test_query_of_an_open_order(venue: BitstampMarket, fake: Fake):
  """The fill comes from the executions, not from the list, which can be late."""
  fake.private.executes = Decimal('0.004')
  market = await spot(venue)
  placed = await market.place_order({**BUY, 'qty': Decimal('-0.01')})
  fake.private.open = [open_order(id=placed.id, side='1')]
  state = await market.query_order(placed.id)
  assert state is not None and state.active
  assert (state.price, state.qty) == (Decimal(10000), Decimal('-0.01'))
  assert state.filled_qty == Decimal('-0.004')
  assert 'account_order_data' not in operations(fake)


async def test_query_of_a_closed_order(venue: BitstampMarket, fake: Fake):
  """Its price is that of the `order_created` event, not of an execution."""
  fake.private.executes = Decimal('0.01')
  market = await spot(venue)
  placed = await market.place_order(BUY)
  fake.private.events = [
    order_event(event='order_deleted', price=Decimal(9990)),
    order_event(id='9002', price=Decimal(1)),
    order_event(price=Decimal(10000)),
  ]
  state = await market.query_order(placed.id)
  assert state is not None and not state.active
  assert (state.price, state.qty) == (Decimal(10000), Decimal('0.01'))
  assert state.filled_qty == Decimal('0.01')


@pytest.mark.parametrize(
  'id, price, qty, filled_qty',
  [
    ('1234567890123459', '47281.64', '0.00021996', '0'),
    ('1234567890123454', '49868.10', '0.00021997', '0.00021997'),
    ('1234567890123452', '49669.03', '-0.00021997', '-0.00021997'),
  ],
)
async def test_query_of_the_orders_of_a_real_account(
  venue: BitstampMarket, fake: Fake, id: str, price: str, qty: str, filled_qty: str
):
  """The price is the one asked for: both filled orders executed at a better one, which
  is the price of their last event."""
  fake.private.statuses = recorded('order_statuses', list[OrderStatus])
  fake.private.events = recorded('order_events', list[OrderEvent])
  state = await (await spot(venue)).query_order(id)
  assert state is not None and not state.active
  assert (state.price, state.qty) == (Decimal(price), Decimal(qty))
  assert state.filled_qty == Decimal(filled_qty)


async def test_query_of_an_order_that_just_ended_has_no_price_yet(
  venue: BitstampMarket, fake: Fake
):
  """As on a real account in the second an order was placed. Its fill is known."""
  fake.private.executes = Decimal('0.01')
  market = await spot(venue)
  placed = await market.place_order(MARKET_BUY, confirm=timedelta(seconds=1))
  assert placed.filled_qty == Decimal('0.01')
  with pytest.raises(MissingData, match='does not report the price'):
    await market.query_order(placed.id)


async def test_query_of_a_resting_order_just_placed_has_no_price_yet(
  venue: BitstampMarket, fake: Fake
):
  """Neither the open orders nor the order events have it yet."""
  market = await spot(venue)
  placed = await market.place_order({**BUY, 'type': 'POST_ONLY'})
  assert fake.private.statuses[0]['status'] == 'Open'
  with pytest.raises(MissingData, match='does not report the price'):
    await market.query_order(placed.id)


async def test_query_of_an_order_of_another_market(venue: BitstampMarket):
  """It is `None`."""
  placed = await (await spot(venue)).place_order(BUY)
  assert await (await venue.market('spot:EUR/USD')).query_order(placed.id) is None


@pytest.mark.parametrize('subtype', [None, 1, 2, 7])
async def test_query_without_the_price_raises(
  venue: BitstampMarket, fake: Fake, subtype: int | None
):
  """Neither list has the order, or only as one of Bitstamp's own market orders."""
  market = await spot(venue)
  placed = await market.place_order(BUY)
  if subtype is not None:
    fake.private.events = [order_event(subtype=subtype)]
  with pytest.raises(MissingData) as raised:
    await market.query_order(placed.id)
  assert raised.value.field == 'price'


async def test_query_raises_when_the_executions_do_not_add_up(
  venue: BitstampMarket, fake: Fake
):
  """A cancelled order that says that nothing remains, without its executions."""
  market = await spot(venue)
  placed = await market.place_order(BUY)
  fake.private.events = [order_event()]
  fake.private.statuses[0].update(status='Canceled', amount_remaining=Decimal(0))
  with pytest.raises(MissingData) as raised:
    await market.query_order(placed.id)
  assert raised.value.field == 'filled_qty'


# Cancelled callers and executions.


@pytest.mark.parametrize('looking_up', [False, True])
async def test_a_cancelled_caller_is_told_the_order_id(
  venue: BitstampMarket,
  fake: Fake,
  monkeypatch: pytest.MonkeyPatch,
  caplog: pytest.LogCaptureFixture,
  looking_up: bool,
):
  """Cancelled while sending or while looking up, it logs the ID and asks no more."""
  market = await spot(venue)
  order: Order = {'type': 'LIMIT', 'qty': BUY['qty'], 'price': BUY['price']}
  hung: list[object] = []

  async def hang(*args: object, **kwargs: object):
    hung.append((args, kwargs))
    await asyncio.Event().wait()

  if looking_up:
    fake.private.lost = [ClientNetworkError('lost')]
  monkeypatch.setattr(fake.orders, 'order_status' if looking_up else 'buy_limit', hang)
  with pytest.raises(asyncio.TimeoutError):
    await asyncio.wait_for(market.place_order(order), 0.05)
  assert len(hung) == 1
  [message] = [record.getMessage() for record in caplog.records]
  sent = message.split()[2]
  assert len(sent) == 32 and sent in repr((hung, fake.private.requests))


@pytest.mark.parametrize('order', [BUY, {**BUY, 'qty': Decimal('-0.01')}])
async def test_query_of_a_filled_order_on_either_side(
  venue: BitstampMarket, fake: Fake, order: Order
):
  """The size and the fill have the sign of the side."""
  fake.private.executes = Decimal('0.01')
  market = await spot(venue)
  placed = await market.place_order(order)
  fake.private.events = [order_event(side=0 if order is BUY else 1)]
  state = await market.query_order(placed.id)
  assert state is not None
  assert state.qty == state.filled_qty == order['qty']
  assert fake.private.requested('account_order_data') == [
    {'market': 'BTC/USD', 'order_source': 'orderbook'}
  ]


MARKET_ROW = cast(MarketInfo, {'base_currency': 'BTC'})


@pytest.mark.parametrize(
  'index, base, amount',
  [(0, 'BTC', '0'), (1, 'BTC', '0'), (2, 'BTC', '0.00021997'), (4, 'USDC', '25')],
)
def test_executions_of_a_real_account(index: int, base: str, amount: str):
  """The amounts are under the names of the currencies, in lower case."""
  status = recorded('order_statuses', list[OrderStatus])[index]
  row = cast(MarketInfo, {'base_currency': base})
  assert orders.executed(row, status) == Decimal(amount)


def test_only_trades_count_as_executions():
  """Other transactions do not, and amounts count without their sign."""
  rows: list[object] = [{'type': 2, 'btc': '-0.01'}, {'type': 0, 'btc': 5}]
  status: dict[str, object] = {'id': 1, 'transactions': rows}
  assert orders.executed(MARKET_ROW, cast(OrderStatus, status)) == Decimal('0.01')


@pytest.mark.parametrize('rest', [{}, {'transactions': [{'type': 2}]}])
def test_missing_executions_raise(rest: dict[str, object]):
  """They are not read as no fill."""
  with pytest.raises(ValidationError):
    orders.executed(MARKET_ROW, cast(OrderStatus, {'id': 1, **rest}))


async def test_an_expired_order_is_not_active(venue: BitstampMarket, fake: Fake):
  """It can no longer fill."""
  market = await spot(venue)
  placed = await market.place_order(BUY)
  fake.private.statuses[-1]['status'] = 'Expired'
  fake.private.events = [order_event()]
  state = await market.query_order(placed.id)
  assert state is not None and not state.active


async def test_a_caller_cancelled_while_confirming_is_told_the_order_id(
  venue: BitstampMarket,
  fake: Fake,
  monkeypatch: pytest.MonkeyPatch,
  caplog: pytest.LogCaptureFixture,
):
  """The order is placed, but its response never arrives."""
  market = await spot(venue)

  async def hang(*args: object, **kwargs: object):
    await asyncio.Event().wait()

  monkeypatch.setattr(fake.orders, 'order_status', hang)
  with pytest.raises(asyncio.TimeoutError):
    await asyncio.wait_for(market.place_order(BUY, confirm=timedelta(seconds=5)), 0.05)
  assert operations(fake) == ['buy_limit']
  assert ['mine' in record.getMessage() for record in caplog.records] == [True]


async def test_random_client_order_ids_differ(venue: BitstampMarket):
  """Callers can generate the ID themselves, and so always know it."""
  market = await spot(venue)
  first, second = market.random_client_order_id(), market.random_client_order_id()
  assert first is not None and len(first) == 32 and first != second
