"""What the chain has of the wallet's own transactions and orders, read from the node."""

import asyncio
import logging
from dataclasses import dataclass

from typing_extensions import Awaitable, Callable, Mapping, TypeVar
from typed_core.validation import validator
from typed_gmx.core.node import parse_quantity
from typed_gmx.core.transactions import Log
from tribulnation.sdk.core import ApiError

from ..core import Shared
from ..sent import ID_MARK

log = logging.getLogger(__name__)

T = TypeVar('T')

ORDER_CREATED = '0xa7427759bfd3b941f14e687e129519da3c9b0046c5b9aaa290bb1dede63753b3'
"""The event of a new order: the hash of `OrderCreated`."""
LOOKBACK = 345_600
"""How many blocks back an earlier order is looked for: a day of Arbitrum's."""
LAG_BLOCKS = 120
"""The blocks of `LAG`, at four a second."""
HEAD_TRIES = 5
"""Reads at a block, before giving up: behind one URL, a node can be behind another."""
POLL = 0.5
"""Seconds between two looks at a transaction."""

LOGS = validator(list[Log])


@dataclass(frozen=True, kw_only=True)
class Slot:
  """The number the wallet's next transaction takes."""

  nonce: int
  """How many of the wallet's transactions were mined by `block`."""
  block: int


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
  still on its way.

  Raises:
    ApiError: The node is behind the last transaction that this client saw mined.
  """
  for _ in range(HEAD_TRIES):
    block = await last_block(shared)
    slot = Slot(nonce=await count_at(shared, block), block=block)
    if slot.nonce >= shared.seen.nonce and slot.block >= shared.seen.block:
      return slot
    await asyncio.sleep(POLL)
  raise ApiError("The node of `rpc_url` is behind the wallet's last transaction")


async def count_at(shared: Shared, block: int) -> int:
  """How many of the wallet's transactions were mined by a block."""
  count = shared.client.transactions.nonce
  return await at_head(lambda: shared.call(lambda: count(block=block)))


async def check_none_waits(shared: Shared, slot: Slot):
  """Check that the node has no transaction of the wallet that waits to be mined.

  Raises:
    ApiError: It has one, which may be an earlier one for the same order.
  """
  if await shared.call(shared.client.transactions.nonce) > slot.nonce:
    raise ApiError('A transaction of the wallet waits to be mined')


async def check_shown(shared: Shared, *, until: int):
  """Check that the node must show, up to a block, every order the wallet sent itself. Some
  nodes answer for a block they do not have yet as if it had no events.

  Raises:
    ApiError: A transaction that this client did not send is only seconds old.
  """
  before, now = await asyncio.gather(
    count_at(shared, max(0, until - LAG_BLOCKS)), count_at(shared, until)
  )
  if not shared.seen.own.issuperset(range(before, now)):
    raise ApiError(
      'The wallet sent a transaction in the past 30 seconds, and the node may not show '
      'yet whether it made this order. Try again in 30 seconds'
    )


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
    """Ask the node."""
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
