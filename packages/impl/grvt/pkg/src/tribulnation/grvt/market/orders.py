"""Order placement, cancellation and lookup.

The SDK order id is the order's client order id: `create_order` answers `PENDING` with
the placeholder `order_id` `0x00` (the venue assigns the real one when it processes the
order), while order lookups, cancellations and fills all carry the client order id.
"""

from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from typing_extensions import Any, Sequence, cast
from typed_grvt.schemas import LimitOrder, NewOrder, Order as GrvtOrder
from tribulnation.sdk.core import BadRequest, OrderRejected
from tribulnation.sdk.market import Order, OrderResponse, OrderState
from tribulnation.sdk.util import to_decimal

from ..core import Shared, random_client_order_id
from .common import Settings, parse_order, scope

NOT_FOUND = 1004
"""`Data Not Found`: an order lookup by an unknown client order id."""
OVERLAPPING_CLIENT_ORDER_ID = 2012
"""`Client Order ID overlaps with existing active order`: the id may be the caller's own
earlier attempt, accepted, so the refusal says nothing about whether that order lives."""
CANCEL_BATCH = 100
"""Most client order ids one `bulk_orders` cancel takes."""


def refused(exc: BadRequest) -> bool:
  """Whether a `create_order` failure is the venue refusing the order outright.

  The gateway answers order validation synchronously (`2064` off-tick price, `2065`
  size off the step, `2066` below the minimum notional, margin and reduce-only checks,
  ...) with a `4XX` carrying its code, before the order exists. Such a `BadRequest`
  carries `(code, message, body)`; client-side checks and non-JSON errors do not.
  `2012` is excluded: the order holding that client order id may be the caller's own.
  """
  if len(exc.args) != 3:
    return False
  code, _, body = exc.args
  if not isinstance(code, int) or not isinstance(body, dict):
    return False
  return (
    cast(dict[str, Any], body).get('code') == code
    and code != OVERLAPPING_CLIENT_ORDER_ID
  )


def protective_price(price: Decimal, tick: Decimal, *, buy: bool) -> Decimal:
  """`price` on the tick grid, never worse for the taker: buys round down, sells up."""
  rounding = ROUND_FLOOR if buy else ROUND_CEILING
  return ((price / tick).to_integral_value(rounding=rounding) * tick).quantize(tick)


def new_order(
  instrument: str,
  order: Order,
  client_order_id: str,
  settings: Settings = {},
  *,
  tick: Decimal | None = None,
) -> NewOrder:
  """The venue order for an SDK order.

  `MARKET` is a limit order immediate-or-cancel at `price` on the `tick` grid, rounded
  down for a buy and up for a sell, so it never rests and never fills worse than
  `price`. The venue's own market order refuses a limit price (`2020`), so it would
  leave the fill unbounded. `LIMIT` and `POST_ONLY` are sent at `price` as is and rest
  good-till-time, expiring with their signature (`core.ORDER_TTL`);
  `settings['time_in_force']` sends a `LIMIT` immediate-or-cancel instead.

  Raises:
    ValueError: The quantity is zero or not finite, a limit price is not positive (for
      `MARKET`, once rounded), `MARKET` has no `tick`, or `time_in_force` is set on a
      `MARKET` or `POST_ONLY` order.
  """
  time_in_force = settings.get('time_in_force')
  if time_in_force is not None and order['type'] != 'LIMIT':
    raise ValueError(
      f'GRVT time_in_force applies to LIMIT orders only, not {order["type"]}'
    )
  qty = to_decimal(order['qty'])
  if not qty.is_finite() or not qty:
    raise ValueError('Order quantity must be finite and nonzero')
  price = to_decimal(order['price'])
  if not price.is_finite() or price <= 0:
    raise ValueError('Limit price must be finite and positive')
  if order['type'] == 'MARKET':
    if tick is None:
      raise ValueError('A GRVT MARKET order needs the instrument tick')
    price = protective_price(price, tick, buy=qty > 0)
    if price <= 0:
      raise ValueError('Limit price must be at least one tick')
    time_in_force = 'IMMEDIATE_OR_CANCEL'
  limit: LimitOrder = {
    'time_in_force': time_in_force or 'GOOD_TILL_TIME',
    'post_only': order['type'] == 'POST_ONLY',
    'metadata': {'client_order_id': client_order_id},
    'legs': [
      {
        'instrument': instrument,
        'size': abs(qty),
        'limit_price': price,
        'is_buying_asset': qty > 0,
      }
    ],
  }
  return limit


