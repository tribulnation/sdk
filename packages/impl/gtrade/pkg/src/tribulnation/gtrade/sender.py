"""Signs and sends the agent's transactions, one at a time.

Nothing here imports `core`, which owns the sender.
"""

from collections import defaultdict
from collections.abc import Coroutine, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
import asyncio
import logging

from typed_gtrade import (
  ApiError as ClientApiError,
  Error as ClientError,
  GTrade,
  NetworkError as ClientNetworkError,
  SignedTransaction,
)
from typed_gtrade.core.transactions import NodeTransaction
from typed_gtrade.trading.orders.create import MarketOrderRequest
from typed_gtrade.trading.schemas import Order, PreparedOrder, PreparedTransaction
from tribulnation.sdk.core import (
  ApiError,
  NetworkError,
  OrderRejected,
  exception_wrapper,
)

log = logging.getLogger(__name__)

ATTEMPTS = 3
"""How often the same bytes are sent before the outcome is called unknown."""
SEND_TIMEOUT = 5.0
"""Seconds one attempt, or one lookup of a hash, may take."""
RETRY_DELAY = 0.5
"""Seconds between attempts."""
REFUSALS = (
  'nonce too low',
  'nonce too high',
  'max fee per gas less than block base fee',
  'insufficient funds',
)
"""What a node says of a transaction it did not take, and will not pass on."""


@dataclass(frozen=True, kw_only=True)
class Placement:
  """What the caller asked for, and what the account held when it was routed."""

  symbol: str
  """The market (`BTC/USD`)."""
  qty: Decimal
  """Signed: negative sells."""
  price: Decimal
  """The worst price accepted."""
  client_id: str
  """The caller's client order id, or a random one when it gave none."""
  closes: str | None
  """The position the order closes; `None` when it opens."""
  sizes: Mapping[str, Decimal]
  """Every position on the market then: its size, by id."""
  growing: bool
  """Whether another order may have grown the position to close since it was read."""
  leverage: Decimal | None
  """The leverage set for an open; `None` for a close, or when none was set."""


@dataclass(kw_only=True, eq=False)
class Sent:
  """A signed transaction, kept from before it is sent: its bytes are the only ones ever
  sent for its order."""

  order: Order
  """The order as last read. Its id can change once the transaction lands."""
  nonce: int
  transaction: SignedTransaction = field(repr=False)
  placement: Placement | None
  """`None` for the cancel of an order."""
  signed_at: datetime
  tried: bool = False
  """An attempt may have reached the node."""
  accepted: bool = False
  """The node has it."""
  refused: bool = False
  """It does nothing, ever: the node refused it, it was mined without an order, or it was
  never sent and what it was routed for changed."""
  landed: bool = False
  """It is on the chain: nothing else with its nonce can be."""
  settled: bool = False
  """The order is done, and positions show it."""
  ids: set[str] = field(default_factory=set[str])
  """The order ids that name it: each one the caller was given, and the venue's own once
  it landed. A prediction nobody was given is not one: another order can end up with it."""
  reported_at: float | None = None
  """When the venue was last told the hash, on the event loop's clock."""

  def __str__(self) -> str:
    kind = 'cancel of order' if self.placement is None else 'order'
    return f'{kind} {self.order["id"]} (transaction {self.transaction.hash})'

  def is_order(self, row: Order) -> bool:
    """Whether this is the venue's record of this order. Once the order fills, `txHash` is
    that of the oracle's transaction, and the id may have changed when it landed: the
    millisecond at which it was prepared stays."""
    hash = row['txHash']
    return (hash is not None and hash.lower() == self.transaction.hash.lower()) or (
      (row['market'], row['createdAt'])
      == (self.order['market'], self.order['createdAt'])
    )


def is_refusal(error: ClientApiError) -> bool:
  """Whether the node says plainly that it did not take the transaction."""
  text = str(error).lower()
  return any(reason in text for reason in REFUSALS)


