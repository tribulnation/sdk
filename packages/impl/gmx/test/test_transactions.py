"""Orders and cancels that the wallet sends itself, through the node: what is sent, that no
order is placed twice, and that a close needs neither GMX's API nor USDC."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest
from tribulnation.gmx.market import lookup
from tribulnation.gmx.market.markets import GMXPerpMarket
from tribulnation.sdk.core import (
  ApiError,
  LeverageNotSet,
  NetworkError,
  OrderNotFound,
  OrderRejected,
)
from tribulnation.sdk.market import Order, Settings

from .conftest import ETH, PEPE, Venue
from .node import CREATE_ORDER, GWEI, SEND_TOKENS, SEND_WNT, Node
from .test_orders import SOON, STATUS, SUBMIT, held, order, resting
from .wallet import KEY, USD, WETH, Wallet, error_data, key_of

RPC = Settings(gmx={'route': 'rpc'})
REDUCE = Settings(gmx={'route': 'rpc', 'reduce_only': True})
FEE = 15_000_000 * GWEI // 50
"""The execution fee at the node's gas price."""
FIRST, SECOND = key_of(107), key_of(108)
"""The keys of the orders that the node's first two transactions make."""


def refuse_the_api(venue: Venue):
  """Let every call to GMX's API go without an answer. The oracle and the indexer are
  other servers."""
  for path in ('markets', 'markets/config', 'markets/tickers', 'tokens', 'pairs'):
    venue.failing[f'GET /v1/{path}'] = 0
  for path in ('balances/wallet', 'allowances', 'trades'):
    venue.failing[f'GET /v1/{path}'] = 0
  for path in ('prepare', 'cancel/prepare', 'status', 'submit'):
    venue.failing[f'POST /v2/orders/txns/{path}'] = 0


def started_earlier(eth: GMXPerpMarket, *, minutes: int) -> GMXPerpMarket:
  """The same market of a client that started some minutes before."""
  started = eth.shared.started - timedelta(minutes=minutes)
  return replace(eth, shared=replace(eth.shared, started=started))


@asynccontextmanager
async def restarted(venue: Venue, *, minutes: int = 2) -> AsyncIterator[GMXPerpMarket]:
  """ETH/USD in a new client that started some minutes ago."""
  async with venue.market(private_key=KEY) as gmx:
    eth = await gmx.perp.market(ETH)
    eth = started_earlier(eth, minutes=minutes)
    await eth.set_leverage(Decimal(5))
    yield eth


async def test_an_open(trader: GMXPerpMarket, wallet: Wallet, node: Node):
  """One transaction pays the fee and the collateral and makes the order. GMX's API is
  given nothing, and no USDC goes to fees."""
  response = await trader.place_order(order('0.05'), settings=RPC, confirm=SOON)
  assert (response.id, response.filled_qty) == (FIRST, Decimal('0.05'))
  assert wallet.submissions == []
  sent = node.sent
  assert (sent.nonce, sent.value) == (7, FEE)
  assert list(sent.calls) == [SEND_WNT, SEND_TOKENS, CREATE_ORDER]
  assert int.from_bytes(sent.calls[SEND_WNT][-32:]) == FEE
  assert int.from_bytes(sent.calls[SEND_TOKENS][-32:]) == 16_048_000


@pytest.mark.parametrize(
  ('market', 'qty', 'price', 'signed'),
  [
    (ETH, '0.05', '1616.1234567890123', 1616123456789012),
    (PEPE, '-10000000', '0.0000038765432', 3876544),
  ],
)
async def test_the_callers_price_is_signed(
  venue: Venue, wallet: Wallet, market: str, qty: str, price: str, signed: int
):
  """The same limit as by the other route."""
  wallet.keeper = 'waits'
  wallet.read_error = {'code': -32000, 'message': 'no answer'}
  async with venue.market(private_key=KEY) as gmx:
    on = await gmx.perp.market(market)
    await on.set_leverage(Decimal(5))
    await on.place_order(order(qty, price), settings=RPC)
  assert wallet.orders[0].acceptable == signed
  assert market == f'arbitrum-usdc:{wallet.orders[0].market}'


