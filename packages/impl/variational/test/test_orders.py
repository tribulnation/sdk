"""Orders, against a scripted client. The replies follow the docs: none has run on
Variational yet."""

from datetime import timedelta
import asyncio

import pytest
from typing_extensions import Any
from typed_variational import ApiError as ClientApiError
from typed_variational import BadRequest as ClientBadRequest
from typed_variational import NetworkError as ClientNetworkError
from typed_variational import RateLimited as ClientRateLimited
from tribulnation.sdk.core import (
  ApiError,
  BadRequest,
  Context,
  NetworkError,
  OrderNotFound,
  OrderRejected,
  RateLimited,
)
from tribulnation.sdk.market import Order
from tribulnation.variational import VariationalMarket, core
from tribulnation.variational.market import orders
from tribulnation.variational.market.markets import VariationalPerpMarket

BUY: Order = {'type': 'MARKET', 'qty': '2', 'price': '100', 'client_order_id': 'bot:1'}


def refused(code: str) -> ClientBadRequest:
  """A refusal by Variational."""
  return ClientBadRequest(409, {'error_code': code}, code=code)


class Orders:
  """Stands in for the client's `orders`: each call takes its next answer, and the last
  one repeats. A string is the status of the order, `None` an empty list; an exception is
  raised."""

  def __init__(self, *, place: Any, read: Any = ('open',), cancel: Any = ('canceled',)):
    """Script the answers of each call."""
    self.answers = {'place': [place], 'read': list(read), 'cancel': list(cancel)}
    self.calls: list[str] = []
    self.request: Any = None

  def answer(self, call: str) -> Any:
    """The next answer of one call."""
    self.calls.append(call)
    left = self.answers[call]
    status = left.pop(0) if len(left) > 1 else left[0]
    if isinstance(status, Exception):
      raise status
    return {
      'order_id': 'uuid',
      'symbol': 'BTC-PERP',
      'type': 'limit',
      'status': status,
      'side': 'buy',
      'size': 2,
    }

  async def place(self, request: Any) -> Any:
    """Accept an order."""
    self.request = request
    row = self.answer('place')
    return {'placed': [row] if row['status'] else []}

  async def get(self, order_id: str) -> Any:
    """Read by id."""
    return self.answer('read')

  async def list(self, *, client_order_id: str) -> Any:
    """Read by client id."""
    row = self.answer('read')
    return {'results': [row] if row['status'] else []}

  async def cancel(self, request: Any) -> Any:
    """Cancel."""
    return self.answer('cancel')


@pytest.fixture(autouse=True)
def no_pause(monkeypatch: pytest.MonkeyPatch):
  """Do not wait between requests."""
  monkeypatch.setattr(orders, 'PAUSE', 0.001)


def market(script: Orders) -> VariationalPerpMarket:
  """A market whose orders go to `script`."""
  venue = VariationalMarket.new('33' * 32)
  vars(venue.shared.client)['orders'] = script
  return VariationalPerpMarket(shared=venue.shared, symbol='BTC-PERP')


@pytest.mark.asyncio
async def test_market_fills_at_once():
  """The fill is final, and nothing is cancelled. The price goes as a limit."""
  script = Orders(place='queued', read=['filled'])
  placed = await market(script).place_order(BUY)
  assert (placed.id, placed.filled_qty) == ('uuid', 2)
  assert script.calls == ['place', 'read']
  assert (script.request['type'], script.request['price']) == ('limit', 100)
  assert script.request['trigger_by'] == 'quote'


@pytest.mark.asyncio
async def test_market_waits_then_is_cancelled():
  """It gets its reads, then goes, unfilled."""
  script = Orders(place='open')
  assert (await market(script).place_order(BUY)).filled_qty == 0
  assert script.calls == ['place', 'read', 'read', 'cancel']


@pytest.mark.parametrize('code', ['order_filled', 'order_queued'])
@pytest.mark.asyncio
async def test_market_fill_beats_the_cancel(code: str):
  """It counts as the fill it is, also when it was still executing."""
  reads = ['open', 'open', 'queued', 'filled']
  script = Orders(place='open', read=reads, cancel=[refused(code)])
  assert (await market(script).place_order(BUY)).filled_qty == 2


