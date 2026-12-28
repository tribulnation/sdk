"""Which of Gate's labels refuse an order, which leave it in doubt, and which say that it is
gone. No I/O."""

from datetime import datetime

from typed_core import exceptions as typed
from typed_gate.core.envelope import AUTH_CODES, RATE_LIMIT_CODES
from tribulnation.sdk.core import (
  ApiError,
  Error,
  OrderNotFound,
  OrderRejected,
  PositionLimitExceeded,
  translate_exception,
)

REFUSED = frozenset(
  {
    # Malformed
    *('INVALID_PARAM_VALUE', 'INVALID_PARAM', 'INVALID_PROTOCOL', 'INVALID_ARGUMENT'),
    *('INVALID_REQUEST_BODY', 'MISSING_REQUIRED_PARAM', 'BAD_REQUEST'),
    # Size and price
    *('INVALID_PRECISION', 'AMOUNT_TOO_LITTLE', 'AMOUNT_TOO_MUCH'),
    *('SIZE_TOO_SMALL', 'SIZE_TOO_LARGE', 'PRICE_TOO_DEVIATED'),
    *('PRICE_OVER_LIQUIDATION', 'PRICE_OVER_BANKRUPT'),
    # Market unknown or closing
    *('INVALID_CURRENCY', 'INVALID_CURRENCY_PAIR'),
    *('CONTRACT_NOT_FOUND', 'CONTRACT_IN_DELISTING'),
    # Too little balance or margin
    *('BALANCE_NOT_ENOUGH', 'QUANTITY_NOT_ENOUGH', 'MARGIN_BALANCE_NOT_ENOUGH'),
    *('INITIAL_MARGIN_TOO_LOW', 'TRADE_RESTRICTED', 'INSUFFICIENT_AVAILABLE'),
    *('LIQUIDATE_IMMEDIATELY', 'USER_NOT_FOUND'),
    'TOO_MANY_ORDERS',
    # Post-only that would take
    *('POC_FILL_IMMEDIATELY', 'ORDER_POC_IMMEDIATE', 'INCREASE_POSITION'),
    # Nothing to match at once
    *('FOK_NOT_FILL', 'ORDER_FOK', 'CONTRACT_NO_COUNTER', 'ORDER_BOOK_NOT_FOUND'),
    # Reduce-only without a position to reduce
    *('POSITION_EMPTY', 'POSITION_NOT_FOUND', 'REDUCE_EXCEEDED'),
    'EXPIRED_ORDER',
  }
)
"""The labels that refuse an order, by their documented meaning. Any other label leaves it in
doubt, so add one only if it cannot answer an order that Gate accepted."""
POSITION_LIMIT = 'RISK_LIMIT_EXCEEDED'
"""The order would take the position past the risk limit."""
UNREAD = AUTH_CODES | RATE_LIMIT_CODES
"""The key or a rate limit was refused, before the order was read."""
NOT_SENT = 'Invalid request, not sent'
"""How the client's own errors start, for a request that never left."""

NO_ORDER = frozenset({'ORDER_NOT_FOUND'})
"""Gate does not have the order, or no longer."""
GONE = NO_ORDER | {'ORDER_CLOSED', 'ORDER_CANCELLED', 'ORDER_FINISHED'}
"""What a cancel answers for an order that ended or never existed."""
NO_ACCOUNT = frozenset({'USER_NOT_FOUND'})
"""The account has never had money for futures."""
NO_POSITION = NO_ACCOUNT | {'POSITION_NOT_FOUND', 'POSITION_EMPTY'}
"""What reading a contract's position answers when there has never been one."""
NO_CHANGE = 'NO_CHANGE'
"""The account setting already has that value."""


def error_code(exc: BaseException | None) -> str | None:
  """Gate's label in a typed error, or in the one an SDK error was raised from."""
  if isinstance(exc, typed.ApiError) and exc.code is not None:
    return str(exc.code)
  elif isinstance(exc, Error):
    return error_code(exc.__cause__)


def translated(exc: Exception) -> Error:
  """The SDK error of the same class, raised from `exc`."""
  if isinstance(exc, Error):
    return exc
  error = translate_exception(exc) or ApiError(repr(exc))
  error.__cause__ = exc
  return error


def never_sent(exc: Exception) -> bool:
  """Whether the client says that the request did not leave."""
  if isinstance(exc, typed.NetworkError):
    return exc.sent is False
  else:
    said = str(exc.args[0]) if exc.args else ''
    return isinstance(exc, typed.BadRequest) and said.startswith(NOT_SENT)


def placement_error(
  exc: Exception, *, client_order_id: str, deadline: datetime
) -> Error:
  """The SDK error of an order that failed, raised from `exc`.

  The label decides, not the class, which can come from the HTTP status alone. An error that
  neither refuses the order nor proves that it was not read keeps its class, since the order
  may exist, and says how to find it.

  Args:
    exc: What the call raised.
    client_order_id: The ID the order was sent with.
    deadline: When Gate stops accepting the request.
  """
  code = error_code(exc)
  if code in REFUSED or code == POSITION_LIMIT:
    kind = PositionLimitExceeded if code == POSITION_LIMIT else OrderRejected
    rejected = kind(*exc.args)
    rejected.__cause__ = exc
    return rejected
  error = translated(exc)
  if code not in UNREAD and not never_sent(exc):
    error.args = (
      *error.args,
      f'client order id {client_order_id}: the order may exist. Before sending it again, '
      'look for it in open_orders() and trades_history() after '
      f'{deadline:%Y-%m-%d %H:%M:%S} UTC; not finding it before then proves nothing',
    )
  return error


def cancel_error(error: Error) -> Error:
  """`error`, or `OrderNotFound` when it says that the order is gone."""
  if error_code(error) in GONE:
    gone = OrderNotFound(*error.args)
    gone.__cause__ = error.__cause__
    return gone
  else:
    return error
