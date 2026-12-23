"""What becomes of an order when the node refuses it, does not answer, or the caller
leaves: every case through `place_order`, against the node on localhost."""

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal

import pytest
from tribulnation.gtrade import sender
from tribulnation.sdk.core import ApiError, NetworkError, OrderNotFound, OrderRejected
from tribulnation.sdk.market import Order

from .conftest import (
  Call,
  Desk,
  ETH,
  Node,
  Reply,
  Venue,
  buy,
  nonces,
  ready,
  sell,
  tx_hash,
)
from .rows import Json, MARKET, POSITION_ID, order, order_fill, transaction_of


SIDES = pytest.mark.parametrize('closing', [False, True], ids=['open', 'close'])


@dataclass(kw_only=True)
class BlindNode(Node):
  """A node that lags: while `blind`, it finds no transaction."""

  blind: bool = True

  def find(self, hash: Json) -> Json:
    """The transaction, once it can see."""
    if not self.blind:
      return super().find(hash)


@dataclass(kw_only=True)
class SlowNode(Node):
  """A node that takes a transaction and answers the first `slow` sends too late."""

  slow: int = 1

  def answer(self, call: Call) -> Reply:
    """Answer, after a while for a slow send."""
    reply = super().answer(call)
    if call.body['method'] == 'eth_sendRawTransaction' and self.slow > 0:
      self.slow -= 1
      time.sleep(0.3)
    return reply


@dataclass(kw_only=True)
class SlowNonce(Node):
  """A node that takes its time to count the wallet's transactions."""

  def answer(self, call: Call) -> Reply:
    """Answer, after a while when asked for the nonce."""
    if call.body['method'] == 'eth_getTransactionCount':
      time.sleep(0.3)
    return super().answer(call)


@pytest.fixture(autouse=True)
def eager(monkeypatch: pytest.MonkeyPatch):
  """Send again at once."""
  monkeypatch.setattr(sender, 'RETRY_DELAY', 0)


def wanted(desk: Desk, closing: bool, client_order_id: str | None = None) -> Order:
  """A buy that opens, or a sell of the long it adds."""
  if closing:
    desk.hold()
    return {**sell(), 'client_order_id': client_order_id}
  else:
    return buy(client_order_id=client_order_id)


async def until(condition: Callable[[], bool]):
  """Wait for something that happens in the background."""

  async def poll():
    """Check again and again."""
    while not condition():
      await asyncio.sleep(0.005)

  await asyncio.wait_for(poll(), 3)


async def cancelled(task: asyncio.Task[object]):
  """Cancel a caller and wait for it to leave."""
  task.cancel()
  with pytest.raises(asyncio.CancelledError):
    await task


async def unknown(placing: Awaitable[object]) -> str:
  """The message of a placement whose outcome is unknown."""
  with pytest.raises(NetworkError) as error:
    await placing
  return str(error.value)


@SIDES
@pytest.mark.parametrize(
  'reason',
  [
    'nonce too low: address 0x1, tx: 7 state: 9',
    'nonce too high',
    'max fee per gas less than block base fee',
    'insufficient funds for gas * price + value',
  ],
)
async def test_refused_by_the_node(
  venue: Venue, desk: Desk, closing: bool, reason: str
):
  """Nothing was sent: one attempt, the order is withdrawn, and the nonce is read again
  for the next."""
  order = wanted(desk, closing, 'mine')
  venue.node.refuse = reason
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    with pytest.raises(OrderRejected, match=reason.split(':')[0].split(' *')[0]):
      await btc.place_order(order)
    assert len(venue.node.sent) == 1
    assert [row['status'] for row in desk.orders.values()] == ['expired']
    venue.node.refuse, venue.node.nonce = None, 9
    with pytest.raises(OrderRejected, match='new client_order_id'):
      await btc.place_order(order)
    await btc.place_order({**order, 'client_order_id': 'other'})
  assert nonces(venue) == [7, 9]