@pytest.mark.parametrize(
  ('reads', 'cancel'),
  [(['open'], ClientApiError(504, 'timeout')), (['queued'], refused('order_queued'))],
)
@pytest.mark.asyncio
async def test_market_of_unknown_end(reads: Any, cancel: Exception):
  """No answer to the cancel, or no end after it: an `ApiError` with the order id."""
  script = Orders(place='open', read=reads, cancel=[cancel])
  with pytest.raises(ApiError, match='uuid') as raised:
    await market(script).place_order(BUY)
  assert not isinstance(raised.value, OrderRejected)


@pytest.mark.asyncio
async def test_market_with_an_unknown_placement():
  """The order is cancelled by its client id."""
  script = Orders(place=ClientApiError(504, 'timeout'))
  assert (await market(script).place_order(BUY)).filled_qty == 0
  assert script.calls == ['place', 'cancel']


@pytest.mark.asyncio
async def test_market_task_cancelled_midway(monkeypatch: pytest.MonkeyPatch):
  """The order is cancelled on the venue before the task ends."""
  monkeypatch.setattr(orders, 'PAUSE', 0.05)
  script = Orders(place='open')
  task = asyncio.create_task(market(script).place_order(BUY))
  while not script.calls:
    await asyncio.sleep(0.001)
  task.cancel()
  with pytest.raises(asyncio.CancelledError):
    await task
  assert script.calls[-1] == 'cancel'


@pytest.mark.parametrize('kind', ['MARKET', 'LIMIT'])
@pytest.mark.asyncio
async def test_refused(kind: Any):
  """The venue's refusal is an `OrderRejected`, and nothing is cancelled."""
  script = Orders(place=refused('below_min_notional'))
  with pytest.raises(OrderRejected):
    await market(script).place_order({**BUY, 'type': kind})
  assert script.calls == ['place']


@pytest.mark.asyncio
async def test_reduce_only_is_sent_or_raises():
  """It reaches the venue, and a misspelled setting sends nothing."""
  script = Orders(place='open')
  limit: Order = {**BUY, 'type': 'LIMIT'}
  await market(script).place_order(
    limit, settings={'variational': {'reduce_only': True}}
  )
  assert script.request['reduce_only'] is True
  wrong: Any = {'variational': {'reduceOnly': True}}
  with pytest.raises(ValueError):
    await market(script).place_order(limit, settings=wrong)
  assert script.calls == ['place']


@pytest.mark.asyncio
async def test_cancel_too_late():
  """An order that is over is `OrderNotFound`; one being executed is not."""
  for code, error in (('order_filled', OrderNotFound), ('order_queued', BadRequest)):
    with pytest.raises(error):
      await market(Orders(place='open', cancel=[refused(code)])).cancel_order('uuid')


@pytest.mark.asyncio
async def test_query_order():
  """Its fill is all or nothing; an unknown id is `None`, a new status still active."""
  states = [
    await market(Orders(place='open', read=[status])).query_order('uuid')
    for status in ('filled', 'canceled', 'paused', refused('order_not_found'))
  ]
  assert [s and (s.qty, s.filled_qty, s.active) for s in states] == [
    (2, 2, False),
    (2, 0, False),
    (2, 0, True),
    None,
  ]


@pytest.mark.asyncio
async def test_replace_checks_before_it_cancels():
  """An order the venue cannot take leaves the resting one alone."""
  script = Orders(place='open')
  with pytest.raises(NotImplementedError):
    await market(script).replace_order('uuid', {**BUY, 'type': 'POST_ONLY'})
  assert script.calls == []


@pytest.mark.asyncio
async def test_market_no_longer_listed():
  """An empty list says nothing of the order: it may still rest, and both ids are given."""
  script = Orders(
    place='open', read=['open', 'open', None], cancel=[refused('order_filled')]
  )
  with pytest.raises(ApiError, match=r'uuid \(client id bot:1\) may still rest'):
    await market(script).place_order(BUY)


def limited(ms: int | None) -> ClientRateLimited:
  """A 429 that asks for a wait."""
  return ClientRateLimited(429, {'error_code': 'rate_limited', 'retry_after_ms': ms})


