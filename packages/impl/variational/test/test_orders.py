"""Orders, against a scripted client. The replies follow the docs: none has run on
Variational yet."""

import asyncio

import pytest
from typing_extensions import Any
from typed_variational import ApiError as ClientApiError
from typed_variational import BadRequest as ClientBadRequest
from typed_variational import RateLimited as ClientRateLimited
from tribulnation.sdk.core import ApiError, BadRequest, OrderNotFound, OrderRejected
from tribulnation.sdk.market import Order
from tribulnation.variational import VariationalMarket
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
    return {'placed': [self.answer('place')]}

  async def get(self, order_id: str) -> Any:
    """Read by id."""
    return self.answer('read')

  async def list(self, *, client_order_id: str) -> Any:
    """Read by client id."""
    row = self.answer('read')
    return {'results': [] if row['status'] is None else [row]}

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


def limited(ms: int | None) -> ClientRateLimited:
  """A 429 that asks for a wait."""
  return ClientRateLimited(429, {'error_code': 'rate_limited', 'retry_after_ms': ms})


@pytest.mark.asyncio
async def test_market_no_longer_listed():
  """An empty list says nothing of the order: it may still rest, and both ids are given."""
  script = Orders(
    place='open', read=['open', 'open', None], cancel=[refused('order_filled')]
  )
  with pytest.raises(ApiError, match=r'uuid \(client id bot:1\) may still rest'):
    await market(script).place_order(BUY)


@pytest.mark.asyncio
async def test_market_waits_as_long_as_a_429_asks(monkeypatch: pytest.MonkeyPatch):
  """Also before the cancel, which still gets through; without a time, a whole minute."""
  waits: list[float] = []
  sleep = asyncio.sleep

  async def record(seconds: float):
    """Note the wait instead of waiting."""
    waits.append(seconds)
    await sleep(0)

  monkeypatch.setattr(orders, 'PAUSE', 1.0)
  monkeypatch.setattr(asyncio, 'sleep', record)
  script = Orders(
    place='open', read=['open', limited(7000)], cancel=[limited(None), 'canceled']
  )
  assert (await market(script).place_order(BUY)).filled_qty == 0
  assert script.calls == ['place', 'read', 'read', 'cancel', 'cancel']
  assert waits == [1, 1, 7, 60]


@pytest.mark.asyncio
async def test_market_when_banned():
  """A wait of more than a minute is not sat out: the order may still rest."""
  script = Orders(place='open', read=[limited(3_600_000)])
  with pytest.raises(ApiError, match='uuid') as raised:
    await market(script).place_order(BUY)
  assert 'may still rest' in str(raised.value)
  assert script.calls == ['place', 'read']


@pytest.mark.asyncio
async def test_market_sends_ten_requests_at_most():
  """At 5 weight each, that is 50 of the 60 a minute (ADR 0090)."""
  gone = ClientApiError(504, 'timeout')
  script = Orders(place='open', read=['queued'], cancel=[gone, gone, 'queued'])
  with pytest.raises(ApiError):
    await market(script).place_order(BUY)
  assert len(script.calls) == 10