@SIDES
async def test_an_answer_lost_then_found(venue: Venue, desk: Desk, closing: bool):
  """The same bytes are sent again, and the node shows it has them."""
  order = wanted(desk, closing)
  venue.node.lose_answers = True
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    placed = await btc.place_order(order)
    eth = await ready(gtrade, ETH)
    await eth.place_order(buy('0.01', '2200'))
  assert len(set(venue.node.sent[:2])) == 1
  assert len(venue.node.accepted) == 2
  assert sorted(set(nonces(venue))) == [7, 8]
  assert placed.details['transaction'] == tx_hash(venue.node.accepted[0])


@SIDES
async def test_a_timeout_then_found(
  venue: Venue, desk: Desk, closing: bool, monkeypatch: pytest.MonkeyPatch
):
  """An attempt that takes too long is not waited for."""
  monkeypatch.setattr(sender, 'SEND_TIMEOUT', 0.15)
  venue.node = SlowNode()
  order = wanted(desk, closing)
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    await btc.place_order(order)
  assert len(venue.node.sent) == 2
  assert len(venue.node.accepted) == 1


@SIDES
async def test_a_timeout_then_not_found(venue: Venue, desk: Desk, closing: bool):
  """The outcome is unknown: the error names the order and the hash, the order stays
  active, and only its own bytes are sent for it again."""
  order = wanted(desk, closing, 'mine')
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    eth = await ready(gtrade, ETH)
    await eth.place_order(buy('0.01', '2200'))
    venue.node.down = True
    message = await unknown(btc.place_order(order))
    (raw,) = set(venue.node.sent[1:])
    assert len(venue.node.sent) == 4
    id = list(desk.orders)[-1]
    assert id in message and tx_hash(raw) in message
    desk.orders[id]['status'] = 'expired'
    state = await btc.query_order(id)
    assert state is not None and state.active
    with pytest.raises(ApiError, match='cannot be cancelled'):
      await btc.cancel_order(id)
    venue.node.down = False
    placed = await btc.place_order(order)
  assert placed.id == id
  assert venue.node.accepted[1:] == [raw]
  names = [name for name, _ in venue.node.calls]
  assert names.count('eth_getTransactionCount') == 1


@SIDES
async def test_an_unreachable_node(venue: Venue, desk: Desk, closing: bool):
  """Nothing left this machine: the order is not active and holds nothing up, and the
  next one takes its nonce, so its own bytes are refused later."""
  order = wanted(desk, closing, 'mine')
  async with venue.trader() as gtrade:
    btc, eth = await ready(gtrade), await ready(gtrade, ETH)
    await eth.place_order(buy('0.01', '2200'))
    transactions = gtrade.shared.client.transactions
    url, transactions.rpc_url = transactions.rpc_url, 'http://127.0.0.1:1'
    message = await unknown(btc.place_order(order))
    assert 'was not sent' in message
    id = list(desk.orders)[-1]
    state = await btc.query_order(id)
    assert state is not None and not state.active
    with pytest.raises(OrderNotFound):
      await btc.cancel_order(id)
    transactions.rpc_url = url
    await btc.place_order({**order, 'client_order_id': 'other'})
    with pytest.raises(OrderRejected):
      await btc.place_order(order)
  assert nonces(venue) == [7, 8]


@pytest.mark.parametrize('change', ['position', 'leverage'])
async def test_an_unsent_order_does_only_what_it_was_signed_for(
  venue: Venue, desk: Desk, change: str
):
  """It would open a long, but there is a short to close now, or another leverage set:
  its bytes never leave, whatever is asked later."""
  async with venue.trader() as gtrade:
    btc, eth = await ready(gtrade), await ready(gtrade, ETH)
    await eth.place_order(buy('0.01', '2200'))
    transactions = gtrade.shared.client.transactions
    url, transactions.rpc_url = transactions.rpc_url, 'http://127.0.0.1:1'
    assert 'was not sent' in await unknown(btc.place_order(buy(client_order_id='mine')))
    transactions.rpc_url = url
    if change == 'position':
      desk.hold(side='short')
    else:
      await btc.set_leverage(Decimal(2))
    with pytest.raises(OrderRejected, match='never sent'):
      await btc.place_order(buy(client_order_id='mine'))
    desk.positions.clear()
    await btc.set_leverage(Decimal(10))
    with pytest.raises(OrderRejected, match='new client_order_id'):
      await btc.place_order(buy(client_order_id='mine'))
  assert nonces(venue) == [7]


