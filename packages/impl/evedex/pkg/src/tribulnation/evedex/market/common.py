"""Shared base object, venue settings and the venue-row parsers the market objects share."""

from dataclasses import dataclass
from decimal import Decimal

from typing_extensions import (
  AsyncContextManager,
  Iterable,
  Literal,
  Sequence,
  TypedDict,
)
from typed_evedex.exchange.fills import AccountFill
from typed_evedex.exchange.orders.fills import OrderFillFee
from typed_evedex.exchange.orders.opened import OpenOrder
from typed_evedex.schemas import Order as OrderRow, OrderDetails
from typed_evedex.streams.account.fills import OrderFillUpdate
from tribulnation.sdk import SDK
from tribulnation.sdk.market import OrderState, Trade

from ..core import Shared, VenueId


class Settings(TypedDict, total=False):
  """EVEDEX order settings, under `settings['evedex']`."""

  time_in_force: Literal['GTC', 'IOC', 'FOK', 'DAY']
  """The time in force a `LIMIT` order is sent with, instead of good-till-cancelled.
  `IOC` fills what it can at the limit price or better and cancels the rest: on demo
  (2026-12-01) one priced away from the book and one a tick above the best bid ended
  `CANCELLED` within half a second with nothing resting, and a crossing one filled at
  the best ask. `FOK` and `DAY` are sent as given, unverified on the venue. `MARKET` and
  `POST_ONLY` orders raise `ValueError` when it is set."""


ACTIVE = frozenset({'INTENTION', 'NEW', 'PARTIALLY_FILLED'})
"""Order statuses still able to fill: accepted (`INTENTION`, processing is asynchronous)
or resting on the book."""
FINAL = frozenset({'FILLED', 'CANCELLED', 'EXPIRED'})
"""Statuses of an order done executing that the venue accepted: whatever it filled is
in `quantity - unFilledQuantity`."""


@dataclass(frozen=True, kw_only=True)
class Public(SDK):
  """Share one resource owner across venue, exchange and market objects."""

  shared: Shared

  @property
  def venue_id(self) -> VenueId:
    """The venue ID, `'evedex'`."""
    return self.shared.venue_id

  @property
  def account_id(self) -> str:
    """Root SDK account key this object was opened under, else `venue_id`."""
    return self.shared.account_id or self.shared.venue_id

  def resources(self) -> Iterable[AsyncContextManager[object]]:
    """Enter the shared owner through the SDK lifecycle."""
    yield self.shared


def signed(side: Literal['BUY', 'SELL'], qty: Decimal) -> Decimal:
  """`qty` signed by `side`: negative for a sell."""
  return -qty if side == 'SELL' else qty


def parse_order(o: OrderRow | OrderDetails | OpenOrder) -> OrderState:
  """An order's state: its size and what filled (`quantity - unFilledQuantity`), signed
  by `side`. A market order's `limitPrice` is `0`."""
  return OrderState(
    id=o['id'],
    price=o['limitPrice'],
    qty=signed(o['side'], o['quantity']),
    filled_qty=signed(o['side'], o['quantity'] - o['unFilledQuantity']),
    active=o['status'] in ACTIVE,
    details=o,
  )


def fill_fee(fees: Sequence[OrderFillFee]) -> Trade.Fee | None:
  """A fill's fee, paid-positive, when the venue charged it in one coin; `None` before
  the asynchronous fee processing has charged it."""
  if len(fees) == 1:
    return Trade.Fee(amount=fees[0]['quantity'], asset=fees[0]['coin'])


def parse_fill(
  f: AccountFill, *, side: Literal['BUY', 'SELL'], fee: Trade.Fee | None
) -> Trade:
  """A history fill, signed by its order's `side`. The order id is also the client
  order id: every EVEDEX order id is chosen by the client that placed it."""
  return Trade(
    id=f['id'],
    order_id=f['order'],
    client_order_id=f['order'],
    price=f['fillPrice'],
    qty=signed(side, f['fillQuantity']),
    time=f['createdAt'],
    maker=f['fillRole'] == 'MAKER',
    fee=fee,
    details=f,
  )


def parse_stream_fill(f: OrderFillUpdate) -> Trade:
  """A fill from the account's `orderFills` channel, which carries no fee.

  Its id is the venue's `executionId`, which the fill history does not carry: the id the
  two share, `matchId`, is not declared by typed-evedex (typed-client-issues.md), so the
  same fill has a different `Trade.id` here and in `trades_history`.
  """
  return Trade(
    id=f['executionId'],
    order_id=f['orderId'],
    client_order_id=f['orderId'],
    price=f['fillPrice'],
    qty=signed(f['side'], f['fillQuantity']),
    time=f['createdAt'],
    maker=f['makerTakerFlag'] == 'MAKER',
    details=f,
  )
