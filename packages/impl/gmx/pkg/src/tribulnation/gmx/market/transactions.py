"""The other route of an order or a cancel: the wallet's own transaction, sent through the
node of `rpc_url` and paid in ETH. GMX's API has no part in it.

The chain executes one transaction for each of the wallet's numbers, and that is what keeps
an order from being placed twice. Each is signed with the number that follows those mined by
some block, and only once the wallet's orders up to that block do not have the order's mark.
So an earlier transaction for the same order was either mined by then, and is found, or can
only be mined in place of the new one.
"""

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from eth_account.typed_transactions.typed_transaction import TypedTransaction
from hexbytes import HexBytes
from typing_extensions import Awaitable, Callable, Mapping, Sequence, TypeVar
from typed_core.validation import validator
from typed_gmx.core import ApiError as ClientApiError
from typed_gmx.core.node import parse_quantity
from typed_gmx.core.transactions import Log, SignedTransaction
from typed_gmx.schemas import PriceRange, Transaction
from tribulnation.sdk.core import ApiError, Error, NetworkError, OrderRejected

from ..core import Shared, wrap_exceptions
from ..network import USD_DECIMALS, Pool, scaled
from ..sent import ID_MARK, LAG, NEVER, Numbered, Placement, Sent
from . import prepare
from .prepare import Change

log = logging.getLogger(__name__)

T = TypeVar('T')

ORDER_CREATED = '0xa7427759bfd3b941f14e687e129519da3c9b0046c5b9aaa290bb1dede63753b3'
"""The event of a new order: the hash of `OrderCreated`."""
LOOKBACK = 345_600
"""How many blocks back an earlier order is looked for: a day of Arbitrum's."""
HEAD_TRIES = 5
"""Reads at a block, before giving up: behind one URL, a node can be behind another."""
POLL = 0.5
"""Seconds between two looks at a transaction."""
MINE_WAIT = 20.0
"""Seconds a transaction may take to be mined, normally under one."""
WEI = 18
"""Decimals of ETH."""

LOGS = validator(list[Log])


@dataclass(frozen=True, kw_only=True)
class Slot:
  """The number the wallet's next transaction takes."""

  nonce: int
  block: int
  """How many of the wallet's transactions were mined by this block."""


async def at_head(read: Callable[[], Awaitable[T]]) -> T:
  """A read that names a recent block, which some node may not have yet."""
  for _ in range(HEAD_TRIES - 1):
    try:
      return await read()
    except ApiError as error:
      log.debug('A node refused a read, trying again: %s', error)
      await asyncio.sleep(POLL)
  return await read()


async def last_block(shared: Shared) -> int:
  """The number of the last block the node has."""
  node = shared.client.transactions.node

  async def read() -> int:
    """Ask the node."""
    return parse_quantity(await node.call('eth_blockNumber'))

  return await shared.call(read)


async def next_slot(shared: Shared) -> Slot:
  """The wallet's next number, from the transactions already mined: never after one that is
  still on its way."""
  block = await last_block(shared)
  count = shared.client.transactions.nonce
  nonce = await at_head(lambda: shared.call(lambda: count(block=block)))
  return Slot(nonce=nonce, block=block)


async def past_orders(shared: Shared, *, until: int) -> Mapping[str, str]:
  """The orders the wallet made in the day before a block, by either route: their keys, by
  request ID."""
  wallet = '0x' + shared.require_address()[2:].lower().rjust(64, '0')
  asked: dict[str, object] = {
    'address': shared.network.event_emitter,
    'topics': [None, ORDER_CREATED, None, wallet],
    'fromBlock': hex(max(0, until - LOOKBACK)),
    'toBlock': hex(until),
  }

  async def read() -> list[Log]:
    """Ask the node. It refuses a block it does not have."""
    return LOGS.python(await shared.client.transactions.node.call('eth_getLogs', asked))

  try:
    rows = await at_head(lambda: shared.call(read))
  except ApiError as error:
    raise ApiError(
      'The node of `rpc_url` did not list the events of the past day, which tell '
      f'whether the order was already placed ({error}). Use a node that does'
    ) from error
  mark = ID_MARK.removeprefix('0x')
  orders: dict[str, str] = {}
  for row in rows:
    data = row['data'].removeprefix('0x')
    for word in (data[i : i + 64] for i in range(0, len(data), 64)):
      if word.startswith(mark):
        orders[word.removeprefix(mark)[:32]] = row['topics'][2]
  return orders