class Clock:
  """A clock that only sleeping moves."""

  def __init__(self, monkeypatch: pytest.MonkeyPatch):
    """Replace the real one."""
    self.now = 0.0
    self.waits: list[float] = []
    self.real_sleep = asyncio.sleep
    monkeypatch.setattr(orders, 'PAUSE', 1.0)
    monkeypatch.setattr(core, 'monotonic', lambda: self.now)
    monkeypatch.setattr(orders, 'monotonic', lambda: self.now)
    monkeypatch.setattr(asyncio, 'sleep', self.sleep)

  async def sleep(self, seconds: float):
    """Pass the time at once."""
    self.waits.append(seconds)
    self.now += seconds
    await self.real_sleep(0)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
  """Time that passes at once."""
  return Clock(monkeypatch)


@pytest.mark.asyncio
async def test_market_waits_as_long_as_a_429_asks(clock: Clock):
  """The cancel comes next, and gets through; without a time, after a whole minute."""
  script = Orders(
    place='open', read=[limited(7000)], cancel=[limited(None), 'canceled']
  )
  assert (await market(script).place_order(BUY)).filled_qty == 0
  assert script.calls == ['place', 'read', 'cancel', 'cancel']
  assert clock.now == 1 + 7 + 60


@pytest.mark.parametrize('code', ['overloaded', 'service_unavailable'])
@pytest.mark.asyncio
async def test_market_cancel_waits_for_the_api(clock: Clock, code: str):
  """The cancel sits out the wait of an API that is down, then gets through."""
  down = ClientApiError(503, {'retry_after_ms': 9000}, code=code)
  script = Orders(place='open', cancel=[down, 'canceled'])
  assert (await market(script).place_order(BUY)).filled_qty == 0
  assert script.calls == ['place', 'read', 'read', 'cancel', 'cancel']
  assert clock.now == 2 + 9


@pytest.mark.asyncio
async def test_a_429_closes_the_whole_account(clock: Clock):
  """Another request is not sent until the wait is over."""
  sdk = market(Orders(place='open', read=[limited(7000), 'open']))
  with pytest.raises(RateLimited):
    await sdk.query_order('uuid')
  with pytest.raises(RateLimited, match='Not sent'):
    await sdk.query_order('uuid')
  await clock.sleep(7)
  assert await sdk.query_order('uuid') is not None


@pytest.mark.asyncio
async def test_market_when_banned(clock: Clock):
  """A long wait is not sat out: the order may still rest."""
  script = Orders(place='open', read=[limited(3_600_000)])
  with pytest.raises(ApiError, match='uuid .* may still rest'):
    await market(script).place_order(BUY)
  assert script.calls == ['place', 'read']


@pytest.mark.asyncio
async def test_market_sends_ten_requests_at_most():
  """At 5 weight each, that is 50 of the 60 a minute (ADR 0090)."""
  gone = ClientApiError(504, 'timeout')
  script = Orders(place='open', read=['queued'], cancel=[gone, gone, 'queued'])
  with pytest.raises(ApiError):
    await market(script).place_order(BUY)
  assert len(script.calls) == 10


@pytest.mark.parametrize('kind', ['MARKET', 'LIMIT'])
@pytest.mark.asyncio
async def test_retries_do_not_place_twice(kind: Any):
  """Within `Context.retried`, an unknown placement is still sent once, and named."""
  gone = ClientNetworkError('timeout')
  script = Orders(place=gone, cancel=[gone])
  sdk = market(script)
  with Context().retried(NetworkError, max_retries=3, base_delay=0.001).use():
    with pytest.raises(ApiError, match='bot:1 .*may'):
      await sdk.place_order({**BUY, 'type': kind})
  assert script.calls.count('place') == 1


@pytest.mark.asyncio
async def test_placement_without_an_order():
  """An empty reply says nothing of the order: it is cancelled by its client id."""
  script = Orders(place=None)
  assert (await market(script).place_order(BUY)).filled_qty == 0
  assert script.calls == ['place', 'cancel']


@pytest.mark.asyncio
async def test_not_placed_is_a_rejection():
  """These codes of a 503 say the order was not placed."""
  exc = ClientApiError(503, {}, code='quote_unavailable')
  script = Orders(place=exc)
  with pytest.raises(OrderRejected):
    await market(script).place_order(BUY)
  assert script.calls == ['place']