async def test_an_unsent_order_is_sent_later(venue: Venue, desk: Desk):
  """Nothing changed: its own bytes go out."""
  async with venue.trader() as gtrade:
    btc, eth = await ready(gtrade), await ready(gtrade, ETH)
    await eth.place_order(buy('0.01', '2200'))
    transactions = gtrade.shared.client.transactions
    url, transactions.rpc_url = transactions.rpc_url, 'http://127.0.0.1:1'
    await unknown(btc.place_order(buy(client_order_id='mine')))
    transactions.rpc_url = url
    await btc.place_order(buy(client_order_id='mine'))
  assert nonces(venue) == [7, 8]
  assert len(venue.requests('POST', '/orders')) == 2


async def test_an_unsent_order_that_becomes_unknown_holds_its_nonce(
  venue: Venue, desk: Desk
):
  """Another order was refused in between, which has the nonce read again; the count may
  not include the first by then, or include it before it is known to have run."""
  venue.node = BlindNode()
  async with venue.trader() as gtrade:
    btc, eth = await ready(gtrade), await ready(gtrade, ETH)
    await eth.place_order(buy('0.01', '2200'))
    transactions = gtrade.shared.client.transactions
    url, transactions.rpc_url = transactions.rpc_url, 'http://127.0.0.1:1'
    await unknown(btc.place_order(buy(client_order_id='mine')))
    transactions.rpc_url = url
    venue.node.refuse = 'max fee per gas less than block base fee'
    with pytest.raises(OrderRejected):
      await eth.place_order(buy('0.01', '2200'))
    venue.node.refuse, venue.node.lose_answers = None, True
    await unknown(btc.place_order(buy(client_order_id='mine')))
    venue.node.lose_answers = False
    await eth.place_order(buy('0.01', '2200'))
  assert nonces(venue) == [7, 8, 8, 8, 8, 8]
  names = [name for name, _ in venue.node.calls]
  assert names.count('eth_getTransactionCount') == 1


async def test_an_old_nonce_holds_nothing(venue: Venue, desk: Desk):
  """The count passed an unsent order's nonce, and the node accepted a later one: sending
  the first in vain does not take the wallet back to it."""
  async with venue.trader() as gtrade:
    btc, eth = await ready(gtrade), await ready(gtrade, ETH)
    await eth.place_order(buy('0.01', '2200'))
    transactions = gtrade.shared.client.transactions
    url, transactions.rpc_url = transactions.rpc_url, 'http://127.0.0.1:1'
    await unknown(btc.place_order(buy(client_order_id='mine')))
    transactions.rpc_url = url
    venue.node.refuse, venue.node.nonce = 'nonce too low', 9
    with pytest.raises(OrderRejected):
      await eth.place_order(buy('0.01', '2200'))
    venue.node.refuse = None
    await eth.place_order(buy('0.01', '2200'))
    venue.node.down = True
    await unknown(btc.place_order(buy(client_order_id='mine')))
    venue.node.down = False
    await eth.place_order(buy('0.01', '2200'))
  assert nonces(venue) == [7, 8, 9, 8, 8, 8, 10]


