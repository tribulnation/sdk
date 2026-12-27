"""Placing and cancelling orders over HTTP. No order is ever sent twice from here."""

from datetime import datetime, timedelta, timezone

from typing_extensions import Awaitable, Callable, Literal, Sequence, TypeVar
from typed_core import exceptions as typed
from typed_core.validation import validator
from typed_okx.core.envelope import error as okx_error
from typed_okx.trade.schemas import CanceledOrder, PlacedOrder
from tribulnation.sdk.core import Error, OrderNotFound
from tribulnation.sdk.market import Order, OrderResponse, Settings

from tribulnation.okx.core import OkxSettings
from .account import check_orders
from .errors import (
  LEVERAGE_LIMIT,
  SIZE_LIMITS,
  STALE_CONFIG,
  cancel_error,
  error_code,
  placement_error,
  translated,
)
from .mixin import (
  ACCOUNT_INSTRUMENTS,
  CONFIG,
  LEVERAGE,
  PENDING_ORDERS,
  POSITIONS,
  OkxMarketBase,
)
from .orders import NativeOrder, native_order, okx_settings

Reply = TypeVar('Reply', PlacedOrder, CanceledOrder)

ORDER_DEADLINE = timedelta(seconds=5)
"""How long OKX may take to accept an order. It discards a later one, so an order that
cannot be found after this time does not appear any more. OKX's clock counts: a local one
that is ahead gives an order that much longer."""
BATCH = 20
"""Orders per request, OKX's maximum."""

PLACED = validator(list[PlacedOrder])
CANCELED = validator(list[CanceledOrder])


async def itemized(
  call: Callable[[], Awaitable[list[Reply]]],
  reply: validator[list[Reply]],
  ids: Sequence[str],
  *,
  key: Literal['clOrdId', 'ordId'],
) -> Sequence[Reply | typed.ApiError]:
  """Each order's own answer, or its own error.

  When every order fails, the client raises with the code of one of them: the others'
  are in its last argument.

  Args:
    call: The request.
    reply: Validates that argument.
    ids: The orders sent, in turn.
    key: The field of the answers that names them.

  Raises:
    typed.Error: The request failed as a whole.
    typed.ValidationError: The answers are not those of the orders sent.
  """
  try:
    rows = await call()
  except typed.ApiError as exc:
    if exc.args and isinstance(exc.args[-1], list):
      rows = reply.python(exc.args[-1])
    else:
      raise
  if [row[key] for row in rows] != list(ids):
    raise typed.ValidationError('The answers of OKX do not match the orders sent')
  return [
    row if row['sCode'] == '0' else okx_error(row['sCode'], row['sMsg']) for row in rows
  ]


def forget_stale(market: OkxMarketBase, code: str | None):
  """Drop the shared reads that a refusal shows to be out of date."""
  reads = market.cache.reads
  if code in STALE_CONFIG:
    reads.forget(CONFIG)
  elif code == LEVERAGE_LIMIT:
    reads.forget((LEVERAGE, market.market_id))
  elif code in SIZE_LIMITS:
    reads.forget(POSITIONS)
    reads.forget(PENDING_ORDERS)
    reads.forget((ACCOUNT_INSTRUMENTS, market.instrument.row['instType']))


async def send(
  market: OkxMarketBase,
  orders: Sequence[NativeOrder],
  call: Callable[[datetime], Awaitable[list[PlacedOrder]]],
) -> Sequence[OrderResponse | Error]:
  """Send one request and answer for each of its orders.

  Not an `SDK.method`, unlike `call_okx`: a caller's retries would repeat it and place a
  second order.

  Args:
    call: The request, given its deadline.
  """
  ids = [order.client_order_id for order in orders]
  deadline = datetime.now(timezone.utc) + ORDER_DEADLINE
  try:
    answers = await itemized(lambda: call(deadline), PLACED, ids, key='clOrdId')
  except Exception as exc:
    answers = [exc] * len(orders)

  results: list[OrderResponse | Error] = []
  for id, answer in zip(ids, answers, strict=True):
    if isinstance(answer, Exception):
      forget_stale(market, error_code(answer))
      results.append(placement_error(answer, client_order_id=id, deadline=deadline))
    else:
      results.append(OrderResponse(id=answer['ordId'], details=answer))
  return results


