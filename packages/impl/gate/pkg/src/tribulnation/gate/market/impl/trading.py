"""Placing and cancelling orders over HTTP. No order is ever sent twice from here."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from typing_extensions import Awaitable, Callable, TypeVar
from tribulnation.sdk.core import Error

from tribulnation.gate.core import Mixin
from .errors import NO_ORDER, cancel_error, error_code, placement_error
from .parse import Placed

T = TypeVar('T')

ORDER_DEADLINE = timedelta(seconds=5)
"""How long Gate may take to receive an order. Gate's clock counts: a local one that is ahead
gives an order that much longer."""


@dataclass(frozen=True, kw_only=True)
class ReadyOrder:
  """An order that passed every check, with the ID that finds it if the reply is lost."""

  client_order_id: str
  send: Callable[[datetime], Awaitable[Placed]]
  """Sends it, given the time after which Gate refuses it."""


async def place(order: ReadyOrder) -> Placed:
  """Send one order, once.

  Not an `SDK.method`, unlike `call_gate`: a caller's retries would repeat it and place a
  second order.
  """
  deadline = datetime.now(timezone.utc) + ORDER_DEADLINE
  try:
    return await order.send(deadline)
  except Exception as exc:
    raise placement_error(exc, client_order_id=order.client_order_id, deadline=deadline)


async def cancel(venue: Mixin, call: Callable[[], Awaitable[T]]) -> T:
  """Send one cancel, which a caller's retries may repeat.

  Raises:
    OrderNotFound: The order ended or never existed.
  """
  try:
    return await venue.call_gate(call)
  except Error as exc:
    raise cancel_error(exc)


async def find(venue: Mixin, call: Callable[[], Awaitable[T]]) -> T | None:
  """The answer to a read of one order, `None` when Gate does not have it."""
  try:
    return await venue.call_gate(call)
  except Error as exc:
    if error_code(exc) != NO_ORDER:
      raise
