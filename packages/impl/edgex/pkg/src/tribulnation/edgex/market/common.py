"""Shared base object of the venue, exchange and market objects, and row parsers."""

from dataclasses import dataclass
from decimal import Decimal

from typing_extensions import AsyncContextManager, Iterable, Literal
from typed_edgex.schemas import Order, OrderFill
from tribulnation.sdk import SDK
from tribulnation.sdk.core import MissingData, ValidationError
from tribulnation.sdk.market import OrderState, Trade

from ..core import COLLATERAL, Shared

ACTIVE = frozenset({'PENDING', 'OPEN', 'CANCELING', 'UNTRIGGERED'})
"""Statuses of an order that can still fill."""
FINAL = frozenset({'FILLED', 'CANCELED'})
"""Statuses an order ends in."""
SNAPSHOT_TIMEOUT = 10
"""Seconds a stream has to send its first snapshot."""


@dataclass(frozen=True, kw_only=True)
class Public(SDK):
  """Share one resource owner across venue, exchange and market objects."""

  shared: Shared

  @property
  def venue_id(self) -> Literal['edgex']:
    """Always `'edgex'`: edgeX has no testnet."""
    return 'edgex'

  @property
  def account_id(self) -> str:
    """Root SDK account key this object was opened under, else `venue_id`."""
    return self.shared.account_id or self.venue_id

  def resources(self) -> Iterable[AsyncContextManager[object]]:
    """Enter the shared owner through the SDK lifecycle."""
    yield self.shared


def signed(side: Literal['BUY', 'SELL'], size: Decimal) -> Decimal:
  """edgeX's unsigned size, negative for a sell."""
  return size if side == 'BUY' else -size


def counter(
  row: Order, field: Literal['cumFillSize', 'cumMatchSize', 'cumFailSize'], market: str
) -> Decimal:
  """One of an order's running sizes.

  Raises:
    MissingData: edgeX did not send it. That is never read as 0, which would report a
      partial fill as none.
  """
  value = row.get(field)
  if value is None or value == '':
    raise MissingData(
      f'edgeX sent no {field} for order {row["id"]}', market_id=market, field=field
    )
  return value


def parse_order(row: Order, market: str) -> OrderState:
  """An order, with its sizes signed by its side.

  Raises:
    MissingData: edgeX did not send how much filled.
    ValidationError: The status is unknown.
  """
  if row['status'] not in ACTIVE | FINAL:
    raise ValidationError(f'Unknown edgeX order status: {row["status"]!r}')
  return OrderState(
    id=row['id'],
    price=row['price'],
    qty=signed(row['side'], row['size']),
    filled_qty=signed(row['side'], counter(row, 'cumFillSize', market)),
    active=row['status'] in ACTIVE,
    details=row,
  )


def parse_trade(row: OrderFill, *, client_order_id: str | None = None) -> Trade:
  """A fill, timed by its creation, the time edgeX filters fills by; `fillFee` is
  positive when paid.

  Raises:
    ValidationError: The fill is neither a maker's nor a taker's.
  """
  if row['direction'] not in ('MAKER', 'TAKER'):
    raise ValidationError(f'Unknown edgeX fill direction: {row["direction"]!r}')
  return Trade(
    id=row['id'],
    order_id=row['orderId'],
    client_order_id=client_order_id,
    price=row['fillPrice'],
    qty=signed(row['orderSide'], row['fillSize']),
    time=row['createdTime'],
    maker=row['direction'] == 'MAKER',
    fee=Trade.Fee(amount=row['fillFee'], asset=COLLATERAL),
    details=row,
  )
