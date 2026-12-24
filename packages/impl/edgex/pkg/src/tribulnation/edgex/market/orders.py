"""Order placement, cancellation and lookup, by edgeX's order id."""

import logging
import secrets
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from typing_extensions import Literal, Mapping, Sequence
from typed_edgex.core.exc import AuthError as ClientAuthError
from typed_edgex.core.exc import BadRequest as ClientBadRequest
from typed_edgex.meta.metadata import Contract
from typed_edgex.order.create import CreatedOrder, LimitOrderRequest
from typed_edgex.schemas import CancelResults, TimeInForce
from typed_edgex.schemas import Order as OrderRow
from tribulnation.sdk.core import (
  ApiError,
  BadRequest,
  OpenInterestCapped,
  OrderNotFound,
  OrderRejected,
  PositionLimitExceeded,
)
from tribulnation.sdk.market import Order, OrderResponse, OrderState
from tribulnation.sdk.util import to_decimal

from ..core import Settings, Shared
from .common import FINAL, counter, parse_order

log = logging.getLogger(__name__)

ORDER_LIFETIME = timedelta(days=22)
"""How long an order rests: edgeX has no order without an expiry."""
PAGE = 200
"""Orders per request, the most edgeX serves."""
TIME_IN_FORCE: Mapping[Literal['LIMIT', 'POST_ONLY', 'MARKET'], TimeInForce] = {
  'LIMIT': 'GOOD_TIL_CANCEL',
  'POST_ONLY': 'POST_ONLY',
  'MARKET': 'IMMEDIATE_OR_CANCEL',
}
"""How long the limit order each SDK order type is sent as stays open."""
REMEMBERED_IDS = 10_000
"""Client ids of sent orders remembered, to tell a repeat from a new order."""
REFUSALS: Mapping[str, type[OrderRejected]] = {
  'INSUFFICIENT_BALANCE': OrderRejected,
  'INVALID_PARAMETER': OrderRejected,
  'ORDER_AVAILABLE_AMOUNT_NOT_ENOUGH': OrderRejected,
  'ORDER_MARGIN_AVAILABLE_AMOUNT_NOT_ENOUGH': OrderRejected,
  'ORDER_POSSIBLE_LEAD_TO_ACCOUNT_LIQUIDATED': OrderRejected,
  'ORDER_LIMIT_PRICE_EXCEED_MAX_BUY_PRICE': OrderRejected,
  'ORDER_LIMIT_PRICE_EXCEED_MIN_SELL_PRICE': OrderRejected,
  'ORDER_LIMIT_PRICE_BELOW_MIN_SELL_PRICE': OrderRejected,
  'ORDER_SIZE_BELOW_MIN_ORDER_SIZE': OrderRejected,
  'ORDER_SIZE_EXCEED_MAX_ORDER_SIZE': OrderRejected,
  'ORDER_IS_REDUCE_ONLY_CANNOT_OPEN_POSITION': OrderRejected,
  'ORDER_REDUCE_ONLY_CONFLICT': OrderRejected,
  'ORDER_REDUCE_ONLY_FAILED': OrderRejected,
  'ORDER_CONTRACT_NOT_ENABLE_TRADE': OrderRejected,
  'ORDER_CONTRACT_NOT_ENABLE_OPEN_POSITION': OrderRejected,
  'ORDER_MAX_ACTIVE_ORDER_COUNT_LIMIT_EXCEED': OrderRejected,
  'ORDER_LEAD_TO_POSITION_EXCEED_MAX_SIZE': PositionLimitExceeded,
  'ORDER_LEAD_TO_POSITION_EXCEED_MAX_SIZE_FOR_LEVERAGE': PositionLimitExceeded,
  'ORDER_OPEN_INTEREST_LIMIT_EXCEED': OpenInterestCapped,
}
"""What each code that refuses an order for good raises. edgeX's documentation names only
`INSUFFICIENT_BALANCE` and `INVALID_PARAMETER`; the rest are codes edgeX's own site shows.
Any other code leaves the order in doubt, above all `ORDER_IDEMPOTENT_DATA_CONFLICT` and
`ALREADY_EXISTS`: an order with that id may rest."""
CANCELLED = frozenset({'SUCCESS', 'SUCCESS_ORDER_CANCELED', 'SUCCESS_ORDER_CANCELING'})
"""Results of an order that is, or is being, cancelled."""
GONE = frozenset({'FAILED_ORDER_NOT_FOUND', 'FAILED_ORDER_FILLED'})
"""Results of an order that no longer rests."""


