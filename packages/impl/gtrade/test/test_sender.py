"""What becomes of an order when the node refuses it, does not answer, the caller leaves
or the program restarts: every case through `place_order`."""

import asyncio
import contextlib
from datetime import timedelta

import pytest
from tribulnation.gtrade.market import lookup
from tribulnation.sdk.core import ApiError, NetworkError, OrderRejected
from typed_gtrade.core import abi

from .chain import Trade, tx_hash
from .conftest import ETH, Venue, buy, nonces, ready, sell
from .rows import MARKET, price

WAIT = timedelta(seconds=2)


@pytest.mark.parametrize(
  'reason', ['nonce too low: next 9', 'insufficient funds for gas']
)
async def test_refused_by_the_node(venue: Venue, reason: str):
  """Nothing was sent, and the next order starts anew."""
  found = await ready(venue.trader())
  venue.node.refuse = reason
  with pytest.raises(OrderRejected, match=reason.split(':')[0]):
    await found.place_order(buy(client_order_id='a'))
  venue.node.refuse = None
  await found.place_order(buy(client_order_id='a'), confirm=WAIT)
  assert len(venue.node.trades) == 1 and nonces(venue) == [7, 7]
  assert len(set(venue.node.sent)) == 2


async def test_a_lost_answer(venue: Venue):
  """The same bytes are sent again, and the node says it has them."""
  found = await ready(venue.trader())
  venue.node.lose_answers = True
  await found.place_order(buy(), confirm=WAIT)
  assert len(venue.node.sent) == 2 and len(set(venue.node.sent)) == 1
  assert len(venue.node.trades) == 1


async def test_an_unknown_order_is_sent_again_by_its_id(venue: Venue):
  """Never signed anew, even at another nonce."""
  found = await ready(venue.trader())
  venue.node.drop = True
  with pytest.raises(NetworkError, match='client_order_id a'):
    await found.place_order(buy(client_order_id='a'))
  venue.node.drop = False
  await found.place_order(buy(client_order_id='a'), confirm=WAIT)
  assert len(set(venue.node.sent)) == 1 and len(venue.node.trades) == 1
  with pytest.raises(ValueError, match='already that of'):
    await found.place_order(buy('0.002', client_order_id='a'))


async def test_an_unknown_order_holds_its_nonce(venue: Venue):
  """At most one of the transactions signed after it runs with it."""
  found = await ready(venue.trader())
  venue.node.drop = True
  with pytest.raises(NetworkError):
    await found.place_order(buy(client_order_id='a'))
  venue.node.drop = False
  second = await found.place_order(buy(client_order_id='b'), confirm=WAIT)
  assert set(nonces(venue)) == {7} and len(venue.node.trades) == 1
  first = next(raw for raw in venue.node.sent if tx_hash(raw) != second.id)
  state = await found.query_order(tx_hash(first))
  assert state is not None and not state.active
  await found.place_order(buy(client_order_id='a'), confirm=WAIT)
  assert nonces(venue)[-1] == 8 and len(venue.node.trades) == 2


async def test_an_unknown_order_that_ran(venue: Venue):
  """The next order finds it, closes what it opened, and counts on from its nonce."""
  found = await ready(venue.trader())
  venue.node.mining, venue.node.lose_answers = False, True
  await found.place_order(buy())
  venue.node.mining, venue.node.lose_answers = True, False
  await found.place_order(sell('1'), confirm=WAIT)
  assert sorted(set(nonces(venue))) == [7, 8] and not venue.node.trades


async def test_an_unknown_close_is_not_repeated(venue: Venue):
  """A second close would close another position, or open a short."""
  venue.node.trades[4] = Trade()
  found = await venue.trader().perp.market(MARKET)
  venue.node.drop = True
  with pytest.raises(NetworkError):
    await found.place_order(sell(client_order_id='a'))
  venue.node.drop = False
  with pytest.raises(ApiError, match='client_order_id a'):
    await found.place_order(sell())
  await found.place_order(sell(client_order_id='a'), confirm=WAIT)
  assert not venue.node.trades and len(set(venue.node.sent)) == 1


async def test_a_cancelled_caller_loses_nothing(venue: Venue):
  """The send goes on, and the order is found by its id."""
  found = await ready(venue.trader())
  task = asyncio.create_task(found.place_order(buy(client_order_id='a')))
  while not venue.node.count('eth_estimateGas'):
    await asyncio.sleep(0.001)
  task.cancel()
  with pytest.raises(asyncio.CancelledError):
    await task
  await found.place_order(buy(client_order_id='a'), confirm=WAIT)
  assert len(venue.node.accepted) == 1 and len(venue.node.trades) == 1


