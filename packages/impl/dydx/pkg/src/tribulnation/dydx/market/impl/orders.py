from typing_extensions import Literal, Mapping, Sequence, TypedDict
from decimal import Decimal
from contextlib import suppress
from functools import cache
import base64
import uuid

from typed_core import exceptions as core
from typed_dydx.indexer.schemas import (
  Order as IndexerOrder,
  OrderSubaccountMessage,
)
from tribulnation.sdk.core import ValidationError
from tribulnation.sdk.market import (
  Order,
  OrderResponse,
  OrderState,
  Settings as MarketSettings,
)
from typed_dydx.protos.cosmos.tx.v1beta1 import BroadcastTxResponse
from typed_dydx.protos.dydxprotocol import clob, subaccounts
from tribulnation.dydx.core import wrap_exceptions
from .mixin import MarketMixin, settings_adapter
from .order_params import export_order, with_expiry


class CancelResults(TypedDict, total=False):
  """Broadcast responses of a batch cancel, by the order flavour each went through."""

  short_term: BroadcastTxResponse
  """The single batch transaction cancelling every short-term order."""
  long_term: list[BroadcastTxResponse]
  """One transaction per long-term order, in the order given."""


def _active(status: str) -> bool:
  match status:
    case 'OPEN' | 'PENDING' | 'UNTRIGGERED' | 'BEST_EFFORT_OPENED':
      return True
    case 'CANCELED' | 'FILLED' | 'BEST_EFFORT_CANCELED':
      return False
    case _:
      raise ValidationError(f'Unknown order status: {status}')


def _sign(side: str | None) -> int:
  if side == 'BUY':
    return 1
  if side == 'SELL':
    return -1
  raise ValidationError(f'Unknown order side: {side}')


NOT_FOUND = 404
"""The indexer's status for an order it has no row for."""
INDEXER_NAMESPACE = uuid.UUID('0f9da948-a6fb-4c45-9edc-4685c3f3317d')
"""Namespace of the indexer's uuid5 ids (v4-chain `indexer/packages/postgres/src/helpers/uuid.ts`)."""
MAX_SUBACCOUNT = 128_000
"""The highest valid subaccount number."""


def _protobuf_id(
  order: IndexerOrder | OrderSubaccountMessage,
  *,
  address: str,
  subaccount: int | None = None,
) -> clob.OrderId:
  """Build a protocol order ID for an indexer order.

  Args:
    order: A REST order, or one pushed on a subaccounts stream.
    address: The subaccount owner.
    subaccount: The subaccount number, for an order that does not carry it.
  """
  number = order.get('subaccountNumber')
  if number is None:
    number = subaccount
  if number is None:
    raise ValidationError(f'Order {order["id"]} carries no subaccountNumber')
  flags = order.get('orderFlags')
  if flags is None:
    raise ValidationError(f'Order {order["id"]} carries no orderFlags')
  return clob.OrderId(
    client_id=int(order['clientId']),
    order_flags=int(flags),
    clob_pair_id=int(order['clobPairId']),
    subaccount_id=subaccounts.SubaccountId(owner=address, number=int(number)),
  )


def indexer_subaccount_id(address: str, number: int) -> str:
  """The indexer's id of a subaccount (`SubaccountTable.uuid`)."""
  return str(uuid.uuid5(INDEXER_NAMESPACE, f'{address}-{number}'))


def indexer_order_id(order_id: clob.OrderId) -> str:
  """The indexer's id of a protocol order (`OrderTable.uuid`)."""
  subaccount = order_id.subaccount_id
  if subaccount is None:
    raise ValidationError('dYdX order id carries no subaccount')
  return str(
    uuid.uuid5(
      INDEXER_NAMESPACE,
      f'{indexer_subaccount_id(subaccount.owner, subaccount.number)}'
      f'-{order_id.client_id}-{order_id.clob_pair_id}-{order_id.order_flags}',
    )
  )


def serialize_id(order_id: clob.OrderId) -> str:
  """Serialize a dYdX protocol order ID for the SDK order API."""
  return base64.b64encode(bytes(order_id)).decode()


@cache
def subaccount_numbers(address: str, parent: int) -> Mapping[str, int]:
  """A parent subaccount's and its children's numbers, by indexer subaccount id.

  The indexer's subaccount id is the uuid5 of `<address>-<number>`; the children of
  parent `p` are `p + 128`, `p + 256`, ...
  """
  return {
    indexer_subaccount_id(address, number): number
    for number in range(parent, MAX_SUBACCOUNT + 1, 128)
  }


def stream_order_ids(
  orders: Sequence[OrderSubaccountMessage], *, address: str, parent: int
) -> dict[str, str]:
  """SDK ids of the orders in a parent subaccounts message, by indexer order id.

  Pushed orders carry the indexer's subaccount id, not its number, which is recovered
  from the parent's subaccount ids. Orders without flags are left out.
  """
  numbers = subaccount_numbers(address, parent)
  ids: dict[str, str] = {}
  for order in orders:
    number = numbers.get(order['subaccountId'])
    if number is None or order.get('orderFlags') is None:
      continue
    ids[order['id']] = serialize_id(
      _protobuf_id(order, address=address, subaccount=number)
    )
  return ids