async def test_an_open_that_never_arrived_can_be_settled(venue: Venue, desk: Desk):
  """The caller gave it no client order id. Its error names the one it got, and so does
  that of a sell it holds up: placing it again under that id sends its own bytes."""
  async with venue.trader() as gtrade:
    btc, eth = await ready(gtrade), await ready(gtrade, ETH)
    await eth.place_order(buy('0.01', '2200'))
    venue.node.down = True
    message = await unknown(btc.place_order(buy()))
    venue.node.down = False
    id = str(venue.requests('POST', '/orders')[-1].body['clientId'])
    assert f'client_order_id {id}' in message
    with pytest.raises(
      ApiError, match=f'client_order_id {id}, .*0.001 at 76000.* long'
    ):
      await btc.place_order(sell())
    placed = await btc.place_order(buy(client_order_id=id))
    assert placed.details['transaction'] == tx_hash(venue.node.sent[-1])
    desk.hold()
    await btc.place_order(sell())
  assert nonces(venue) == [7, 8, 8, 8, 8, 9]


async def test_a_close_that_never_arrived_is_sent_again(venue: Venue, desk: Desk):
  """The caller gave it no client order id. Closing the position again sends its bytes,
  and nothing new; once it filled the position is gone."""
  desk.hold()
  async with venue.trader() as gtrade:
    btc, eth = await ready(gtrade), await ready(gtrade, ETH)
    await eth.place_order(buy('0.01', '2200'))
    venue.node.down = True
    await unknown(btc.place_order(sell()))
    venue.node.down = False
    hash = tx_hash(venue.node.sent[-1])
    with pytest.raises(ApiError, match=f'being closed by .*{hash}.* was sent'):
      await btc.place_order(sell(), settings={'gtrade': {'reduce_only': True}})
    state = await btc.query_order(hash)
    assert state is not None and state.filled_qty == Decimal('-0.001')
    desk.positions.clear()
    with pytest.raises(OrderRejected, match='no position'):
      await btc.place_order(sell(), settings={'gtrade': {'reduce_only': True}})
  assert len(venue.node.accepted) == 2
  assert nonces(venue) == [7, 8, 8, 8, 8]


@pytest.mark.parametrize(
  'other', [sell('0.0005'), sell(price='74000')], ids=['size', 'price']
)
async def test_a_close_is_not_sent_again_for_another_order(
  venue: Venue, desk: Desk, other: Order
):
  """A smaller sell, or one at a better price, does not ask for the close that never
  arrived. The error says what does."""
  desk.hold()
  async with venue.trader() as gtrade:
    btc, eth = await ready(gtrade), await ready(gtrade, ETH)
    await eth.place_order(buy('0.01', '2200'))
    venue.node.down = True
    await unknown(btc.place_order(sell()))
    venue.node.down = False
    with pytest.raises(ApiError, match='-0.001 at 73000.* with reduce_only'):
      await btc.place_order(other)
    assert len(venue.node.accepted) == 1
    with pytest.raises(ApiError, match='being closed'):
      await btc.place_order(sell(price='72900'))
  assert len(venue.node.accepted) == 2


async def test_an_unknown_order_keeps_its_nonce(venue: Venue, desk: Desk):
  """The next order takes the same one, so only one can execute; when that one lands,
  the unknown one is dead and no longer blocks its market."""
  async with venue.trader() as gtrade:
    btc, eth = await ready(gtrade), await ready(gtrade, ETH)
    await eth.place_order(buy('0.01', '2200'))
    venue.node.down = True
    await unknown(btc.place_order(buy(client_order_id='mine')))
    id = list(desk.orders)[-1]
    with pytest.raises(ApiError, match=id):
      await btc.place_order(sell())
    venue.node.down = False
    await eth.place_order(buy('0.01', '2200'))
    state = await btc.query_order(id)
    assert state is not None and (state.active, state.filled_qty) == (False, 0)
    with pytest.raises(OrderRejected):
      await btc.place_order(buy(client_order_id='mine'))
    await btc.place_order(sell())
  assert nonces(venue) == [7, 8, 8, 8, 8, 9]