async def execution_fee(shared: Shared) -> int:
  """What to pay for the execution of an order, in wei, at the node's gas price."""

  async def read() -> int:
    """Ask the node."""
    return parse_quantity(await shared.client.transactions.node.call('eth_gasPrice'))

  return shared.network.execution_gas * await shared.call(read)


async def sign_order(
  shared: Shared,
  pool: Pool,
  placement: Placement,
  change: Change,
  *,
  acceptable: int,
  execution: int,
  slot: Slot,
  prices: Mapping[str, PriceRange],
) -> Sent:
  """Sign an order as a transaction of the wallet.

  Raises:
    OrderRejected: GMX's contracts would refuse it, its cost is over the cap, or the wallet
      cannot pay.
    ApiError: A read failed.
  """
  request_id = placement.request_id(shared.require_key())
  router = shared.client.contracts.exchange_router
  vault = shared.client.deployment.contracts['OrderVault']
  params = prepare.order_params(
    shared, pool, change, acceptable=acceptable, execution=execution
  )
  params['dataList'] = [(ID_MARK + request_id).ljust(66, '0')]

  async def build() -> Transaction:
    """The fee, the collateral and the order, in one transaction."""
    calls = [await router.send_wnt(vault, amount=execution)]
    if change.pay:
      calls.append(
        await router.send_tokens(
          token=pool.short_token, receiver=vault, amount=change.pay
        )
      )
    calls.append(await router.create_order(params))
    return await router.multicall([call['data'] for call in calls], value=execution)

  transaction = await sign(
    shared,
    await shared.call(build),
    slot=slot,
    weth=prices.get(shared.network.weth),
    opens=change.type == prepare.INCREASE,
  )
  return Sent(
    placement=placement, request_id=request_id, transaction=transaction, deadline=NEVER
  )


async def sign(
  shared: Shared,
  transaction: Transaction,
  *,
  slot: Slot,
  weth: PriceRange | None,
  opens: bool,
) -> Numbered:
  """Sign a transaction once its cost is known to be under `max_order_fee`, and the wallet
  to have the ETH; for an open, also that of the later close. The node runs it first.

  Raises:
    OrderRejected: Neither, or GMX's contracts would refuse it.
    ApiError: There is no price of ETH, or the node refused a read.
  """
  if weth is None:
    raise ApiError('GMX has no price for WETH now. Nothing was sent')
  client = shared.client.transactions
  times, uses = (2, 'it and the later close') if opens else (1, 'it')

  async def balance() -> int:
    """The wallet's ETH, in wei."""
    address = shared.require_key()
    return parse_quantity(
      await client.node.call('eth_getBalance', address, hex(slot.block))
    )

  held = await at_head(lambda: shared.call(balance))
  check_eth(held, times * transaction['value'], uses=uses)
  try:
    signed = await shared.call(lambda: client.sign(transaction, nonce=slot.nonce))
  except ApiError as error:
    cause = error.__cause__
    if isinstance(cause, ClientApiError) and isinstance(cause.code, str):
      raise OrderRejected(
        f"GMX's contracts would refuse it: {error}. Nothing was sent"
      ) from error
    raise
  cost = transaction['value'] + most_gas(signed)
  usd = scaled(cost * weth['max'], USD_DECIMALS)
  if usd > shared.max_order_fee:
    raise OrderRejected(
      f'It can cost {scaled(cost, WEI)} ETH, {usd:.2f} USD, to send and execute, over the '
      f'max_order_fee of {shared.max_order_fee}. Nothing was sent'
    )
  check_eth(held, times * cost, uses=uses)
  return Numbered(signed=signed, nonce=slot.nonce)