async def test_a_close_without_the_api_or_usdc(
  venue: Venue, wallet: Wallet, node: Node
):
  """From a client that never reached the API: the market, the position, the prices and the
  fee come from the chain and the oracle, and the wallet pays ETH only."""
  refuse_the_api(venue)
  wallet.usdc = wallet.allowance = 0
  position = held()
  wallet.positions, usd = [position], position.usd
  async with venue.market(private_key=KEY) as gmx:
    eth = await gmx.perp.market(ETH)
    size = (await eth.perp_position()).size
    settings = REDUCE
    closed = await eth.place_order(order(str(-size)), settings=settings, confirm=SOON)
  assert (closed.id, closed.filled_qty) == (FIRST, size)
  assert wallet.positions == []
  assert int(str(wallet.events[0]['sizeDeltaUsd'])) == usd
  assert list(node.sent.calls) == [SEND_WNT, CREATE_ORDER]
  calls = {call for call, _ in venue.calls}
  assert not any('/v2/' in call for call in calls)


async def test_an_open_needs_the_api(venue: Venue, trader: GMXPerpMarket, node: Node):
  """For the room in the market and the wallet's USDC."""
  refuse_the_api(venue)
  with pytest.raises(ApiError, match='Nothing was sent'):
    await trader.place_order(order('0.05'), settings=RPC)
  assert node.sends == []


@pytest.mark.parametrize('lost', [False, True])
async def test_the_api_route_never_changes_by_itself(
  venue: Venue, trader: GMXPerpMarket, wallet: Wallet, node: Node, lost: bool
):
  """Neither when the API is down nor on the retry of an order that it may have taken, even
  one that asks for the other route."""
  wallet.positions = [held()]
  wallet.arrives = False
  venue.failing[SUBMIT] = 0
  placing = order('-0.05', id='mine')
  with pytest.raises(NetworkError):
    await trader.place_order(placing)
  settings = RPC if lost else Settings()
  with pytest.raises(NetworkError):
    await trader.place_order(placing, settings=settings)
  assert node.sends == []


async def test_a_lost_reply_is_no_second_order(
  trader: GMXPerpMarket, wallet: Wallet, node: Node
):
  """The node took it and said otherwise: its receipt tells."""
  node.loses_reply = True
  placing = order('0.05', id='mine')
  first = await trader.place_order(placing, settings=RPC, confirm=SOON)
  again = await trader.place_order(placing, settings=RPC, confirm=SOON)
  assert first.id == again.id == FIRST
  assert node.nonce == 8 and node.sent
  assert [position.usd for position in wallet.positions] == [80 * USD]


@pytest.mark.parametrize('route', ['rpc', 'api'])
async def test_the_same_bytes_are_sent_again(
  trader: GMXPerpMarket, wallet: Wallet, node: Node, route: str
):
  """In the same client, whatever route the retry names."""
  node.mines = False
  placing = order('0.05', id='mine')
  with pytest.raises(NetworkError, match='may still execute'):
    await trader.place_order(placing, settings=RPC)
  node.mines = True
  settings = RPC if route == 'rpc' else Settings()
  found = await trader.place_order(placing, settings=settings, confirm=SOON)
  assert found.id == FIRST and node.sent and wallet.submissions == []


@pytest.mark.parametrize('route', ['rpc', 'api'])
async def test_a_restart_finds_the_order(
  venue: Venue, trader: GMXPerpMarket, wallet: Wallet, node: Node, route: str
):
  """From the chain's events: GMX's API does not know it."""
  placing = order('0.05', id='mine')
  await trader.place_order(placing, settings=RPC, confirm=SOON)
  async with restarted(venue) as eth:
    settings = RPC if route == 'rpc' else Settings()
    found = await eth.place_order(placing, settings=settings, confirm=SOON)
    with pytest.raises(ValueError, match='already that of another'):
      await eth.place_order(order('0.06', id='mine'), settings=settings)
  assert (found.id, found.filled_qty) == (FIRST, Decimal('0.05'))
  assert len(node.sends) == 1 and wallet.submissions == []