async def test_a_nonce_taken_but_not_landed_kills_nothing(venue: Venue, desk: Desk):
  """The node took another transaction with the unknown one's nonce: either may still
  run. Sending the first again later does not move the count back."""
  async with venue.trader() as gtrade:
    btc, eth = await ready(gtrade), await ready(gtrade, ETH)
    await eth.place_order(buy('0.01', '2200'))
    venue.node.down = True
    await unknown(btc.place_order(buy(client_order_id='mine')))
    id = list(desk.orders)[-1]
    venue.node.down = False
    desk.status = 'prepared'
    await eth.place_order(buy('0.01', '2200'))
    state = await btc.query_order(id)
    assert state is not None and state.active
    with pytest.raises(ApiError, match=id):
      await btc.place_order(sell())
    await eth.place_order(buy('0.01', '2200'))
    await btc.place_order(buy(client_order_id='mine'))
    await eth.place_order(buy('0.01', '2200'))
  assert nonces(venue) == [7, 8, 8, 8, 8, 9, 8, 10]


async def test_a_retry_does_not_take_back_a_used_nonce(venue: Venue, desk: Desk):
  """Another order was accepted with the unknown one's nonce, and a refusal has the count
  read again: sending the first once more, in vain, changes nothing for the next."""
  async with venue.trader() as gtrade:
    btc, eth = await ready(gtrade), await ready(gtrade, ETH)
    await eth.place_order(buy('0.01', '2200'))
    venue.node.down = True
    await unknown(btc.place_order(buy(client_order_id='mine')))
    venue.node.down = False
    desk.status = 'prepared'
    second = await eth.place_order(buy('0.01', '2200'))
    venue.node.refuse = 'max fee per gas less than block base fee'
    with pytest.raises(OrderRejected):
      await eth.place_order(buy('0.01', '2200'))
    venue.node.refuse = 'nonce too low'
    await unknown(btc.place_order(buy(client_order_id='mine')))
    venue.node.refuse = None
    desk.status = 'filled'
    desk.land(second.id, tx_hash(venue.node.accepted[-1]))
    await eth.place_order(buy('0.01', '2200'))
    await eth.place_order(buy('0.01', '2200'))
  assert nonces(venue) == [7, 8, 8, 8, 8, 9, 8, 8, 8, 9, 10]


async def test_an_equal_order_after_a_refusal_has_its_own_hash(
  venue: Venue, desk: Desk
):
  """The venue prepares the same call for both, and the nonce is the same."""
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    venue.node.refuse = 'max fee per gas less than block base fee'
    with pytest.raises(OrderRejected):
      await btc.place_order(buy())
    venue.node.refuse = None
    placed = await btc.place_order(buy())
    state = await btc.query_order(tx_hash(venue.node.accepted[0]))
  assert nonces(venue) == [7, 7]
  assert placed.filled_qty == Decimal('0.001')
  assert state is not None and state.id == placed.id


async def test_an_equal_order_after_an_unknown_one_has_its_own_hash(
  venue: Venue, desk: Desk
):
  """The second ran, so a retry of it answers its fill, and only the first is dead."""
  async with venue.trader() as gtrade:
    btc, eth = await ready(gtrade), await ready(gtrade, ETH)
    await eth.place_order(buy('0.01', '2200'))
    venue.node.down = True
    await unknown(btc.place_order(buy(client_order_id='first')))
    venue.node.down, desk.status = False, 'prepared'
    placed = await btc.place_order(buy(client_order_id='second'))
    desk.status = 'filled'
    desk.land(placed.id, tx_hash(venue.node.accepted[-1]))
    again = await btc.place_order(buy(client_order_id='second'))
    with pytest.raises(OrderRejected, match='not placed'):
      await btc.place_order(buy(client_order_id='first'))
  assert nonces(venue) == [7, 8, 8, 8, 8]
  assert (again.id, again.filled_qty) == (placed.id, Decimal('0.001'))