async def test_a_restart_with_the_first_order_on_its_way(venue: Venue):
  """It lands while the new client prepares another transaction for the same order: that
  one is refused, and the next retry finds the first."""
  venue.node.mining = False
  await (await ready(venue.trader())).place_order(buy(client_order_id='a'))
  found = await ready(venue.trader())
  venue.answer('GET', '/prices', {'data': [price(mark='74510')]})
  venue.node.land_at_estimate = True
  with pytest.raises(OrderRejected, match='nonce too low'):
    await found.place_order(buy(client_order_id='a'))
  response = await found.place_order(buy(client_order_id='a'), confirm=WAIT)
  assert response.filled_qty and len(venue.node.receipts) == 1


@pytest.mark.parametrize('flaw', ['lookups', 'state', 'logs'])
async def test_a_restart_on_a_node_that_is_behind(venue: Venue, flaw: str):
  """What it does not show is not taken for an order that was never placed."""
  order = buy(client_order_id='a')
  await (await ready(venue.trader())).place_order(order, confirm=WAIT)
  found = await ready(venue.trader())
  if flaw == 'lookups':
    venue.node.lose_lookups = True
  elif flaw == 'state':
    venue.node.behind = 1
  else:
    venue.node.hidden = [abi.MARKET_ORDER_INITIATED]
  with pytest.raises((NetworkError, OrderRejected)):
    await found.place_order(order)
  venue.node.lose_lookups, venue.node.hidden = False, []
  await found.place_order(order, confirm=WAIT)
  assert len(venue.node.receipts) == 1


async def test_a_refusal_forgets_the_orders_of_others(venue: Venue):
  """Another client may place one before the nonce is read again."""
  found = await ready(venue.trader())
  venue.node.refuse = 'insufficient funds for gas'
  with pytest.raises(OrderRejected):
    await found.place_order(buy(client_order_id='b'))
  venue.node.refuse = None
  order = buy(client_order_id='a')
  await (await ready(venue.trader())).place_order(order, confirm=WAIT)
  await found.place_order(order, confirm=WAIT)
  assert len(venue.node.trades) == 1


async def test_a_nonce_another_program_used(
  venue: Venue, monkeypatch: pytest.MonkeyPatch
):
  """A lost close gives it up after a while, and then runs."""
  venue.node.trades[4] = Trade()
  found = await venue.trader().perp.market(MARKET)
  venue.node.drop = True
  with pytest.raises(NetworkError):
    await found.place_order(sell(client_order_id='a'))
  venue.node.drop = False
  other = await ready(venue.trader(), ETH)
  await other.place_order(buy('0.01', '2200'), confirm=WAIT)
  with pytest.raises(NetworkError):
    await found.place_order(sell(client_order_id='a'))
  assert 4 in venue.node.trades
  monkeypatch.setattr(lookup, 'LAG', timedelta(0))
  await found.place_order(sell(client_order_id='a'), confirm=WAIT)
  assert 4 not in venue.node.trades


@pytest.mark.parametrize('refused', [False, True], ids=['given up', 'refused'])
async def test_an_order_written_off_that_ran(
  venue: Venue, monkeypatch: pytest.MonkeyPatch, refused: bool
):
  """The node did not find it by its hash; its logs show it, and it is not repeated."""
  found = await ready(venue.trader())
  order = buy(client_order_id='a')
  venue.node.blind, venue.node.lose_answers = True, True
  if refused:
    venue.node.lose_answers, venue.node.late_refusal = False, True
  with pytest.raises(OrderRejected if refused else NetworkError):
    venue.node.forget = True
    await found.place_order(order)
  venue.node.lose_answers = venue.node.late_refusal = venue.node.forget = False
  venue.node.mine()
  monkeypatch.setattr(lookup, 'LAG', timedelta(0))
  for _ in range(3):
    with contextlib.suppress(NetworkError):
      await found.place_order(order)
  venue.node.blind = False
  response = await found.place_order(order, confirm=WAIT)
  assert response.filled_qty and len(venue.node.receipts) == 1


async def test_a_look_back_keeps_the_nonce_it_knows(venue: Venue):
  """An order accepted and not mined yet does not lend its number to the next one."""
  trader = venue.trader()
  venue.node.mining = False
  await (await ready(trader)).place_order(buy())
  await (await ready(trader, ETH)).place_order(buy('0.01', '2200', 'a'))
  assert nonces(venue) == [7, 8]


