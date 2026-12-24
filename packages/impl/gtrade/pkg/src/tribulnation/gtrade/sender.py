"""Signs and sends the agent's transactions, one at a time.

Nothing here imports `core`, which owns the sender.
"""

from collections import defaultdict
from collections.abc import Coroutine, Iterable, Mapping
from dataclasses import dataclass, field
import asyncio
import logging

from typed_gtrade import (
  ApiError as ClientApiError,
  Error as ClientError,
  GTrade,
  NetworkError as ClientNetworkError,
  PlacedOrder,
  TraderState,
)
from typed_gtrade.core.transactions import NodeTransaction
from typed_gtrade.trading.schemas import TransactionRequest
from tribulnation.sdk.core import (
  ApiError,
  NetworkError,
  OrderRejected,
  exception_wrapper,
)

from .sent import Placement, Sent, hash_of

log = logging.getLogger(__name__)

ATTEMPTS = 3
"""How often the same bytes are sent before the outcome is called unknown."""
SEND_TIMEOUT = 5.0
"""Seconds one attempt, or one lookup of a hash, may take."""
RETRY_DELAY = 0.5
"""Seconds between attempts."""
LOOKBACK = 10_000
"""How many blocks back a new client looks for the orders of an earlier one: about 40
minutes, and the widest search that most nodes take."""
REFUSALS = (
  'nonce too low',
  'nonce too high',
  'max fee per gas less than block base fee',
  'insufficient funds',
)
"""What a node says of a transaction it did not take, and will not pass on."""


def is_refusal(error: ClientApiError) -> bool:
  """Whether the node says plainly that it did not take the transaction."""
  text = str(error).lower()
  return any(reason in text for reason in REFUSALS)


def is_revert(error: ClientApiError) -> bool:
  """Whether the contract refused the call, rather than the node the request: the code is
  the name of the contract's error, or 3 when it gave none."""
  return isinstance(error.code, str) or error.code == 3