async def test_two_orders_of_one_nonce_settle_together(venue: Venue, desk: Desk):
  """The first ran, though the node does not show it, and the second was accepted with
  its nonce: reading the second finds that it never will."""
  node = BlindNode(lose_answers=True)
  venue.node = node
  async with venue.trader() as gtrade:
    btc, eth = await ready(gtrade), await ready(gtrade, ETH)
    await unknown(btc.place_order(buy()))
    first, hash = next(iter(desk.orders)), tx_hash(node.accepted[0])
    node.lose_answers = False
    desk.status = 'prepared'
    second = await eth.place_order(buy('0.01', '2200'))
    desk.status = 'filled'
    desk.land(first, hash)
    state = await eth.query_order(second.id)
  assert nonces(venue) == [7, 7, 7, 7]
  assert state is not None and (state.active, state.filled_qty) == (False, 0)


async def test_a_nonce_used_without_an_order_kills_the_unknown_one(
  venue: Venue, desk: Desk
):
  """The transaction that took it was mined without creating an order."""
  async with venue.trader() as gtrade:
    btc, eth = await ready(gtrade), await ready(gtrade, ETH)
    venue.node.nonce = 8
    await eth.place_order(buy('0.01', '2200'))
    venue.node.down = True
    await unknown(btc.place_order(buy()))
    id = list(desk.orders)[-1]
    venue.node.down, desk.mismatch = False, True
    with pytest.raises(OrderRejected):
      await eth.place_order(buy('0.01', '2200'))
    desk.mismatch = False
    state = await btc.query_order(id)
    assert state is not None and not state.active
    await btc.place_order(sell())
  assert nonces(venue) == [8, 9, 9, 9, 9, 10]


async def test_a_cancel_that_takes_the_nonce_kills_the_unknown_order(
  venue: Venue, desk: Desk
):
  """It is a transaction as any other."""
  desk.status = 'open'
  async with venue.trader() as gtrade:
    btc, eth = await ready(gtrade), await ready(gtrade, ETH)
    resting = await eth.place_order(buy('0.01', '2200'))
    venue.node.down = True
    await unknown(btc.place_order(buy()))
    id = list(desk.orders)[-1]
    venue.node.down = False
    row = desk.orders[resting.id]

    def cancel(_: Call) -> Reply:
      """Prepare the cancel, and show it."""
      answer = transaction_of({**row, 'id': '99'})
      row['status'] = 'canceled'
      return Reply(body={**answer, 'order': row})

    venue.on('DELETE', f'/orders/{resting.id}', cancel)
    await eth.cancel_order(resting.id)
    state = await btc.query_order(id)
  assert state is not None and not state.active
  assert nonces(venue) == [7, 8, 8, 8, 8]


async def test_a_cancel_too_late_kills_the_unknown_order(venue: Venue, desk: Desk):
  """The order filled before its cancel, which used the unknown one's nonce all the same
  once it is mined."""
  desk.status = 'open'
  async with venue.trader() as gtrade:
    btc, eth = await ready(gtrade), await ready(gtrade, ETH)
    resting = await eth.place_order(buy('0.01', '2200'))
    venue.node.down = True
    await unknown(btc.place_order(buy()))
    id = list(desk.orders)[-1]
    venue.node.down, venue.node.mined = False, False
    row = desk.orders[resting.id]

    def cancel(_: Call) -> Reply:
      """Prepare the cancel, and fill the order."""
      answer = transaction_of({**row, 'id': '99'})
      row.update(status='filled', fill=order_fill())
      return Reply(body={**answer, 'order': row})

    venue.on('DELETE', f'/orders/{resting.id}', cancel)
    with pytest.raises(OrderNotFound):
      await eth.cancel_order(resting.id)
    state = await btc.query_order(id)
    assert state is not None and state.active
    venue.node.mined = True
    state = await btc.query_order(id)
    assert state is not None and not state.active
    desk.status = 'filled'
    await btc.place_order(sell())
  assert nonces(venue) == [7, 8, 8, 8, 8, 9]


