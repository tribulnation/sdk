"""Following a transaction when the node fails, and what the client remembers of orders."""

import asyncio
import threading
import time
from datetime import timedelta
from decimal import Decimal
from itertools import count
from types import SimpleNamespace

import pytest
from typing_extensions import Any
from tribulnation.sdk import MarketSDK, accounts
from tribulnation.phoenix import PhoenixMarket, sender
from tribulnation.phoenix.market import orders
from tribulnation.sdk.core import ApiError, NetworkError, OrderNotFound
from tribulnation.sdk.market import Order, Settings

from .chain import Chain, Fault, Reply, node_error
from .fake import Trading

ID = '0123456789abcdef0123456789abcdef'
ORDER: Order = {
  'type': 'LIMIT',
  'qty': Decimal('0.1'),
  'price': Decimal(20),
  'client_order_id': ID,
}


def losing(chain: Chain, *, blocks: int = 0) -> Fault:
  """A node that takes every transaction and loses it, while blocks pass."""

  def fault(method: str, params: list[Any]) -> Reply | None:
    """Lose one."""
    if method == 'sendTransaction':
      chain.pass_blocks(blocks)
      return chain.lose(params)

  return fault


def landing_first(chain: Chain, *, blocks: int) -> Fault:
  """A node through which a transaction lands at once, before so many blocks pass."""

  def fault(method: str, params: list[Any]) -> Reply | None:
    """Run it, then let them pass."""
    if method == 'sendTransaction':
      reply = chain.truth(method, params)
      chain.pass_blocks(blocks)
      return reply

  return fault


def going_dark(chain: Chain) -> Fault:
  """A node that runs one transaction and answers nothing from then on."""
  dark = list[bool]()

  def fault(method: str, params: list[Any]) -> Reply | None:
    """Fail, once it has run one."""
    if method == 'sendTransaction' and not dark:
      chain.truth(method, params)
      dark.append(True)
    return 502 if dark else None

  return fault


def lose_answer(chain: Chain) -> Fault:
  """A node that runs a transaction and answers 502, once."""

  def fault(method: str, params: list[Any]) -> Reply | None:
    """Run it, and say that it failed."""
    if method == 'sendTransaction':
      chain.faults.clear()
      chain.truth(method, params)
      return 502

  return fault


async def test_the_compute_that_a_transaction_asks_for(trading: Trading):
  """No trial run is asked for, and no two ask for the same."""
  sol = trading.market()
  placed = await sol.place_order(ORDER)
  await sol.cancel_order(placed.id)
  first, second = trading.chain.units
  assert 1_000_000 <= min(first, second) and max(first, second) < 1_001_000
  assert first != second
  assert trading.chain.count('simulateTransaction') == 0


async def test_a_lost_answer(trading: Trading):
  """An order and a cancel that land unanswered are found by their receipts, sent once."""
  sol = trading.market()
  trading.chain.faults.append(lose_answer(trading.chain))
  placed = await sol.place_order(ORDER)
  assert trading.chain.ids() == [placed.id]
  trading.chain.faults.append(lose_answer(trading.chain))
  await sol.cancel_order(placed.id)
  assert trading.chain.ids() == []
  assert len(trading.chain.sent) == 2


@pytest.mark.parametrize('answer', [429, {'result': {'slot': 'not a receipt'}}])
async def test_a_receipt_the_node_does_not_give(trading: Trading, answer: Reply):
  """Refused or unreadable, it says nothing of the order, which is followed to its end."""
  hidden = iter(range(5))
  trading.chain.faults.append(
    lambda method, _: (
      answer if method == 'getTransaction' and next(hidden, None) is not None else None
    )
  )
  placed = await trading.market().place_order(ORDER)
  assert trading.chain.ids() == [placed.id]
  assert len(set(trading.chain.sent)) == 1


async def test_a_cancel_whose_outcome_is_unknown(trading: Trading):
  """The error names the orders that may still rest."""
  sol = trading.market()
  placed = await sol.place_order(ORDER)
  trading.chain.faults.append(going_dark(trading.chain))
  with pytest.raises(NetworkError, match='Outcome unknown') as raised:
    await sol.cancel_orders([placed.id])
  assert placed.id in str(raised.value)


async def test_a_transaction_the_node_loses(trading: Trading):
  """The same bytes are sent again until they land."""
  chain = trading.chain
  fault = losing(chain)
  chain.faults.append(lambda m, p: fault(m, p) if len(chain.sent) < 3 else None)
  placed = await trading.market().place_order(ORDER)
  assert len(chain.sent) == 3 and len(set(chain.sent)) == 1
  assert chain.ids() == [placed.id]