async def place_order(
  shared: Shared, instrument: str, order: Order, settings: Settings = {}
) -> OrderResponse:
  """Sign and send a single-leg order; its client order id is the SDK id.

  The caller's `client_order_id` is sent unchanged (GRVT takes integers, and reserves
  `[2^63, 2^64)` for API clients), else a fresh one in that range is used. A `MARKET`
  order reads the instrument's tick (cached) to round its price. The reply is the order
  as accepted (`PENDING`, nothing filled yet): a refusal after acceptance, such as a
  post-only order that would cross or a margin check, only shows as a `REJECTED` state,
  as does an immediate-or-cancel order (`MARKET`, or `LIMIT` sent so) that found
  nothing at its price (reason `IOC_CANCEL`).

  Raises:
    AuthError: The client has no private key to sign with.
    ValueError: `time_in_force` is set on a `MARKET` or `POST_ONLY` order.
    OrderRejected: The venue refused the order before accepting it.
  """
  shared.require_signer()
  client_order_id = order.get('client_order_id') or random_client_order_id()
  tick = None
  if order['type'] == 'MARKET':
    tick = (await shared.instrument(instrument))['tick_size']
  new = new_order(instrument, order, client_order_id, settings, tick=tick)
  try:
    reply = await shared.call(lambda: shared.client.trading.create_order(new))
  except BadRequest as exc:
    if refused(exc):
      raise OrderRejected(*exc.args) from exc
    raise
  return OrderResponse(id=client_order_id, details=reply)


async def cancel_order(shared: Shared, id: str) -> Any:
  """Cancel by client order id. The venue acknowledges any id, known or not."""
  shared.require_session()
  return await shared.call(
    lambda: shared.client.trading.cancel_order({'client_order_id': id})
  )


async def cancel_orders(shared: Shared, ids: Sequence[str]) -> list[Any]:
  """Cancel by client order id with `bulk_orders`, 100 ids per request."""
  shared.require_session()
  batches = [list(ids[i : i + CANCEL_BATCH]) for i in range(0, len(ids), CANCEL_BATCH)]
  acks: list[Any] = []
  for batch in batches:
    acks.append(
      await shared.call(
        lambda: shared.client.trading.bulk_orders({'client_order_i_ds': batch})
      )
    )
  return acks


async def cancel_open_orders(shared: Shared, instrument: str) -> Any:
  """The venue's cancel-all, scoped to the instrument by kind, base and quote."""
  shared.require_session()
  kind, base, quote = scope(await shared.instrument(instrument))
  return await shared.call(
    lambda: shared.client.trading.cancel_all_orders(kind=kind, base=base, quote=quote)
  )


async def query_order(shared: Shared, instrument: str, id: str) -> OrderState | None:
  """Look an order up by client order id; cancelled and filled orders stay queryable.

  An unknown id (`1004`) or an order on another instrument is `None`.
  """
  shared.require_session()
  try:
    o: GrvtOrder = await shared.call(
      lambda: shared.client.trading.order({'client_order_id': id})
    )
  except BadRequest as exc:
    if exc.args and exc.args[0] == NOT_FOUND:
      return None
    raise
  if o['legs'][0]['instrument'] != instrument:
    return None
  return parse_order(o)


async def open_orders(shared: Shared, instrument: str) -> Sequence[OrderState]:
  """The instrument's open orders."""
  shared.require_session()
  kind, base, quote = scope(await shared.instrument(instrument))
  rows = await shared.call(
    lambda: shared.client.trading.open_orders(kind=kind, base=base, quote=quote)
  )
  return [parse_order(o) for o in rows if o['legs'][0]['instrument'] == instrument]