async def test_an_unknown_cancel_says_so(venue: Venue, desk: Desk):
  """Its hash finds no order, and the order must not be placed again: the way out is to
  cancel again."""
  row = desk.add(order(id='1', type='limit', status='open'))
  venue.on('DELETE', '/orders/1', lambda _: Reply(body=transaction_of(row)))
  async with venue.trader() as gtrade:
    btc, eth = await ready(gtrade), await ready(gtrade, ETH)
    await eth.place_order(buy('0.01', '2200'))
    venue.node.down = True
    message = await unknown(btc.cancel_order('1'))
  assert 'cancel of order 1 ' in message and 'cancel it again' in message
  assert 'client_order_id' not in message


async def test_an_unknown_order_that_ran(venue: Venue, desk: Desk):
  """The node took it but cannot find it. An order that reuses its nonce is refused as
  too low, which proves the first ran, not where: the nonce waits for the hash."""
  node = BlindNode(lose_answers=True)
  venue.node = node
  async with venue.trader() as gtrade:
    btc, eth = await ready(gtrade), await ready(gtrade, ETH)
    message = await unknown(btc.place_order(buy()))
    first = tx_hash(node.accepted[0])
    assert first in message
    node.lose_answers, node.refuse = False, 'nonce too low'
    for _ in range(2):
      with pytest.raises(OrderRejected, match=first):
        await eth.place_order(buy('0.01', '2200'))
    node.blind, node.refuse = False, None
    await eth.place_order(buy('0.01', '2200'))
  assert nonces(venue) == [7, 7, 7, 7, 7, 8]
  names = [name for name, _ in node.calls]
  assert names.count('eth_getTransactionCount') == 1


async def test_an_unknown_order_the_venue_shows(venue: Venue, desk: Desk):
  """The node never finds it, but the venue has its hash on the chain: it ran, so the
  next transaction counts on from it."""
  node = BlindNode(lose_answers=True)
  venue.node = node
  async with venue.trader() as gtrade:
    btc, eth = await ready(gtrade), await ready(gtrade, ETH)
    await unknown(btc.place_order(buy()))
    node.lose_answers, node.refuse = False, 'nonce too low'
    with pytest.raises(OrderRejected, match='outcome is unknown'):
      await eth.place_order(buy('0.01', '2200'))
    node.refuse = None
    desk.land(next(iter(desk.orders)), tx_hash(node.accepted[0]))
    await eth.place_order(buy('0.01', '2200'))
  assert nonces(venue) == [7, 7, 7, 7, 8]


async def test_a_refusal_after_an_unknown_attempt_is_unknown(venue: Venue, desk: Desk):
  """`nonce too low` can then mean that the first attempt landed."""

  @dataclass(kw_only=True)
  class Forgetful(BlindNode):
    """Loses the first answer, then says the nonce was used."""

    def answer(self, call: Call) -> Reply:
      """Refuse from the second send on."""
      if self.accepted:
        self.accepted = []
        self.refuse = 'nonce too low'
      return super().answer(call)

  venue.node = Forgetful(lose_answers=True)
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    await unknown(btc.place_order(buy()))
  assert len(venue.node.sent) == 3 and len(set(venue.node.sent)) == 1


async def test_an_unrecognised_refusal_is_unknown(venue: Venue, desk: Desk):
  """A node can pass a transaction on and still answer with an error."""
  venue.node.refuse = 'internal error'
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    await unknown(btc.place_order(buy()))
  assert len(venue.node.sent) == 3