async def test_one_that_expires(trading: Trading):
  """Nothing was done, so the same id places anew. It is no rejection."""
  sol = trading.market()
  trading.chain.faults.append(losing(trading.chain, blocks=200))
  with pytest.raises(NetworkError, match='ran out of time: nothing was done') as raised:
    await sol.place_order(ORDER)
  assert type(raised.value) is NetworkError
  trading.chain.faults.clear()
  placed = await sol.place_order(ORDER)
  assert trading.chain.ids() == [placed.id]


def valid_for(seconds: float) -> Settings:
  """Settings of an order that is valid for so long."""
  return {'phoenix': {'valid_for': timedelta(seconds=seconds)}}


def late(chain: Chain, *, blocks: int) -> Fault:
  """A node through which a transaction lands so many blocks after it was signed."""

  def fault(method: str, params: list[Any]) -> Reply | None:
    """Let them pass, once."""
    if method == 'sendTransaction':
      chain.faults.clear()
      chain.pass_blocks(blocks)

  return fault


async def test_how_long_an_order_is_valid(trading: Trading):
  """A market order for 10 seconds, the others for ever, and any as long as it says."""
  sol, chain = trading.market(), trading.chain
  chain.pass_blocks(1000)
  for kind in ('MARKET', 'LIMIT', 'POST_ONLY'):
    order: Order = {**ORDER, 'type': kind, 'client_order_id': None}
    await sol.place_order(order)
    await sol.place_order(order, settings=valid_for(60))
  assert [order.last_slot for order in chain.orders] == [
    1046,
    1273,
    None,
    1273,
    None,
    1273,
  ]


@pytest.mark.parametrize('kind', ['MARKET', 'LIMIT', 'POST_ONLY'])
async def test_an_order_that_lands_too_late(trading: Trading, kind: Any):
  """It did nothing, although its transaction succeeded: no fill of zero and no rejection.
  Its id is free."""
  sol, order = trading.market(), Order({**ORDER, 'type': kind})
  trading.chain.offered = Decimal('0.05')
  trading.chain.faults.append(late(trading.chain, blocks=47))
  with pytest.raises(NetworkError, match='too late: nothing was done'):
    await sol.place_order(order, settings=valid_for(10))
  assert len(trading.chain.landed) == 1
  assert (await sol.place_order(order)).filled_qty == Decimal('0.05')


async def test_an_order_that_lands_in_its_last_slot(trading: Trading):
  """It can still fill, and nothing of it rests."""
  sol, chain = trading.market(), trading.chain
  chain.faults.append(late(chain, blocks=46))
  with pytest.raises(NetworkError, match='nothing was done'):
    await sol.place_order(ORDER, settings=valid_for(10))
  chain.offered = Decimal('0.05')
  chain.faults.append(late(chain, blocks=46))
  placed = await sol.place_order(ORDER, settings=valid_for(10))
  assert (placed.id in chain.landed, placed.filled_qty) == (True, chain.offered)


async def test_a_deadline_that_passes(trading: Trading):
  """The outcome is known long before the transaction expires. Should it land after all, it
  does nothing."""
  sol, chain = trading.market(), trading.chain
  chain.faults.append(losing(chain, blocks=47))
  with pytest.raises(NetworkError, match='ran out of time: nothing was done'):
    await sol.place_order(ORDER, settings=valid_for(10))
  assert len(chain.sent) == 1
  chain.faults.clear()
  placed = await sol.place_order(ORDER)
  assert 'result' in chain.send(chain.sent[0])
  assert chain.ids() == [placed.id]


async def test_a_deadline_that_has_not_passed(trading: Trading):
  """In its last slot the order can still land."""
  sol, chain = trading.market(), trading.chain
  chain.pass_blocks(1000)
  fault = losing(chain, blocks=46)
  chain.faults.append(lambda m, p: fault(m, p) if len(chain.sent) < 2 else None)
  chain.offered = Decimal(1)
  placed = await sol.place_order(ORDER, settings=valid_for(10))
  assert placed.filled_qty == ORDER['qty']


@pytest.mark.parametrize(
  ('method', 'answer'),
  [
    ('getTransaction', {'result': None}),
    ('getSignatureStatuses', {'result': {'context': {'slot': 1}, 'value': [None]}}),
  ],
)
async def test_a_node_behind_proves_nothing(
  trading: Trading, method: str, answer: Reply
):
  """Past the deadline, an order whose receipt is missing may have landed in time."""
  chain = trading.chain
  chain.faults.append(lambda called, _: answer if called == method else None)
  if method == 'getSignatureStatuses':
    chain.faults.append(losing(chain, blocks=60))
  else:
    chain.faults.append(landing_first(chain, blocks=60))
  with pytest.raises(NetworkError, match='Outcome unknown'):
    await trading.market().place_order(ORDER, settings=valid_for(10))