@dataclass(kw_only=True)
class Sender:
  """The one sender of an agent wallet's transactions.

  A transaction whose outcome is unknown keeps its nonce until the node finds its hash,
  or the venue shows it on the chain: until then every other transaction is signed with
  that same nonce, so at most one of them executes. The nonce is read from the node only
  at the start, and after a recognised refusal of a first attempt.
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
  routes: defaultdict[str, asyncio.Lock] = field(
    default_factory=lambda: defaultdict(asyncio.Lock)
  )
  """One lock per market: an order is routed after the one before it is sent."""
  requested: dict[str, MarketOrderRequest] = field(
    default_factory=dict[str, MarketOrderRequest]
  )
  """What this client asked the venue to open, by client order id. A retry
  asks for exactly the same: anything else under that id is another order to the venue."""
  withdrawn: set[str] = field(default_factory=set[str])
  """The ids of the orders prepared for this client that it gave up without sending."""

  def placed(self, symbol: str) -> list[Sent]:
    """The orders on a market that may have been sent and are not settled."""
    return [
      sent
      for sent in self.sent
      if sent.tried
      and not sent.settled
      and sent.placement is not None
      and sent.placement.symbol == symbol
    ]

  def find(self, id: str) -> Sent | None:
    """The order sent here with this order id or transaction hash.

    Raises:
      ApiError: The id names two orders: the venue predicted it for one that never
        landed, and gave it to the next.
    """
    found = [
      sent
      for sent in self.sent
      if sent.placement is not None and (id in sent.ids or id == sent.transaction.hash)
    ]
    if len(found) > 1:
      raise ApiError(
        f'Two gTrade orders go by {id}: ask by transaction hash instead, '
        + ' or '.join(sent.transaction.hash for sent in found)
      )
    if found:
      return found[0]

  def find_order(self, row: Order) -> Sent | None:
    """The order sent here that the venue has recorded so."""
    for sent in self.sent:
      if sent.placement is not None and sent.is_order(row):
        return sent

  def find_client_id(self, client_id: str) -> Sent | None:
    """The order sent under this client order id."""
    for sent in self.sent:
      if sent.placement is not None and sent.placement.client_id == client_id:
        return sent

  def is_dead(self, sent: Sent) -> bool:
    """Whether the transaction can never execute: the node refused it, or another one
    took its nonce."""
    return sent.refused or any(
      other.landed and other.nonce == sent.nonce
      for other in self.sent
      if other is not sent
    )

  def same_nonce(self, sent: Sent) -> list[Sent]:
    """The transactions that may have been sent with this one's nonce, itself included:
    at most one of them runs."""
    return [other for other in self.sent if other.nonce == sent.nonce and other.tried]

  def unknown(self) -> list[Sent]:
    """The transactions that hold their nonce: they may have been sent, and the node has
    accepted none with it or with a later one."""
    last = max((sent.nonce for sent in self.sent if sent.accepted), default=-1)
    return [
      sent
      for sent in self.sent
      if sent.tried and not sent.accepted and sent.nonce > last
    ]

  async def send(
    self, prepared: PreparedOrder, *, placement: Placement | None = None
  ) -> Sent:
    """Sign a prepared order once, save it in `sent`, and send it. When the answer is
    lost, the same bytes are sent again. A cancelled caller does not stop a send that has
    begun.

    Raises:
      OrderRejected: The node refused the first attempt, or the prepared transaction
        expired: nothing was sent.
      NetworkError: The outcome is unknown; it names the order id and the hash.
      ApiError: Nothing was prepared to sign.
    """
    transaction = prepared['transaction']
    if transaction is None:
      raise ApiError('gTrade prepared no transaction', prepared['order'])
    await self.lock.acquire()
    return await self.release_after(
      self.sign_and_send(prepared['order'], transaction, placement)
    )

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
    self, order: Order, transaction: PreparedTransaction, placement: Placement | None
  ) -> Sent:
    """Sign, save and send one transaction."""
    nonce = await self.next_nonce()
    now = datetime.now(timezone.utc)
    if transaction['expiresAt'] <= now:
      raise OrderRejected(f'gTrade order {order["id"]} expired before it was signed')
    # The call does not name its order, so an equal one with the same nonce would have the
    # same hash: a wei less on the cap for each before it tells them apart.
    earlier = sum(sent.nonce == nonce for sent in self.sent)
    signed = await self.client.transactions.sign(
      transaction, nonce=nonce, max_fee_per_gas=self.max_fee_per_gas - earlier
    )
    sent = Sent(
      order=order,
      nonce=nonce,
      transaction=signed,
      placement=placement,
      signed_at=now,
    )
    self.sent.append(sent)
    return await self.deliver(sent)

  async def next_nonce(self) -> int:
    """The number to sign with: past an unknown transaction only once it is found."""
    holders = self.unknown()
    for sent in holders:
      if sent.landed or await self.look_up(sent) is not None:
        sent.accepted = True
        self.nonce = sent.nonce + 1
        return self.nonce
    if holders:
      return holders[0].nonce
    if self.nonce is None:
      self.nonce = await self.client.transactions.nonce()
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
    if sent.accepted or sent.landed:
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
        if self.nonce in (None, sent.nonce):
          self.nonce = sent.nonce + 1
        return sent
    sent.ids.add(sent.order['id'])
    if sent.tried:
      if sent.placement is None:
        advice = 'cancel it again'
      else:
        advice = (
          'look it up by its hash, or place it again with client_order_id '
          f'{sent.placement.client_id}, which sends the same transaction'
        )
      raise NetworkError(
        f'gTrade {sent} may have been sent, and may still execute: {advice}'
      ) from cause
    else:
      raise NetworkError(
        f'gTrade {sent} was not sent: the node is unreachable'
      ) from cause

  def refuse(self, sent: Sent, error: ClientApiError) -> OrderRejected:
    """Record that the node refused a transaction it never had. The nonce is read again,
    once no unknown transaction holds it."""
    sent.tried = False
    sent.refused = True
    self.nonce = None
    return OrderRejected(
      f'The node refused gTrade {sent}{waiting_for(self.unknown())}', *error.args
    )


def waiting_for(holders: Iterable[Sent]) -> str:
  """The transactions whose unknown outcome holds the nonce, for an error."""
  names = ', '.join(map(str, holders))
  return f'; its nonce is held by {names}, whose outcome is unknown' if names else ''