async def test_a_restart_before_it_was_mined(
  venue: Venue, trader: GMXPerpMarket, wallet: Wallet, node: Node
):
  """The new client cannot see it, and takes its number: only one of the two is executed,
  whichever comes first."""
  node.mines = False
  placing = order('0.05', id='mine')
  with pytest.raises(NetworkError):
    await trader.place_order(placing, settings=RPC)
  first = node.sent
  node.mines, node.gas_price = True, node.gas_price * 2  # Else the same bytes.
  async with restarted(venue) as eth:
    found = await eth.place_order(placing, settings=RPC, confirm=SOON)
  assert found.id == FIRST and node.sends[-1].raw != first.raw
  assert node.sends[-1].nonce == first.nonce
  node.mine(first)
  assert len(wallet.events) == 2 and node.nonce == 8


async def test_the_first_is_mined_while_the_retry_is_signed(
  venue: Venue, trader: GMXPerpMarket, wallet: Wallet, node: Node
):
  """After the new client looked for it: the second cannot be mined, and the outcome stays
  unknown until it is looked for again."""
  node.mines = False
  placing = order('0.05', id='mine')
  with pytest.raises(NetworkError):
    await trader.place_order(placing, settings=RPC)
  first = node.sent
  async with restarted(venue) as eth:
    with pytest.raises(NetworkError):
      await eth.place_order(placing, settings=RPC)
  node.mines = True
  node.mine(first)
  for row in node.sends:
    node.mine(row)
  assert [position.usd for position in wallet.positions] == [80 * USD]
  async with restarted(venue) as eth:
    found = await eth.place_order(placing, settings=RPC, confirm=SOON)
  assert found.id == FIRST


async def test_an_order_that_lost_its_number(
  trader: GMXPerpMarket, wallet: Wallet, node: Node
):
  """Another transaction of the wallet was mined with it: the order is dead, but only once
  every node would have shown its receipt."""
  node.mines = False
  placing = order('0.05', id='mine')
  with pytest.raises(NetworkError):
    await trader.place_order(placing, settings=RPC)
  node.nonce += 1
  with pytest.raises(NetworkError):
    await trader.place_order(placing, settings=RPC)
  sent = trader.shared.sent['mine']
  assert sent.passed is not None
  sent.passed -= timedelta(minutes=1)
  with pytest.raises(OrderRejected, match='nothing filled'):
    await trader.place_order(placing, settings=RPC)
  node.mines = True
  await trader.place_order(order('0.05', id='another'), settings=RPC, confirm=SOON)
  assert [position.usd for position in wallet.positions] == [80 * USD]


async def test_an_order_in_flight_leaves_its_number(
  trader: GMXPerpMarket, wallet: Wallet, node: Node
):
  """So it does not keep a close waiting: at most one of them is executed. The other route
  gives no such proof, and waits."""
  wallet.positions = [held()]
  node.mines = False
  with pytest.raises(NetworkError):
    await trader.place_order(order('0.05', id='mine'), settings=RPC)
  with pytest.raises(ApiError, match='unresolved'):
    await trader.place_order(order('-1'))
  node.mines = True
  await trader.place_order(order('-1'), settings=RPC, confirm=SOON)
  assert wallet.positions == []
  assert [row.nonce for row in (node.sends[0], node.sends[-1])] == [7, 7]


async def test_a_reverted_transaction(
  trader: GMXPerpMarket, wallet: Wallet, node: Node
):
  """It made no order."""
  node.reverts = True
  with pytest.raises(OrderRejected, match='reverted'):
    await trader.place_order(order('0.05', id='mine'), settings=RPC)
  assert wallet.events == []
  node.reverts = False
  await trader.place_order(order('0.05'), settings=RPC, confirm=SOON)


async def test_the_api_down_after_a_restart(
  venue: Venue, trader: GMXPerpMarket, wallet: Wallet, node: Node
):
  """An order that an earlier client gave to it can still get on the chain, for a while."""
  wallet.positions = [held()]
  async with restarted(venue, minutes=0) as eth:
    refuse_the_api(venue)
    with pytest.raises(NetworkError, match='Try again then'):
      await eth.place_order(order('-1', id='mine'), settings=RPC)
    assert node.sends == []
    eth = started_earlier(eth, minutes=2)
    await eth.place_order(order('-1', id='mine'), settings=RPC, confirm=SOON)
  assert wallet.positions == []