async def test_the_priority_fee(trading: Trading):
  """The account's for every transaction, unless the call has its own. Never more than was
  asked, and less only by a rounding."""
  sol, chain = trading.market(), trading.chain
  order: Order = {**ORDER, 'client_order_id': None}
  own: Settings = {'phoenix': {'priority_fee': Decimal('0.0003')}}
  free: Settings = {'phoenix': {'priority_fee': Decimal(0)}}
  await sol.cancel_order((await sol.place_order(order)).id)
  await sol.cancel_open_orders()
  placed = await sol.place_order(order, settings=free)
  await sol.replace_order(placed.id, order, settings=own)
  await sol.cancel_open_orders(settings=own)
  default = int(sender.PRIORITY_FEE * 10**9)
  asked = [default] * 3 + [0] + [300_000] * 3
  assert all(0 <= fee - paid <= 2 for fee, paid in zip(asked, chain.fees, strict=True))


async def test_settings_from_a_gateway(trading: Trading):
  """JSON has neither durations nor decimals: they come as text."""
  sol, chain = trading.market(), trading.chain
  settings: Any = {'phoenix': {'valid_for': 'PT60S', 'priority_fee': '0.0003'}}
  await sol.place_order(ORDER, settings=settings)
  assert chain.orders[0].last_slot == 273
  assert chain.fees[0] in range(299_998, 300_001)


async def test_an_unknown_outcome(trading: Trading):
  """The error names the transaction and the client order id. Placing again with it finds
  the order without sending, and the signature cancels it."""
  sol = trading.market()
  trading.chain.faults.append(going_dark(trading.chain))
  with pytest.raises(NetworkError, match='Outcome unknown') as raised:
    await sol.place_order({**ORDER, 'client_order_id': None})
  signature = next(iter(trading.chain.landed))
  assert signature in str(raised.value)
  used = str(raised.value).split('client_order_id ')[1][:32]
  trading.chain.faults.clear()
  sent = len(trading.chain.sent)
  placed = await sol.place_order({**ORDER, 'client_order_id': used})
  assert trading.chain.ids() == [placed.id]
  assert len(trading.chain.sent) == sent
  await sol.cancel_order(signature)
  assert trading.chain.ids() == []


async def test_a_refusal_proves_nothing_the_second_time(trading: Trading):
  """The node refuses old bytes that landed as it does new ones that cannot, and the typed
  client no longer knows that it sent them."""
  sol = trading.market()
  trading.chain.faults.append(going_dark(trading.chain))
  with pytest.raises(NetworkError):
    await sol.place_order(ORDER)
  trading.chain.faults.clear()
  trading.chain.pass_blocks(2000)
  await sol.place_order({**ORDER, 'client_order_id': None})
  first, other = trading.chain.ids()
  hidden = iter(range(3))

  def hide(method: str, params: list[Any]) -> Reply | None:
    """Refuse the first reads and the bytes."""
    if method == 'sendTransaction':
      return node_error('BlockhashNotFound')
    elif next(hidden, None) is not None:
      return 502

  trading.chain.faults.append(hide)
  assert (await sol.place_order(ORDER)).id == first
  assert trading.chain.ids() == [first, other]
  assert trading.chain.sent[-1] == trading.chain.sent[0]


async def test_a_signature_the_node_does_not_know(trading: Trading):
  """It may still land, so it is neither `None` nor not found."""
  sol = trading.market()
  for call in (sol.query_order('1' * 88), sol.cancel_order('1' * 88)):
    with pytest.raises(NetworkError, match='may still land'):
      await call


async def test_the_node_is_down(trading: Trading):
  """Before signing, nothing was sent, and the error says so."""
  trading.chain.faults.append(lambda method, params: 502)
  with pytest.raises(NetworkError, match='Nothing was sent') as raised:
    await trading.market().place_order(ORDER)
  assert trading.url not in str(raised.value)


async def test_a_caller_that_gives_up(trading: Trading):
  """The order goes on, and the same id follows it."""
  sol = trading.market()
  trading.chain.faults.append(losing(trading.chain))
  with pytest.raises(asyncio.TimeoutError):
    await asyncio.wait_for(sol.place_order(ORDER), 0.2)
  trading.chain.faults.clear()
  placed = await sol.place_order(ORDER)
  assert trading.chain.ids() == [placed.id]
  assert len(set(trading.chain.sent)) == 1


async def test_one_id_at_once(trading: Trading):
  """Calls that share an id wait for one another and get the same order."""
  sol = trading.market()
  placed = await asyncio.gather(*[sol.place_order(ORDER) for _ in range(5)])
  assert {response.id for response in placed} == set(trading.chain.ids())
  assert len(trading.chain.sent) == 1