@SIDES
async def test_a_cancelled_caller_loses_nothing(
  venue: Venue, desk: Desk, closing: bool
):
  """The send goes on without its caller: the nonce is counted, and the same client
  order id finds the order."""
  venue.node = SlowNode()
  order = wanted(desk, closing, 'mine')
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    task = asyncio.create_task(btc.place_order(order))
    await until(lambda: bool(venue.node.sent))
    await cancelled(task)
    eth = await ready(gtrade, ETH)
    await eth.place_order(buy('0.01', '2200'))
    await btc.place_order(order)
  assert nonces(venue) == [7, 8]


async def test_a_cancelled_close_is_found_by_its_id(venue: Venue, desk: Desk):
  """Nobody was given the id, but `open_orders` shows it, and `query_order` knows its
  side too."""
  desk.hold()
  desk.status = 'pending'

  def close(call: Call) -> Reply:
    """Prepare the close, whose submit answers late."""
    reply = desk.close(call)
    venue.on('POST', f'/orders/{desk.next_id}/submit', submit)
    return reply

  def submit(call: Call) -> Reply:
    """Land it, and take a while to say so."""
    reply = desk.submit(call)
    time.sleep(0.3)
    return reply

  venue.on('POST', f'/positions/{POSITION_ID}/close', close)
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    task = asyncio.create_task(btc.place_order(sell()))
    await until(lambda: any(row['txHash'] for row in desk.orders.values()))
    await cancelled(task)
    (pending,) = await btc.open_orders()
    state = await btc.query_order(pending.id)
  assert state is not None
  assert (state.id, state.qty, state.active) == (pending.id, Decimal('-0.001'), True)


@SIDES
async def test_a_retry_after_a_cancel_during_the_nonce_read(
  venue: Venue, desk: Desk, closing: bool
):
  """The order was not signed yet when its caller left, and is once: the retry waits for
  it and finds it."""
  venue.node = SlowNonce()
  order = wanted(desk, closing, 'mine')
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    task = asyncio.create_task(btc.place_order(order))
    await until(lambda: bool(venue.node.calls) or len(desk.orders) == 1)
    await asyncio.sleep(0.1)
    await cancelled(task)
    placed = await btc.place_order(order)
  assert nonces(venue) == [7]
  assert list(desk.orders) == [placed.id]


async def test_a_sell_after_a_buy_cancelled_during_the_nonce_read(
  venue: Venue, desk: Desk
):
  """The buy goes on without its caller, so the sell could open a hedge."""
  venue.node = SlowNonce()
  async with venue.trader() as gtrade:
    btc = await ready(gtrade)
    task = asyncio.create_task(btc.place_order(buy()))
    await until(lambda: len(desk.orders) == 1)
    await asyncio.sleep(0.1)
    await cancelled(task)
    with pytest.raises(ApiError, match='hedge'):
      await btc.place_order(sell())
  assert nonces(venue) == [7]


async def test_a_caller_cancelled_in_the_queue_sends_nothing(venue: Venue, desk: Desk):
  """Its order was prepared but not signed, and the queue goes on."""
  venue.node = SlowNode()

  def create(call: Call) -> Reply:
    """Prepare the ETH order last."""
    if call.body['market'] == 'ETH/USD':
      time.sleep(0.1)
    return desk.create(call)

  venue.on('POST', '/orders', create)
  async with venue.trader() as gtrade:
    btc, eth = await ready(gtrade), await ready(gtrade, ETH)
    first = asyncio.create_task(btc.place_order(buy()))
    second = asyncio.create_task(eth.place_order(buy('0.01', '2200')))
    await until(lambda: bool(venue.node.sent) and len(desk.orders) == 2)
    await asyncio.sleep(0.05)
    await cancelled(second)
    await first
    await eth.place_order(buy('0.01', '2200'))
  assert nonces(venue) == [7, 8]


async def test_the_fee_cap_is_signed(venue: Venue, desk: Desk):
  """One gwei by default."""
  async with venue.trader() as gtrade:
    btc = await gtrade.perp.market(MARKET)
    await btc.set_leverage(Decimal(10))
    await btc.place_order(buy())
  assert f'{10**9:x}' in venue.node.sent[0]