@pytest.mark.parametrize('route', ['rpc', 'api'])
async def test_a_node_without_past_events(
  trader: GMXPerpMarket, wallet: Wallet, node: Node, route: str
):
  """A named order may be there already: nothing is sent. One without an ID has no earlier
  call."""
  node.keeps_logs = False
  settings = RPC if route == 'rpc' else Settings()
  with pytest.raises(NetworkError, match='Use a node that does'):
    await trader.place_order(order('0.05', id='mine'), settings=settings)
  assert node.sends == [] and wallet.submissions == []
  await trader.place_order(order('0.05'), settings=settings, confirm=SOON)


async def test_a_node_behind_is_asked_again(trader: GMXPerpMarket, node: Node):
  """It does not have the block that another one gave."""
  node.ahead = 2
  await trader.place_order(order('0.05', id='mine'), settings=RPC, confirm=SOON)
  assert node.sent.nonce == 7


@pytest.mark.parametrize('case', ['fee', 'eth', 'close', 'contract', 'usdc', 'price'])
async def test_refused_before_sending(
  trader: GMXPerpMarket, wallet: Wallet, node: Node, case: str
):
  """The same limits as by the other route, and enough ETH, for the later close too."""
  price, match = None, 'Nothing was sent'
  if case == 'fee':
    node.gas_price, match = 3 * GWEI // 25, 'max_order_fee of 2'
  elif case == 'eth':
    node.eth, match = FEE, 'and the later close'
  elif case == 'close':
    node.eth, match = 2 * FEE, 'and the later close'
  elif case == 'contract':
    node.estimate_error = error_data('InsufficientExecutionFee(uint256,uint256)', 2, 1)
    match = 'InsufficientExecutionFee'
  elif case == 'usdc':
    wallet.usdc = 16_000_000
  else:
    price, match = '1599', 'would fill at 1600 now'
  with pytest.raises(OrderRejected, match=match):
    await trader.place_order(order('0.05', price, id='mine'), settings=RPC)
  assert node.sends == [] and trader.shared.sent == {}


async def test_only_collateral_in_usdc(trader: GMXPerpMarket, wallet: Wallet):
  """The wallet needs no more of it for an open."""
  wallet.usdc = wallet.allowance = 16_048_000
  await trader.place_order(order('0.05'), settings=RPC, confirm=SOON)


async def test_reduce_only_and_leverage(venue: Venue, node: Node):
  """As by the other route."""
  async with venue.market(private_key=KEY) as gmx:
    eth = await gmx.perp.market(ETH)
    with pytest.raises(OrderRejected, match='no position to reduce'):
      await eth.place_order(order('-0.05'), settings=REDUCE)
    with pytest.raises(LeverageNotSet):
      await eth.place_order(order('0.05'), settings=RPC)
  assert node.sends == []


async def test_a_cancelled_order(trader: GMXPerpMarket, wallet: Wallet):
  """By a keeper, for its price."""
  wallet.keeper = 'cancels'
  with pytest.raises(OrderRejected, match='OrderNotFulfillable'):
    await trader.place_order(order('0.05'), settings=RPC, confirm=SOON)


async def test_an_unknown_route(trader: GMXPerpMarket, node: Node):
  """Not taken for the default."""
  settings: Settings = {'gmx': {'route': 'node'}}  # pyright: ignore[reportAssignmentType]
  with pytest.raises(ValueError, match="'api' or 'rpc'"):
    await trader.place_order(order('0.05'), settings=settings)
  with pytest.raises(ValueError, match="'api' or 'rpc'"):
    await trader.cancel_order(key_of(5), settings=settings)
  assert node.sends == []


async def test_a_cancel_without_the_api(venue: Venue, wallet: Wallet, node: Node):
  """It costs gas only."""
  refuse_the_api(venue)
  wallet.orders, wallet.keeper = [resting(5)], 'cancels'
  async with venue.market(private_key=KEY) as gmx:
    eth = await gmx.perp.market(ETH)
    await eth.cancel_order(key_of(5), settings=RPC)
  assert node.sent.value == 0 and node.sent.data.endswith(key_of(5)[2:])


