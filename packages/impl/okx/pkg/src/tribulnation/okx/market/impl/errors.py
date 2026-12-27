"""Which of OKX's errors refuse an order, which leave it in doubt, and which say that it is
gone. No I/O."""

from datetime import datetime

from typed_core import exceptions as typed
from typed_okx.core.envelope import AUTH_CODES, RATE_LIMIT_CODES
from tribulnation.sdk.core import (
  ApiError,
  Error,
  OrderNotFound,
  OrderRejected,
  translate_exception,
)

ID_USED = frozenset({'51016', '51011', '50071', '50042'})
"""The client order ID is taken: an earlier order under it may be open."""
BUSY = '50013'
"""The system is busy. OKX does not say that nothing was done."""
UNREAD = (AUTH_CODES | RATE_LIMIT_CODES) - {BUSY}
"""The key or a rate limit was refused, which OKX checks before it reads the order."""
LATE = frozenset({'50036', '50037'})
"""The request came after its deadline, or the local clock is behind."""
STALE_CONFIG = frozenset({'51000', '51010'})
"""The account may no longer have the modes that were read."""
LEVERAGE_LIMIT = '51186'
"""The leverage is above what the position allows."""
SIZE_LIMITS = frozenset(
  {
    *('51004', '51105', '51106', '51107', '51129', '51187', '54006', '54030'),
    '54031',
  }
)
"""A limit on positions, or on a market's open interest. An order that was accepted counts
towards it, so these codes do not prove that there is none."""

REFUSED = frozenset(
  {
    # Permission, account settings and local rules
    *('50030', '50033', '50051', '50052', '51155', '54024', '54028', '54092'),
    '54101',
    # Instrument unknown or not offered
    *('51001', '51021', '51166', '54000', '54007'),
    # Not allowed in this account or margin mode
    *('51010', '51041', '51128', '51133', '51139', '54005', '54075'),
    # Malformed size or price
    *('51007', '51020', '51101', '51120', '51121', '51150', '51204'),
    # Order type not allowed in the opening phase of a new listing
    *('51110', '51124', '51196', '51197'),
  }
)
"""The codes that prove a refusal: by their documented meaning, none can answer a request
that OKX accepted before. Any other code leaves the order in doubt, so add one only with
that proof. The sizes among them rely on `sz` in base units or contracts and on a `px` in
every order."""

GONE = frozenset({'51400', '51401', '51402', '51603'})
"""What a cancel answers for an order that ended or never existed."""
NOT_FOUND = '51603'
"""What a query answers for an order that OKX does not have, or no longer."""


def error_code(exc: BaseException | None) -> str | None:
  """OKX's code in a typed error, or in the one an SDK error was raised from."""
  if isinstance(exc, typed.ApiError) and exc.code is not None:
    return str(exc.code)
  elif isinstance(exc, Error):
    return error_code(exc.__cause__)


def translated(exc: Exception) -> Error:
  """The SDK error of the same class, raised from `exc`."""
  error = translate_exception(exc) or ApiError(repr(exc))
  error.__cause__ = exc
  return error


def placement_error(
  exc: Exception, *, client_order_id: str, deadline: datetime
) -> Error:
  """The SDK error of an order that failed, raised from `exc`.

  The code decides, not the class, which can come from the HTTP status alone.
  `OrderRejected` is only for the codes of `REFUSED`, and those of `UNREAD` are translated
  as they are. Any other keeps its class, since the order may exist, and says how to find
  it.

  Args:
    exc: What the typed client raised, or the order's own error in a batch.
    client_order_id: The ID the order was sent with.
    deadline: When OKX stops accepting the request.
  """
  code = error_code(exc)
  if code in REFUSED:
    rejected = OrderRejected(*exc.args)
    rejected.__cause__ = exc
    return rejected
  error = translated(exc)
  if code in UNREAD:
    return error
  notes = [f'client order id {client_order_id}: {outcome(exc, deadline)}']
  if code in LATE:
    notes.insert(0, 'the order came late, or the local clock is behind: check it')
  error.args = (*error.args, *notes)
  return error


def outcome(exc: Exception, deadline: datetime) -> str:
  """What is known of an order that OKX did not refuse, and what to do about it."""
  if isinstance(exc, typed.NetworkError) and exc.sent is False:
    return 'the order was not sent'
  else:
    return (
      'the order may exist. Look for it in open_orders() and trades_history() after '
      f'{deadline:%Y-%m-%d %H:%M:%S} UTC; not finding it before then proves nothing'
    )


def cancel_error(error: Error) -> Error:
  """`error`, or `OrderNotFound` when it says that the order is gone.

  An order that is already being cancelled, or whose cancel timed out, can still fill: it
  stays an `ApiError`.
  """
  if error_code(error) in GONE:
    gone = OrderNotFound(*error.args)
    gone.__cause__ = error.__cause__
    return gone
  else:
    return error