async def test_a_transaction_the_node_lost(venue: Venue):
  """It was accepted, and never mined: the retry sends the same bytes again."""
  venue.node.trades[4], venue.node.mining = Trade(), False
  found = await venue.trader().perp.market(MARKET)
  await found.place_order(sell(client_order_id='a'))
  venue.node.accepted.clear()
  venue.node.mining = True
  with pytest.raises(ApiError, match='client_order_id a'):
    await found.place_order(sell())
  await found.place_order(sell(client_order_id='a'), confirm=WAIT)
  assert not venue.node.trades and len(set(venue.node.sent)) == 1


async def test_the_id_of_another_order_after_a_restart(venue: Venue):
  """It names one order only, on any market."""
  order = buy(client_order_id='a')
  await (await ready(venue.trader())).place_order(order, confirm=WAIT)
  with pytest.raises(ValueError, match='already that of another order'):
    await (await ready(venue.trader(), ETH)).place_order(sell('0.5', '2000', 'a'))
  assert len(venue.node.accepted) == 1


async def test_the_look_back_is_10000_blocks(venue: Venue):
  """The widest search of many nodes, both ends included."""
  venue.node.log_range = 10_000
  await (await ready(venue.trader())).place_order(buy(client_order_id='a'))
  assert len(venue.node.accepted) == 1


@pytest.mark.parametrize('mining', [True, False], ids=['mined', 'on its way'])
async def test_a_restart(venue: Venue, mining: bool):
  """A new client under the same id never sends a second order that runs too."""
  venue.node.mining = mining
  await (await ready(venue.trader())).place_order(buy(client_order_id='a'))
  found = await ready(venue.trader())
  if mining:
    response = await found.place_order(buy(client_order_id='a'), confirm=WAIT)
    assert response.filled_qty and len(venue.node.accepted) == 1
    with pytest.raises(ValueError, match='already that of'):
      await found.place_order(buy('0.002', client_order_id='a'))
  else:
    await found.place_order(buy(client_order_id='a'))
    assert nonces(venue) == [7, 7]
    venue.node.mining = True
    await found.open_orders()
  assert len(venue.node.receipts) == 1


async def test_a_restart_after_an_order_that_was_not_sent(venue: Venue):
  """It is not on the chain: it is signed and sent."""
  venue.node.drop = True
  with pytest.raises(NetworkError):
    await (await ready(venue.trader())).place_order(buy(client_order_id='a'))
  venue.node.drop = False
  found = await ready(venue.trader())
  await found.place_order(buy(client_order_id='a'), confirm=WAIT)
  assert len(venue.node.trades) == 1


async def test_a_node_that_cannot_look_back(venue: Venue):
  """A named order is not sent blindly; one without a name has nothing to look for."""
  venue.node.log_range = 100
  found = await ready(venue.trader())
  with pytest.raises(ApiError, match='eth_getLogs'):
    await found.place_order(buy(client_order_id='a'))
  assert not venue.node.sent
  await found.place_order(buy(), confirm=WAIT)
  assert len(venue.node.trades) == 1


async def test_a_look_back_goes_on_after_an_error(venue: Venue):
  """A node that limits its calls is not asked again for what it said."""
  before = await ready(venue.trader())
  for id in 'abc':
    await before.place_order(buy(client_order_id=id), confirm=WAIT)
  found = await ready(venue.trader())
  venue.node.lookups = 2
  with pytest.raises(NetworkError):
    await found.place_order(buy(client_order_id='c'))
  venue.node.lookups = 1
  await found.place_order(buy(client_order_id='c'), confirm=WAIT)
  assert len(venue.node.accepted) == 3


async def test_a_nonce_taken_by_another_client(venue: Venue):
  """The order is refused; placed again, it goes with the next number."""
  found = await ready(venue.trader())
  await found.place_order(buy(), confirm=WAIT)
  await (await ready(venue.trader())).place_order(
    buy(client_order_id='x'), confirm=WAIT
  )
  with pytest.raises(OrderRejected, match='nonce too low'):
    await found.place_order(buy('0.002'))
  await found.place_order(buy(client_order_id='x'), confirm=WAIT)
  assert len(venue.node.trades) == 2
  await found.place_order(buy('0.002', client_order_id='a'), confirm=WAIT)
  assert len(venue.node.trades) == 3