def parse_id(id: str) -> clob.OrderId:
  """Parse an SDK order ID into a dYdX protocol order ID."""
  return clob.OrderId.FromString(base64.b64decode(id))


def try_parse_id(id: str) -> clob.OrderId | None:
  """`parse_id`, or `None` for a string that is not a dYdX order ID."""
  with suppress(ValueError, EOFError):
    return parse_id(id)


def parse_state(
  order: IndexerOrder, *, address: str, subaccount: int | None = None
) -> OrderState:
  """An indexer order's state; `subaccount` numbers an order that does not carry it."""
  sign = _sign(order['side'])
  return OrderState(
    id=serialize_id(_protobuf_id(order, address=address, subaccount=subaccount)),
    price=Decimal(order['price']),
    qty=Decimal(order['size']) * sign,
    filled_qty=Decimal(order['totalFilled']) * sign,
    active=_active(order['status']),
    details=order,
  )


@wrap_exceptions
async def list_orders(
  self: MarketMixin,
  *,
  status: Literal[
    'OPEN',
    'FILLED',
    'CANCELED',
    'BEST_EFFORT_CANCELED',
    'UNTRIGGERED',
    'BEST_EFFORT_OPENED',
    'PENDING',
  ]
  | None = None,
) -> list[OrderState]:
  address = self.address
  orders = await self.indexer.data.list_parent_orders(
    address=address,
    parent_subaccount=self.shared.parent_subaccount,
    ticker=self.market,
    status=status,
  )
  # Scope to the addressed subaccount. The parent exchange (subaccount == parent) keeps
  # the parent-aggregate view; a child exchange filters down to just that child.
  if self.subaccount != self.shared.parent_subaccount:
    orders = [o for o in orders if o.get('subaccountNumber') == self.subaccount]
  return [parse_state(order, address=address) for order in orders]


@wrap_exceptions
async def place_order(
  self: MarketMixin, order: Order, *, settings: MarketSettings = {}
) -> OrderResponse:
  """Broadcast one order; `filled_qty` stays `None`, as the broadcast answers before matching."""
  s = settings_adapter.validate_python(settings.get('dydx', {}))
  response = await self.client.node.place_order(
    self.perpetual_market,
    order=await with_expiry(self, export_order(order, s, self.perpetual_market), s),
    subaccount=self.subaccount,
  )
  order_id = response.order.order_id
  if order_id is None:
    raise ValidationError('dYdX place order response did not include an order ID')
  return OrderResponse(
    id=serialize_id(order_id),
    details=response,
  )


@wrap_exceptions
async def cancel_order(self: MarketMixin, id: str, *, settings: MarketSettings = {}):
  return await self.client.node.cancel_order(parse_id(id))


@wrap_exceptions
async def cancel_orders(
  self: MarketMixin, ids: Sequence[str], *, settings: MarketSettings = {}
) -> CancelResults:
  order_ids = [parse_id(id) for id in ids]
  short_term = [order_id for order_id in order_ids if order_id.order_flags == 0]
  long_term = [order_id for order_id in order_ids if order_id.order_flags != 0]

  results: CancelResults = {}
  if short_term:
    results['short_term'] = await self.client.node.batch_cancel_orders(short_term)
  if long_term:
    results['long_term'] = []
    for order_id in long_term:
      results['long_term'].append(await self.client.node.cancel_order(order_id))

  return results


@wrap_exceptions
async def fetch_order(self: MarketMixin, indexer_id: str) -> IndexerOrder | None:
  """The indexer's row of an order, by its indexer id; `None` when it has none."""
  try:
    return await self.indexer.data.get_order(indexer_id)
  except core.BadRequest as e:
    if not (e.args and e.args[0] == NOT_FOUND):
      raise


def owned(self: MarketMixin, subaccount: subaccounts.SubaccountId) -> bool:
  """Whether an order of `subaccount` is in the subaccounts this market's orders cover.

  The parent exchange's markets see the parent's and its children's orders, as
  `list_orders` does; a child's markets only the child's.
  """
  if subaccount.owner != self.address:
    return False
  elif self.subaccount != self.shared.parent_subaccount:
    return subaccount.number == self.subaccount
  else:
    offset = subaccount.number - self.subaccount
    return offset >= 0 and offset % 128 == 0


@wrap_exceptions
async def query_order(self: MarketMixin, id: str) -> OrderState | None:
  """Read one order by its indexer id (`GET /v4/orders/{id}`); `None` when the indexer
  has no such order of this market.

  The indexer keeps a short-term order only while one node holds it, or once it filled:
  an unfilled short-term order that expired or was cancelled is not found.
  """
  order_id = try_parse_id(id)
  subaccount = order_id.subaccount_id if order_id is not None else None
  if (
    order_id is not None
    and subaccount is not None
    and owned(self, subaccount)
    and (order := await fetch_order(self, indexer_order_id(order_id))) is not None
    and order['ticker'] == self.market
  ):
    return parse_state(order, address=self.address, subaccount=subaccount.number)


@wrap_exceptions
async def open_orders(self: MarketMixin) -> Sequence[OrderState]:
  return await list_orders(self, status='OPEN')