async def preflight(market: OkxMarketBase, settings: Settings) -> OkxSettings:
  """The checked settings of an order, once the account's modes allow it.

  Raises:
    ValueError: A setting is unknown, or not of its type.
    NotImplementedError: The account's modes do not serve such orders.
  """
  venue = okx_settings(settings, kind=market.exchange_id)
  check_orders(await market.account_config(), market.exchange_id)
  return venue


async def place(market: OkxMarketBase, order: NativeOrder) -> OrderResponse:
  """Place one validated order."""
  trade = market.client.trade
  [result] = await send(
    market,
    [order],
    lambda deadline: trade.place_order(order.request, exp_time=deadline),
  )
  if isinstance(result, Error):
    raise result
  return result


async def place_all(
  market: OkxMarketBase, orders: Sequence[Order], settings: OkxSettings
) -> Sequence[OrderResponse | Exception]:
  """Place orders in batches, one after the other. An invalid one is not sent."""
  trade = market.client.trade
  instrument = await market.current()
  checked: list[NativeOrder | ValueError] = []
  for order in orders:
    try:
      checked.append(native_order(order, instrument, settings))
    except ValueError as exc:
      checked.append(exc)
  valid = [order for order in checked if isinstance(order, NativeOrder)]
  sent: list[OrderResponse | Error] = []
  for offset in range(0, len(valid), BATCH):
    batch = valid[offset : offset + BATCH]
    requests = [order.request for order in batch]
    sent += await send(
      market,
      batch,
      lambda deadline: trade.place_orders([*requests], exp_time=deadline),
    )
  answers = iter(sent)
  return [
    next(answers) if isinstance(order, NativeOrder) else order for order in checked
  ]


async def cancel(market: OkxMarketBase, id: str) -> CanceledOrder:
  """Cancel one order.

  Raises:
    OrderNotFound: The order ended or never existed.
  """
  trade = market.client.trade
  [result] = await cancel_batch(
    market,
    [id],
    lambda: trade.cancel_order({'instId': market.market_id, 'ordId': id}),
  )
  if isinstance(result, Error):
    raise result
  return result


async def cancel_all(
  market: OkxMarketBase, ids: Sequence[str]
) -> Sequence[CanceledOrder | Error]:
  """Cancel orders in batches, answering for each."""
  trade = market.client.trade
  results: list[CanceledOrder | Error] = []
  for offset in range(0, len(ids), BATCH):
    batch = ids[offset : offset + BATCH]
    results += await cancel_batch(
      market,
      batch,
      lambda: trade.cancel_orders(
        [{'instId': market.market_id, 'ordId': id} for id in batch]
      ),
    )
  return results


async def cancel_batch(
  market: OkxMarketBase,
  ids: Sequence[str],
  call: Callable[[], Awaitable[list[CanceledOrder]]],
) -> Sequence[CanceledOrder | Error]:
  """Send one request that cancels, which a caller's retries may repeat."""
  try:
    answers = await market.call_okx(lambda: itemized(call, CANCELED, ids, key='ordId'))
  except Error as exc:
    return [cancel_error(exc)] * len(ids)
  return [
    cancel_error(translated(answer)) if isinstance(answer, Exception) else answer
    for answer in answers
  ]


async def cancel_open(
  market: OkxMarketBase, ids: Sequence[str]
) -> Sequence[CanceledOrder]:
  """Cancel orders that were open a moment ago: one that has ended since is no failure.

  Raises:
    Error: An order may still be open; the first such error.
  """
  acknowledged: list[CanceledOrder] = []
  failed: list[Error] = []
  for result in await cancel_all(market, ids):
    if not isinstance(result, Error):
      acknowledged.append(result)
    elif not isinstance(result, OrderNotFound):
      failed.append(result)
  if failed:
    raise failed[0]
  return acknowledged