def most_gas(signed: SignedTransaction) -> int:
  """The most a transaction can pay for its own gas, in wei."""
  fields = TypedTransaction.from_bytes(HexBytes(signed.raw)).as_dict()
  return fields['gas'] * fields['maxFeePerGas']


def check_eth(held: int, need: int, *, uses: str):
  """Check the wallet's ETH, in wei.

  Raises:
    OrderRejected: It falls short.
  """
  if held < need:
    raise OrderRejected(
      f'The wallet needs {scaled(need, WEI)} ETH to send and execute {uses}, and holds '
      f'{scaled(held, WEI)}. Nothing was sent'
    )


async def mine(shared: Shared, signed: SignedTransaction) -> str | None:
  """Send a transaction until it is mined, whatever it did. `None` then, else what the node
  last said: it may still be mined. The node can answer after it took it, and forget it."""
  loop = asyncio.get_running_loop()
  end = loop.time() + MINE_WAIT
  problem, taken = 'the node does not show it', False
  while True:
    try:
      if not taken:
        await shared.send(signed)
        taken = True
    except Error as error:
      log.warning('Whether the node took %s is unknown: %s', signed.hash, error)
      problem = str(error)
    try:
      receipt = await shared.call(
        lambda: shared.client.transactions.receipt(signed.hash)
      )
      if receipt is not None:
        return None
    except Error as error:
      log.warning('%s was not looked up, trying again: %s', signed.hash, error)
      problem = str(error)
    if loop.time() > end:
      return problem
    await asyncio.sleep(POLL)


async def deliver(shared: Shared, sent: Sent, transaction: Numbered) -> str:
  """Send an order until it is on the chain, and return its key.

  Raises:
    OrderRejected: It never got there, and cannot any more.
    NetworkError: It is not there as far as the node shows, and may still get there.
  """
  problem = None
  if sent.key is None and sent.dead is None:
    problem = await mine(shared, transaction.signed)
    try:
      await follow(shared, sent, transaction)
    except Error as error:
      problem = str(error)
  if sent.key is not None:
    shared.forget_account()
    return sent.key
  if sent.dead is not None:
    raise OrderRejected(f'{sent} was not placed, nothing filled: {sent.dead}')
  raise NetworkError(
    f'Whether {sent} was placed is unknown, and it may still execute: {problem}. Place it '
    'again with the same client_order_id to look for it'
  )


@wrap_exceptions
async def follow(shared: Shared, sent: Sent, transaction: Numbered):
  """Look once for what a transaction did: the order's key, or why there is none."""
  client, hash = shared.client.transactions, transaction.signed.hash
  receipt = await shared.call(lambda: client.receipt(hash))
  now = datetime.now(timezone.utc)
  if receipt is None:
    slot = await next_slot(shared)
    if slot.nonce > transaction.nonce:
      sent.passed = sent.passed or now
      if now - sent.passed > LAG:  # Every node would have the receipt.
        sent.dead = 'another transaction of the wallet took its place'
  elif receipt['status'] != '0x1':
    sent.dead = 'its transaction reverted, so only its gas was paid'
  else:
    emitter = shared.network.event_emitter.lower()
    [created] = [
      row
      for row in receipt['logs']
      if row['address'].lower() == emitter and row['topics'][1:2] == [ORDER_CREATED]
    ]
    sent.key, sent.deadline = created['topics'][2], now


async def send_cancel(shared: Shared, id: str):
  """Ask GMX's contract to cancel a limit or stop order, and wait until it has the request.

  Raises:
    ApiError: Nothing was sent, or the contract refused: the order may still be open.
  """
  router = shared.client.contracts.order_change_router
  async with shared.sending:
    slot, prices = await asyncio.gather(next_slot(shared), shared.prices())
    try:
      transaction = await sign(
        shared,
        await shared.call(lambda: router.cancel_order(id)),
        slot=slot,
        weth=prices.get(shared.network.weth),
        opens=False,
      )
    except OrderRejected as error:  # Of the cancel: the order is still open.
      raise ApiError('The cancel was not sent', *error.args) from error
    problem = await mine(shared, transaction.signed)
  if problem is not None:
    log.warning('Whether the cancel of %s was mined is unknown: %s', id, problem)