async def test_one_id_at_once_that_is_refused(trading: Trading):
  """A call that comes while the first is being sent is told of its refusal, and nothing is
  placed."""
  sol = trading.market()
  sending, both = threading.Event(), threading.Event()

  def refuse(method: str, params: list[Any]) -> Reply | None:
    """Refuse the first one, once both calls are made."""
    if method == 'sendTransaction' and len(trading.chain.sent) == 1:
      sending.set()
      assert both.wait(10)
      return node_error({'InstructionError': [0, 'ProgramFailedToComplete']})

  trading.chain.faults.append(refuse)
  first = asyncio.create_task(sol.place_order(ORDER))
  assert await asyncio.to_thread(sending.wait, 10)
  second = asyncio.create_task(sol.place_order(ORDER))
  await asyncio.sleep(0)  # The second one starts, and waits for the first.
  both.set()
  results = await asyncio.gather(first, second, return_exceptions=True)
  assert [type(error) for error in results] == [ApiError, ApiError]
  assert len(trading.chain.sent) == 1
  assert trading.chain.ids() == []


async def test_one_id_at_once_that_expires(trading: Trading):
  """Each caller places again, and there is one order."""
  sol = trading.market()
  trading.chain.faults.append(losing(trading.chain, blocks=200))

  async def stubborn() -> str:
    """Place it until it lands."""
    with pytest.raises(NetworkError, match='nothing was done'):
      await sol.place_order(ORDER)
    trading.chain.faults.clear()
    return (await sol.place_order(ORDER)).id

  first, second = await asyncio.gather(stubborn(), stubborn())
  assert [first] == [second] == trading.chain.ids()


async def test_an_id_used_long_ago(trading: Trading):
  """The first order again, although its transaction could no longer land."""
  sol = trading.market()
  first = await sol.place_order(ORDER)
  trading.chain.pass_blocks()
  await sol.place_order({**ORDER, 'client_order_id': None})
  assert (await sol.place_order(ORDER)).id == first.id
  assert len(trading.chain.sent) == 2


class Clock:
  """The time as `sender` and the orders read it, moved by a test."""

  def __init__(self, monkeypatch: pytest.MonkeyPatch):
    self.ahead = 0.0
    fake = SimpleNamespace(monotonic=lambda: time.monotonic() + self.ahead)
    monkeypatch.setattr(sender, 'time', fake)
    monkeypatch.setattr(orders, 'time', fake)


async def test_an_order_is_remembered_for_a_day(
  trading: Trading, monkeypatch: pytest.MonkeyPatch
):
  """After its outcome was known. Then the next order drops it, and it still cancels."""
  clock, sol = Clock(monkeypatch), trading.market()
  first = await sol.place_order(ORDER)
  numbers = count(1)

  async def another():
    """Place an order with an id of its own."""
    await sol.place_order({**ORDER, 'client_order_id': f'{next(numbers):032x}'})

  clock.ahead = sender.KEEP - 60
  await another()
  assert (await sol.place_order(ORDER)).id == first.id
  clock.ahead = sender.KEEP + 60
  await another()
  remembered = sol.shared.sender
  assert ID not in remembered.sent and first.id not in remembered.found
  assert len(remembered.sent) == len(remembered.settled) == 2
  assert len(remembered.found) == 4
  await sol.cancel_order(first.id)
  with pytest.raises(OrderNotFound):
    await sol.cancel_order(first.id)


async def test_an_unknown_outcome_is_never_forgotten(
  trading: Trading, monkeypatch: pytest.MonkeyPatch
):
  """Nor taken for expired after a day, when a node may have dropped the block it is in."""
  clock, sol = Clock(monkeypatch), trading.market()
  trading.chain.faults.append(going_dark(trading.chain))
  with pytest.raises(NetworkError):
    await sol.place_order(ORDER)
  trading.chain.faults.clear()
  kept = dict(trading.chain.landed)
  trading.chain.landed.clear()
  trading.chain.pass_blocks()
  clock.ahead = 2 * sender.KEEP
  await sol.place_order({**ORDER, 'client_order_id': None})
  with pytest.raises(NetworkError, match='over a day ago'):
    await sol.place_order(ORDER)
  trading.chain.landed.update(kept)
  assert (await sol.place_order(ORDER)).id in trading.chain.ids()


def test_the_priority_fee_of_an_account():
  """What is configured is what the sender pays, and the defaults are the same."""
  for account in (
    accounts.Phoenix(public=True),
    accounts.Phoenix(public=True, priority_fee=Decimal('0.002')),
  ):
    venue = MarketSDK({'main': account}).all['main']
    assert isinstance(venue, PhoenixMarket)
    assert venue.shared.sender.priority_fee == account.priority_fee
  assert accounts.Phoenix().priority_fee == sender.PRIORITY_FEE