async def test_cancel_open_orders(trader: GMXPerpMarket, wallet: Wallet, node: Node):
  """Each in its own transaction, one after the other."""
  wallet.orders, wallet.keeper = [resting(5), resting(6)], 'cancels'
  await trader.cancel_open_orders(settings=RPC)
  assert wallet.orders == [] and [sent.nonce for sent in node.sends] == [7, 8]


async def test_a_refused_cancel(trader: GMXPerpMarket, wallet: Wallet, node: Node):
  """Not `OrderRejected`: the order is still open."""
  wallet.orders, node.eth = [resting(5)], 0
  with pytest.raises(ApiError, match='was not sent') as caught:
    await trader.cancel_order(key_of(5), settings=RPC)
  assert not isinstance(caught.value, OrderRejected) and node.sends == []


async def test_status_is_asked_while_the_client_is_new(
  venue: Venue, trader: GMXPerpMarket, node: Node
):
  """An order that the API still has is followed, not placed by the other route."""
  await trader.place_order(order('0.05', id='mine'), confirm=SOON)
  async with restarted(venue, minutes=0) as eth:
    found = await eth.place_order(order('0.05', id='mine'), settings=RPC, confirm=SOON)
  assert found.id == key_of(1) and node.sends == []
  assert venue.requests(STATUS)


async def lose(eth: GMXPerpMarket, node: Node, placing: Order, *, settings: Settings):
  """Place an order whose transaction stays on its way."""
  node.mines = False
  with pytest.raises(NetworkError):
    await eth.place_order(placing, settings=settings)
  node.mines = True


async def test_the_retry_lost_its_number_to_the_first(
  venue: Venue, trader: GMXPerpMarket, wallet: Wallet, node: Node
):
  """The order filled: the retry returns it, and never says that nothing did."""
  placing = order('0.05', id='mine')
  await lose(trader, node, placing, settings=RPC)
  first = node.sent
  node.gas_price *= 2  # Else the retry has the same bytes.
  async with restarted(venue) as eth:
    await lose(eth, node, placing, settings=RPC)
    node.mine(first)
    found = await eth.place_order(placing, settings=RPC, confirm=SOON)
  assert (found.id, found.filled_qty) == (FIRST, Decimal('0.05'))
  assert [position.usd for position in wallet.positions] == [80 * USD]


async def test_a_first_close_mined_during_the_retry(
  venue: Venue, trader: GMXPerpMarket, wallet: Wallet, node: Node
):
  """It left nothing to reduce: that is no refusal of the order."""
  wallet.positions = [held()]
  placing = order('-1', id='mine')
  await lose(trader, node, placing, settings=REDUCE)
  first = node.sent
  async with restarted(venue) as eth:
    wallet.before_positions = lambda: node.mine(first)
    found = await eth.place_order(placing, settings=REDUCE, confirm=SOON)
  assert found.id == FIRST and wallet.positions == [] and len(node.sends) == 1


async def test_a_node_behind_the_last_transaction(
  trader: GMXPerpMarket, wallet: Wallet, node: Node
):
  """It would give a number already used. Nothing is sent."""
  await trader.place_order(order('0.05'), settings=RPC, confirm=SOON)
  node.behind = 1
  with pytest.raises(ApiError, match='Nothing was sent'):
    await trader.place_order(order('-1'), settings=RPC)
  node.behind = 0
  await trader.place_order(order('-1'), settings=RPC, confirm=SOON)
  assert wallet.positions == []


@pytest.mark.parametrize('route', ['rpc', 'api'])
async def test_events_that_the_node_leaves_out(
  venue: Venue, trader: GMXPerpMarket, wallet: Wallet, node: Node, route: str
):
  """Without an error: only the wallet's count tells that something is missing."""
  placing = order('0.05', id='mine')
  await trader.place_order(placing, settings=RPC, confirm=SOON)
  node.shows_logs_until = node.block - 1
  settings = RPC if route == 'rpc' else Settings()
  async with restarted(venue) as eth:
    with pytest.raises(NetworkError, match='in the past 30 seconds'):
      await eth.place_order(placing, settings=settings)
    node.shows_logs_until = None
    found = await eth.place_order(placing, settings=settings, confirm=SOON)
  assert found.id == FIRST and [p.usd for p in wallet.positions] == [80 * USD]


