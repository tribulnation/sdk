"""An order as it was asked for, and the transaction signed for it."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256

from typed_gtrade import Canceled, Filled, PlacedOrder, SignedTransaction


@dataclass(frozen=True, kw_only=True)
class Placement:
  """What the caller asked for, and what the order does about it."""

  symbol: str
  """The market (`BTC/USD`)."""
  qty: Decimal
  """Signed: negative sells."""
  price: Decimal
  """The worst price accepted."""
  client_id: str
  """The caller's client order id, or a random one when it gave none."""
  closes: int | None
  """The number of the position the order closes; `None` when it opens."""


@dataclass(kw_only=True, eq=False)
class Sent:
  """A signed transaction, kept from before it is sent: its bytes are the only ones ever
  sent for its order."""

  nonce: int | None
  """`None` for an order of an earlier client."""
  transaction: SignedTransaction = field(repr=False)
  placement: Placement | None
  """`None` for the cancel of an order."""
  signed_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
  tried: bool = False
  """An attempt may have reached the node."""
  accepted: bool = False
  """The node has it."""
  refused: bool = False
  """It does nothing, ever: the node refused it, it was mined and reverted, or another took
  its nonce."""
  landed: bool = False
  """It is on the chain: nothing else with its nonce can be."""
  order: PlacedOrder | None = None
  """The order it placed, once it landed; `None` too when its event is unknown."""
  pending_at: int = 0
  """The last block at which the order was seen pending."""
  passed_at: datetime | None = None
  """When its nonce was first seen used, and the node did not have it."""
  over_at: int | None = None
  """The first block at which it was not any more."""
  outcome: Filled | Canceled | None = None
  """How it ended, from the contract's event."""

  def __str__(self) -> str:
    kind = 'cancel' if self.placement is None else 'order'
    return f'{kind} {self.transaction.hash}'

  @property
  def over(self) -> bool:
    """Whether the order has ended, whether or not its event was found."""
    return self.outcome is not None or self.over_at is not None

  def place(self, order: PlacedOrder):
    """Keep the order that the transaction placed."""
    self.accepted = self.landed = True
    self.order = order
    self.pending_at = order.block


def reference_of(placement: Placement) -> bytes:
  """The 16 bytes with which an order carries its client order id on the chain: 8 for the
  id, then 8 for what was asked."""
  order = (
    f'{placement.symbol} {placement.qty.normalize()} {placement.price.normalize()}'
  )
  return hash_of(placement.client_id) + hash_of(order)


def hash_of(text: str) -> bytes:
  """The first 8 bytes of a text's hash."""
  return sha256(text.encode()).digest()[:8]
