"""An order as it was asked for, and what was signed and seen of it."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256

from typed_gmx.api.orders.txns.submit import SignedOrder
from typed_gmx.indexer.trade_action import TradeAction

LIFETIME = timedelta(seconds=60)
"""From signing an order to the moment after which GMX cannot create it any more."""
LAG = timedelta(seconds=30)
"""The longest a node or a GMX service is taken to be behind the chain."""


@dataclass(frozen=True, kw_only=True)
class Placement:
  """What the caller asked for."""

  symbol: str
  """The market (`ETH/USD [WETH-USDC]`)."""
  qty: Decimal
  """Signed: negative sells."""
  price: Decimal
  """The worst price accepted."""
  reduce_only: bool
  client_id: str
  """The caller's client order ID, or a random one when it gave none."""

  def request_id(self, address: str) -> str:
    """The ID GMX knows the order by, 16 bytes in hex: 8 for the wallet and the client
    order ID, then 8 for what was asked. So the same call finds its order after a restart."""
    terms = (
      f'{self.symbol} {self.qty.normalize()} {self.price.normalize()} '
      f'{self.reduce_only}'
    )
    return hash_of(f'{address.lower()} {self.client_id}') + hash_of(terms)


def hash_of(text: str) -> str:
  """The first 8 bytes of a text's hash, in hex."""
  return sha256(text.encode()).hexdigest()[:16]


@dataclass(kw_only=True, eq=False)
class Sent:
  """A signed order, kept from before it is sent: its bytes are the only ones ever sent
  for its client order ID."""

  placement: Placement
  request_id: str
  signed: SignedOrder | None = field(repr=False)
  """`None` once the order is on the chain, and for one of an earlier client."""
  deadline: datetime
  """After it, GMX cannot create the order."""
  tried: bool = False
  """An attempt may have reached GMX."""
  accepted: bool = False
  """GMX answered that it has the order."""
  failure: str | None = None
  """Why GMX says it could not put the order on the chain, which is no proof."""
  key: str | None = None
  """GMX's key of the order, once it is on the chain."""
  end: TradeAction | None = None
  """How it ended: `OrderExecuted` or `OrderCancelled`."""

  def __str__(self) -> str:
    return f'GMX order {self.key or "(not seen yet)"} of client_order_id {self.placement.client_id}'

  @property
  def settled(self) -> bool:
    """Whether the chain alone tells what the order did: it ended, or its deadline passed
    so long ago that every node has seen it if it was created."""
    return self.end is not None or datetime.now(timezone.utc) > self.deadline + LAG