def random_client_order_id() -> str:
  """A fresh client order id: a random integer below `2^63`, in decimal."""
  return str(secrets.randbits(63))


def error_code(exc: BadRequest) -> int | str | None:
  """The code edgeX refused the request with, `None` without one."""
  cause = exc.__cause__
  if isinstance(cause, ClientBadRequest):
    return cause.code


def check_order(contract: Contract, *, qty: Decimal, price: Decimal):
  """Refuse an order off the contract's grid, before signing.

  Raises:
    ValueError: The size is zero, the price is not positive, or either is off-grid.
  """
  name, tick, step = (
    contract['contractName'],
    contract['tickSize'],
    contract['stepSize'],
  )
  if qty == 0:
    raise ValueError(f'edgeX {name}: an order needs a non-zero qty')
  if price <= 0:
    raise ValueError(f'edgeX {name}: an order needs a positive price, not {price}')
  if price % tick != 0:
    raise ValueError(
      f'edgeX {name}: price {price} is not a multiple of the tick {tick}'
    )
  if qty % step != 0:
    raise ValueError(f'edgeX {name}: qty {qty} is not a multiple of the step {step}')


async def place_order(
  shared: Shared, contract: Contract, order: Order, settings: Settings
) -> OrderResponse:
  """Sign and send one limit order; see `EdgexPerpMarket.place_order`.

  Its id and expiry are chosen once, so that a retry sends the identical request.
  """
  if unknown := sorted(settings.keys() - Settings.__optional_keys__):
    raise ValueError(f'edgeX has no order setting {", ".join(unknown)}')
  qty, price = to_decimal(order['qty']), to_decimal(order['price'])
  check_order(contract, qty=qty, price=price)
  shared.require_signer()
  given_id = order.get('client_order_id')
  client_id = given_id or random_client_order_id()
  request: LimitOrderRequest = {
    'contractId': contract['contractId'],
    'type': 'LIMIT',
    'side': 'BUY' if qty > 0 else 'SELL',
    'size': abs(qty),
    'price': price,
    'timeInForce': TIME_IN_FORCE[order['type']],
    'clientOrderId': client_id,
    'reduceOnly': settings.get('reduce_only', False),
    'expireTime': datetime.now(timezone.utc) + ORDER_LIFETIME,
  }

  may_rest = client_id in shared.sent_ids
  """Whether an earlier order with this id, of this call or another, may be placed."""

  async def send() -> CreatedOrder:
    """Send the order, noting when it may be placed without an answer that says so."""
    nonlocal may_rest
    try:
      return await shared.client.order.create(request)
    except ClientAuthError:
      raise
    except ClientBadRequest as exc:
      if exc.code not in REFUSALS:
        may_rest = True
      raise
    except BaseException:  # cancellation included: the order may be placed
      may_rest = True
      log.warning(
        'edgeX %s: no answer to the order with client id %s, which may be placed',
        contract['contractName'],
        client_id,
      )
      raise

  if given_id:
    shared.sent_ids[given_id] = shared.sent_ids.get(given_id, 0) + 1
    if len(shared.sent_ids) > REMEMBERED_IDS:
      del shared.sent_ids[next(iter(shared.sent_ids))]
  try:
    placed = await shared.call(send)
  except BadRequest as exc:
    code = error_code(exc)
    if not isinstance(code, str) or code not in REFUSALS:
      raise
    # A count other than one: another call sent the id meanwhile, or it was forgotten.
    if may_rest or (given_id and shared.sent_ids.get(given_id) != 1):
      raise BadRequest(
        *exc.args, f'an earlier order with client id {client_id} may rest'
      ) from exc
    shared.sent_ids.pop(client_id, None)
    raise REFUSALS[code](*exc.args) from exc
  return OrderResponse(id=placed['orderId'], details=placed)