@dataclass(kw_only=True)
class Sender:
  """The one sender of an agent wallet's transactions.

  A transaction whose outcome is unknown keeps its nonce until the node finds its hash:
  until then every other transaction is signed with that same nonce, so at most one of
  them executes. The nonce is read from the node only at the start, and after a recognised
  refusal of a first attempt. It then counts mined transactions only, so that the first
  one signed after a restart cannot run beside one still on its way.
  """

  client: GTrade = field(repr=False)
  max_fee_per_gas: int
  """The cap on the gas price, in wei."""
  lock: asyncio.Lock = field(default_factory=asyncio.Lock)
  """Held from choosing a nonce until the send is answered."""
  nonce: int | None = None
  """The next transaction's number, unless an unknown one holds its own; `None` until it
  is read."""
  sent: list[Sent] = field(default_factory=list[Sent])
  """Every transaction signed by this client, oldest first."""
  earlier: Mapping[bytes, tuple[PlacedOrder, bytes]] | None = None
  """The orders on the chain that this client did not send, by the hash of their id, as of when the
  nonce was read; `None` until they are."""
  references: dict[str, bytes | None] = field(default_factory=dict[str, bytes | None])
  """What each of those orders carries, by transaction."""
  state: TraderState | None = None
  """What the contract held for the trader when last read."""
  block: int = 0
  """The latest block seen: a node that answers from an older one is behind."""
  routes: defaultdict[str, asyncio.Lock] = field(
    default_factory=lambda: defaultdict(asyncio.Lock)
  )
  """One lock per market: an order is routed after the one before it is sent."""

  def placed(self, symbol: str) -> list[Sent]:
    """The orders on a market that may have been sent and are not over."""
    return [
      sent
      for sent in self.sent
      if sent.tried
      and not sent.over
      and not self.is_dead(sent)
      and sent.placement is not None
      and sent.placement.symbol == symbol
    ]

  def find(self, hash: str) -> Sent | None:
    """The order sent here in the transaction with this hash."""
    for sent in self.sent:
      if sent.placement is not None and sent.transaction.hash == hash.lower():
        return sent

  def find_index(self, index: int) -> Sent | None:
    """The order sent here that has this number among the trader's."""
    for sent in self.sent:
      if sent.order is not None and sent.order.index == index:
        return sent

  def find_client_id(self, client_id: str) -> Sent | None:
    """The last order sent under this client order id."""
    for sent in reversed(self.sent):
      if sent.placement is not None and sent.placement.client_id == client_id:
        return sent

  def is_dead(self, sent: Sent) -> bool:
    """Whether the transaction can never execute: the node refused it, or another one
    took its nonce."""
    return sent.refused or any(
      other.landed for other in self.same_nonce(sent) if other is not sent
    )

  def same_nonce(self, sent: Sent) -> list[Sent]:
    """The transactions that may have been sent with this one's nonce, itself included:
    at most one of them runs."""
    if sent.nonce is None:
      return [sent]
    else:
      return [other for other in self.sent if other.nonce == sent.nonce and other.tried]

  def unknown(self) -> list[Sent]:
    """The transactions that hold their nonce: they may have been sent, and the node has
    accepted none with it or with a later one."""
    last = max((sent.nonce or 0 for sent in self.sent if sent.accepted), default=-1)
    return [
      sent
      for sent in self.sent
      if sent.tried
      and not sent.accepted
      and not sent.refused
      and (sent.nonce or 0) > last
    ]

  async def sent_before(
    self, client_id: str, trader: str
  ) -> tuple[PlacedOrder, bytes] | None:
    """The order that another client, such as this program before a restart, placed under
    a client order id in the last `LOOKBACK` blocks, with the hash of what it asked for.
    The search runs once, together with the read of the nonce: an order still on its way
    then cannot run beside the next one.

    Raises:
      ApiError: The node refused the search.
      NetworkError: It could not be reached, or its logs are behind.
    """
    async with self.lock:
      if self.earlier is None:
        await self.look_back(trader)
      return (self.earlier or {}).get(hash_of(client_id))

  @exception_wrapper()
  async def look_back(self, trader: str):
    """Read the nonce, and every order that the trader placed lately, at one block: any
    order missing there still has to use that nonce or a later one."""
    contract = self.client.contract
    state = await contract.state(trader, since=self.state)
    if state.block < self.block:
      raise NetworkError(f'The node is behind block {self.block}. Nothing was sent')
    self.state, self.block = state, state.block
    if self.nonce is None and not self.unknown():
      self.nonce = await self.client.transactions.nonce(block=state.block)
    try:
      first = max(0, state.block - LOOKBACK + 1)
      orders = await contract.orders(state, from_block=first)
    except ClientApiError as error:
      raise ApiError(
        'Nothing was sent: the node refused to search the last '
        f'{LOOKBACK} blocks for an order with this client_order_id, placed before a '
        'restart. If it limits `eth_getLogs`, use one that takes that range',
        *error.args,
      ) from error
    ours = {sent.transaction.hash: sent for sent in self.sent}
    others = [order for order in orders if order.transaction not in ours]
    for order in orders:
      # One that was given up, or refused, and ran all the same.
      if (sent := ours.get(order.transaction)) is not None and sent.order is None:
        sent.tried, sent.refused = True, False
        sent.place(order)
    # One at a time, and kept: a node that limits its calls lets a retry go on from here.
    for order in others:
      if order.transaction not in self.references:
        reference = await contract.reference(order.transaction)
        self.references[order.transaction] = reference
    self.earlier = {
      reference[:8]: (order, reference[8:])
      for order in others
      if (reference := self.references[order.transaction]) is not None
    }

  async def send(
    self, call: TransactionRequest, *, placement: Placement | None = None
  ) -> Sent:
    """Run a call on the node, sign it once, save it in `sent`, and send it. When the
    answer is lost, the same bytes are sent again. A cancelled caller does not stop a send
    that has begun.

    Raises:
      OrderRejected: The contract refused the call, or the node the first attempt: nothing
        was sent.
      ApiError: The node refused to run the call: nothing was sent.
      NetworkError: The outcome is unknown, and it names the hash; or it says that nothing
        was sent.
    """
    await self.lock.acquire()
    return await self.release_after(self.sign_and_send(call, placement))

  async def resend(self, sent: Sent) -> Sent:
    """Send the bytes of an order again, as `send` does; nothing when the node has them."""
    await self.lock.acquire()
    return await self.release_after(self.deliver(sent))

  async def release_after(self, work: Coroutine[None, None, Sent]) -> Sent:
    """Finish `work` whatever becomes of the caller, and only then release the lock."""
    task = asyncio.ensure_future(work)

    def release(task: asyncio.Task[Sent]):
      """Let the next transaction go; read the error a cancelled caller leaves."""
      self.lock.release()
      if not task.cancelled():
        task.exception()

    task.add_done_callback(release)
    return await asyncio.shield(task)

  @exception_wrapper()
  async def sign_and_send(
    self, call: TransactionRequest, placement: Placement | None
  ) -> Sent:
    """Sign, save and send one transaction."""
    nonce = await self.next_nonce()
    # An equal call with the same nonce would have the same hash: a wei less on the cap for
    # each before it tells them apart.
    earlier = sum(sent.nonce == nonce for sent in self.sent)
    try:
      signed = await self.client.transactions.sign(
        call, nonce=nonce, max_fee_per_gas=self.max_fee_per_gas - earlier
      )
    except ClientApiError as error:
      if is_revert(error):
        raise OrderRejected('gTrade refused the order', *error.args) from error
      raise
    sent = Sent(
      nonce=nonce,
      transaction=signed,
      placement=placement,
    )
    self.sent.append(sent)
    return await self.deliver(sent)

  async def next_nonce(self) -> int:
    """The number to sign with: past an unknown transaction only once it is found."""
    holders = self.unknown()
    for sent in holders:
      if sent.landed or await self.look_up(sent) is not None:
        sent.accepted = True
    held = [sent.nonce for sent in self.unknown() if sent.nonce is not None]
    if held:
      return held[0]
    numbers = [sent.nonce for sent in holders if sent.nonce is not None]
    if numbers:
      self.nonce = max(numbers) + 1
    if self.nonce is None:
      self.nonce = await self.client.transactions.nonce(block=self.block)
    return self.nonce

  async def look_up(self, sent: Sent) -> NodeTransaction | None:
    """The transaction as the node has it. `None` settles nothing."""
    try:
      return await asyncio.wait_for(
        self.client.transactions.get(sent.transaction.hash), SEND_TIMEOUT
      )
    except (ClientError, asyncio.TimeoutError):
      log.warning('gTrade %s: the node could not look it up', sent, exc_info=True)

  @exception_wrapper()
  async def deliver(self, sent: Sent) -> Sent:
    """Send the saved bytes until the node answers for them, at most `ATTEMPTS` times."""
    if sent.landed:
      return sent
    cause: Exception | None = None
    for attempt in range(ATTEMPTS):
      if attempt > 0:
        await asyncio.sleep(RETRY_DELAY)
      tried = sent.tried
      sent.tried = True
      try:
        await asyncio.wait_for(
          self.client.transactions.send_signed(sent.transaction), SEND_TIMEOUT
        )
      except ClientApiError as error:
        if not tried and is_refusal(error):
          raise self.refuse(sent, error) from error
        cause = error
      except ClientNetworkError as error:
        if error.sent is False:
          sent.tried = tried
        cause = error
      except asyncio.TimeoutError as error:
        cause = error
      else:
        sent.accepted = True
        if sent.nonce is not None and self.nonce in (None, sent.nonce):
          self.nonce = sent.nonce + 1
        return sent
    if sent.accepted:
      return sent
    elif sent.tried:
      if sent.placement is None:
        advice = 'cancel the order again'
      else:
        advice = (
          'look it up by its hash, or place it again with client_order_id '
          f'{sent.placement.client_id}, which sends the same transaction'
        )
      raise NetworkError(
        f'gTrade {sent} may have been sent, and may still execute: {advice}'
      ) from cause
    else:
      sent.refused = True
      raise NetworkError(
        f'gTrade {sent} was not sent: the node is unreachable'
      ) from cause

  def give_up(self, sent: Sent):
    """Record that a transaction can never execute. What took its place is not known: the
    nonce, and the orders of other clients, are read again."""
    sent.refused = True
    self.nonce = self.earlier = None

  def refuse(self, sent: Sent, error: ClientApiError) -> OrderRejected:
    """Record that the node refused a transaction it never had. The nonce is read again,
    once no unknown transaction holds it. Another client's transaction may have taken it:
    its orders are read again too."""
    sent.tried = False
    self.give_up(sent)
    return OrderRejected(
      f'The node refused gTrade {sent}{waiting_for(self.unknown())}', *error.args
    )


def waiting_for(holders: Iterable[Sent]) -> str:
  """The transactions whose unknown outcome holds the nonce, for an error."""
  names = ', '.join(map(str, holders))
  return f'; its nonce is held by {names}, whose outcome is unknown' if names else ''