@pytest.mark.asyncio
async def test_market_cancelled_twice(
  monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
  """The order still comes first, and its fill is logged."""
  monkeypatch.setattr(orders, 'PAUSE', 0.05)
  script = Orders(place='open', read=['filled'])
  task = asyncio.create_task(market(script).place_order(BUY))
  while not script.calls:
    await asyncio.sleep(0.001)
  for _ in range(2):
    task.cancel()
    await asyncio.sleep(0.001)
  assert not task.done()
  with pytest.raises(asyncio.CancelledError):
    await task
  assert script.calls == ['place', 'read']
  assert 'ended filled, filled 2' in caplog.text


@pytest.mark.parametrize(
  ('read', 'cancel', 'calls'),
  [
    ('open', ['canceled'], ['place', 'cancel']),
    (limited(100), ['canceled'], ['place', 'read', 'cancel']),
    (
      limited(0),
      [ClientApiError(504, 'timeout'), 'canceled'],
      ['place', 'read', 'cancel', 'cancel'],
    ),
  ],
  ids=['before a read', 'waiting out a 429', 'between two cancels'],
)
def test_market_when_the_loop_shuts_down(
  monkeypatch: pytest.MonkeyPatch, read: Any, cancel: Any, calls: list[str]
):
  """The order is cancelled on the venue before the program ends."""
  monkeypatch.setattr(orders, 'PAUSE', 0.05)
  script = Orders(place='open', read=[read], cancel=cancel)

  async def main():
    """End with an order under way, one call before the last."""
    task = asyncio.create_task(market(script).place_order(BUY))
    while len(script.calls) < len(calls) - 1:
      await asyncio.sleep(0.001)
    assert not task.done()

  asyncio.run(main())
  assert script.calls == calls


@pytest.mark.parametrize(
  'bad', [limited(0), limited(5000), ClientApiError(500, 'down')]
)
@pytest.mark.asyncio
async def test_limit_confirm(clock: Clock, bad: Exception):
  """It is read ever less often, also when reads fail, until it is over."""
  script = Orders(place='open', read=['open', bad, bad, bad, 'filled'])
  limit: Order = {**BUY, 'type': 'LIMIT'}
  placed = await market(script).place_order(limit, confirm=timedelta(minutes=1))
  assert placed.filled_qty == 2
  assert script.calls == ['place', *['read'] * 5]
  assert clock.now >= 1 + 2 + 4 + 8


@pytest.mark.asyncio
async def test_limit_confirm_with_nothing_to_wait_for(caplog: pytest.LogCaptureFixture):
  """An order already over is not read; one that just waits is not logged as a failure."""
  limit: Order = {**BUY, 'type': 'LIMIT'}
  script = Orders(place='filled')
  placed = await market(script).place_order(limit, confirm=timedelta(minutes=1))
  assert (placed.filled_qty, script.calls) == (2, ['place'])
  placed = await market(Orders(place='open')).place_order(
    limit, confirm=timedelta(milliseconds=20)
  )
  assert placed.filled_qty is None
  assert not caplog.records


@pytest.mark.asyncio
async def test_a_refusal_about_one_market_closes_nothing():
  """Its wait is not the account's."""
  busy = ClientApiError(503, {'retry_after_ms': 120_000}, code='quote_unavailable')
  sdk = market(Orders(place=busy))
  with pytest.raises(OrderRejected):
    await sdk.place_order(BUY)
  assert await sdk.query_order('uuid') is not None


@pytest.mark.asyncio
async def test_a_refusal_by_an_api_that_is_down_closes_the_account(clock: Clock):
  """The order was not placed, and the next one is not sent until the wait is over."""
  down = ClientApiError(503, {'retry_after_ms': 30_000}, code='service_unavailable')
  script = Orders(place=down)
  sdk = market(script)
  with pytest.raises(OrderRejected):
    await sdk.place_order(BUY)
  with pytest.raises(RateLimited, match='Not sent'):
    await sdk.place_order(BUY)
  assert script.calls == ['place']


@pytest.mark.asyncio
async def test_limit_always_has_a_client_order_id():
  """So an unknown outcome can be looked up."""
  script = Orders(place='open')
  await market(script).place_order({'type': 'LIMIT', 'qty': '-2', 'price': '100'})
  assert script.request['client_order_id']
  assert (script.request['side'], script.request['size']) == ('sell', 2)