async def test_an_old_order_of_the_api(
  venue: Venue, trader: GMXPerpMarket, wallet: Wallet, node: Node
):
  """No longer in the events, and still known to GMX: not placed again by the node."""
  await trader.place_order(order('0.05', id='mine'), confirm=SOON)
  async with restarted(venue) as eth:
    found = await eth.place_order(order('0.05', id='mine'), settings=RPC, confirm=SOON)
  assert found.id == key_of(1) and node.sends == []
  assert [position.usd for position in wallet.positions] == [80 * USD]


async def test_a_cancel_of_an_order_that_just_ended(
  trader: GMXPerpMarket, wallet: Wallet, node: Node
):
  """The contract refuses it. The order is not open any more."""
  wallet.orders, wallet.keeper = [resting(5)], 'cancels'
  node.estimate_error = error_data('OrderNotFound(bytes32)', b'\x05' * 32)
  node.before_estimate = lambda: wallet.end(key_of(5))
  with pytest.raises(OrderNotFound):
    await trader.cancel_order(key_of(5), settings=RPC)


async def test_a_cancel_that_reverted(
  trader: GMXPerpMarket, wallet: Wallet, node: Node
):
  """Known at once: the order is still open."""
  wallet.orders, node.reverts = [resting(5)], True
  with pytest.raises(ApiError, match='reverted'):
    await trader.cancel_order(key_of(5), settings=RPC)


async def test_a_market_that_is_new(trader: GMXPerpMarket, wallet: Wallet):
  """The chain's list is read again for it."""
  new = wallet.markets.pop(1)
  eth, pepe = (id.partition(':')[2] for id in (ETH, PEPE))
  await trader.shared.chain_pool(eth)
  wallet.markets.append(new)
  assert (await trader.shared.chain_pool(pepe)).address == new[0]


async def test_the_prices_after_a_wait(
  trader: GMXPerpMarket, wallet: Wallet, monkeypatch: pytest.MonkeyPatch
):
  """An order is sized at the price after the earlier one ended, not before."""
  monkeypatch.setattr(lookup, 'SETTLE_WAIT', 10.0)
  wallet.keeper = 'waits'
  await trader.place_order(order('0.05'), settings=RPC)

  def end_first():
    """Let the first one fill, at a price that moves, once the second waits for it."""
    wallet.before_positions = None
    wallet.prices[WETH] = 1610 * 10**12
    wallet.keeper = 'executes'
    wallet.end(FIRST)

  wallet.before_positions = end_first
  await trader.place_order(order('0.05'), settings=RPC)
  assert wallet.events[-2]['sizeDeltaUsd'] == str(1610 * USD // 20)


async def test_a_later_transaction_does_not_hide_the_first(
  venue: Venue, trader: GMXPerpMarket, wallet: Wallet, node: Node
):
  """The new client sent the second one only: the first is still unexplained."""
  placing = order('0.05', id='mine')
  await trader.place_order(placing, settings=RPC, confirm=SOON)
  node.shows_logs_until = node.block - 1
  async with restarted(venue) as eth:
    wallet.orders, wallet.keeper = [resting(5)], 'cancels'
    await eth.cancel_order(key_of(5), settings=RPC)
    with pytest.raises(NetworkError, match='in the past 30 seconds'):
      await eth.place_order(placing, settings=RPC)
  assert [position.usd for position in wallet.positions] == [80 * USD]


async def test_a_refused_retry_while_the_first_waits(
  venue: Venue, trader: GMXPerpMarket, wallet: Wallet, node: Node
):
  """Not `OrderRejected`: the first one can still execute."""
  placing = order('0.05', id='mine')
  await lose(trader, node, placing, settings=RPC)
  first = node.sent
  node.waiting, node.eth = 1, 0
  async with restarted(venue) as eth:
    with pytest.raises(NetworkError, match='waits to be mined'):
      await eth.place_order(placing, settings=RPC)
    node.waiting = 0
    node.mine(first)
    found = await eth.place_order(placing, settings=RPC, confirm=SOON)
  assert found.id == FIRST and len(wallet.positions) == 1