async def fetch_order(shared: Shared, contract: Contract, id: str) -> OrderRow | None:
  """The order's row; `None` when edgeX does not know it, or it is another contract's."""
  try:
    rows = await shared.call(lambda: shared.client.order.get([id]))
  except BadRequest as exc:
    if error_code(exc) != 'ORDER_NOT_FOUND':
      raise
  else:
    for row in rows:
      if row['id'] == id and row['contractId'] == contract['contractId']:
        return row


async def query_order(shared: Shared, contract: Contract, id: str) -> OrderState | None:
  """The order's state, open or closed."""
  row = await fetch_order(shared, contract, id)
  if row is not None:
    return parse_order(row, contract['contractName'])


async def settled_fill(shared: Shared, contract: Contract, id: str) -> Decimal | None:
  """The order's unsigned fill once it is final and all it matched has settled, else
  `None`: matched size is counted before it is filled, or fails to settle.

  Raises:
    MissingData: edgeX did not send one of the three sizes.
  """
  row = await fetch_order(shared, contract, id)
  if row is not None and row['status'] in FINAL:
    name = contract['contractName']
    filled = counter(row, 'cumFillSize', name)
    if counter(row, 'cumMatchSize', name) == filled + counter(row, 'cumFailSize', name):
      return filled


async def open_orders(shared: Shared, contract: Contract) -> Sequence[OrderState]:
  """The contract's active `LIMIT` orders."""
  rows = await shared.client.order.active_paged(
    filter_contract_id_list=[contract['contractId']],
    filter_type_list=['LIMIT'],
    size=PAGE,
  ).via(shared.call)
  return [parse_order(row, contract['contractName']) for row in rows]


async def cancel_orders(shared: Shared, ids: Sequence[str]) -> CancelResults | None:
  """Cancel orders in one request, none for no ids, and check each one's result.

  Raises:
    OrderNotFound: The orders that were not cancelled no longer rest.
    ApiError: Another order was not cancelled, or edgeX did not say.
  """
  if ids:
    try:
      reply = await shared.call(lambda: shared.client.order.cancel(list(ids)))
    except BadRequest as exc:
      # With several ids, the code does not say which of them are gone.
      if len(ids) == 1 and error_code(exc) == 'ORDER_NOT_FOUND':
        raise OrderNotFound(*exc.args) from exc
      raise
    results = {id: reply['cancelResultMap'].get(id) for id in ids}
    failed = {id: result for id, result in results.items() if result not in CANCELLED}
    if failed:
      error = OrderNotFound if GONE.issuperset(failed.values()) else ApiError
      raise error(f'edgeX did not cancel: {failed}')
    return reply


async def cancel_open_orders(
  shared: Shared, contract: Contract
) -> CancelResults | None:
  """Cancel exactly what `open_orders` lists, in one request. Both filters matter:
  without them edgeX cancels the whole account's orders, stops included.

  Raises:
    ApiError: An order that may still rest was not cancelled.
  """
  try:
    reply = await shared.call(
      lambda: shared.client.order.cancel_all(
        filter_contract_id_list=[contract['contractId']],
        filter_order_type_list=['LIMIT'],
      )
    )
  except BadRequest as exc:
    if error_code(exc) != 'ORDER_NOT_FOUND':
      raise
  else:
    failed = {
      id: result
      for id, result in reply['cancelResultMap'].items()
      if result not in CANCELLED | GONE
    }
    if failed:
      raise ApiError(f'edgeX did not cancel: {failed}')
    return reply
