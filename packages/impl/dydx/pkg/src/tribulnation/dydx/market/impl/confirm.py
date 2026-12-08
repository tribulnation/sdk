"""Confirmation of placed dYdX orders, for `place_order(..., confirm=...)`.

A short-term order lives only in the nodes' memory. The indexer keeps a row for it once
it fills, and its `BEST_EFFORT_*` statuses are one node's view, not consensus: an order
one node cancelled can still match in the proposer's block. Its expiry is certain,
though: it cannot execute after its `good_til_block`. So a short-term order is final
when the indexer reports it `FILLED`, or once the indexer has processed a block past its
`good_til_block`. Its fill is then the row's `totalFilled`, or `0` when the indexer has
no row. A stateful order (long-term or conditional) is final once the indexer reports
it `FILLED` or `CANCELED`; `BEST_EFFORT_CANCELED` is again one node's view.
"""

from decimal import Decimal
import asyncio

from typed_dydx.indexer.schemas import Order as IndexerOrder
from typed_dydx.node.orders.place_order import PlacedOrder
from tribulnation.sdk.market import OrderResponse

from tribulnation.dydx.core import wrap_exceptions
from .mixin import MarketMixin
from .orders import fetch_order, indexer_order_id, parse_id


def short_term_expiry(response: OrderResponse) -> int | None:
  """The `good_til_block` of a placed short-term order; `None` for a stateful one."""
  details = response.details
  if isinstance(details, PlacedOrder) and details.order.good_til_block:
    return details.order.good_til_block


def this_order(row: IndexerOrder | None, good_til_block: int) -> IndexerOrder | None:
  """`row`, unless it belongs to an earlier order that reused the client id.

  The indexer id hashes the subaccount, client id, clob pair and flags, and client ids
  are random below 10^8, so an earlier short-term order can share the id. Its row keeps
  its own `goodTilBlock` until the new order is indexed over it.
  """
  if row is not None and (
    (gtb := row.get('goodTilBlock')) is None or int(gtb) == good_til_block
  ):
    return row


@wrap_exceptions
async def short_term_fill(
  self: MarketMixin, response: OrderResponse, *, good_til_block: int
) -> Decimal | None:
  """A short-term order's total fill once it is certainly final, else `None`.

  `FILLED` is final at once. Otherwise the order is final once the indexer's height is
  past `good_til_block`; the row is then read again, after that height, so it already
  holds every fill of the blocks up to it. An earlier order's row under the same id
  counts as no row (`this_order`).
  """
  indexer_id = indexer_order_id(parse_id(response.id))
  height, row = await asyncio.gather(
    self.indexer.data.get_height(), fetch_order(self, indexer_id)
  )
  row = this_order(row, good_til_block)
  if row is not None and row['status'] == 'FILLED':
    return Decimal(row['totalFilled'])
  elif int(height['height']) > good_til_block:
    row = this_order(await fetch_order(self, indexer_id), good_til_block)
    return Decimal(row['totalFilled']) if row is not None else Decimal(0)


@wrap_exceptions
async def stateful_fill(self: MarketMixin, response: OrderResponse) -> Decimal | None:
  """A stateful order's total fill once the indexer reports it `FILLED` or `CANCELED`,
  else `None`."""
  row = await fetch_order(self, indexer_order_id(parse_id(response.id)))
  if row is not None and row['status'] in ('FILLED', 'CANCELED'):
    return Decimal(row['totalFilled'])
