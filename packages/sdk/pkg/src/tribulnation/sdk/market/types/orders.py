from typing_extensions import Any, TypedDict, Literal, NotRequired
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import math

from tribulnation.sdk.core import BadRequest
from tribulnation.sdk.util import Num


class Order(TypedDict):
  qty: Num
  """Quantity of the order in the base asset. Negative -> sell, positive -> buy."""
  price: Num
  type: Literal['MARKET', 'LIMIT', 'POST_ONLY']
  """Market orders are only partially supported. If not supported, the market will place a limit order at the indicated price."""
  client_order_id: NotRequired[str | None]
  """Your own ID for the order, sent unchanged as the venue's client order ID and reported back on its fills as `Trade.client_order_id`. Format and uniqueness rules are the venue's; `Market.random_client_order_id()` generates a valid one. `None` is the same as leaving it out. Venues without client order IDs ignore it."""


@dataclass(kw_only=True)
class OrderResponse:
  """The venue's answer to a placed order."""

  id: str
  details: Any = None
  """The venue's raw placement response."""
  filled_qty: Decimal | None = None
  """Unsigned base quantity the order filled at placement, as the venue's placement response reports it. `None` when the venue does not report execution at placement: accepting an order is not executing it. Final only for immediate orders (IOC or `MARKET`); for a resting order it is what filled on arrival, and later fills are not reflected."""


@dataclass(kw_only=True)
class OrderState:
  id: str
  price: Decimal
  qty: Decimal
  """Signed quantity (netagive -> sell, positive -> buy)"""
  filled_qty: Decimal
  """Signed quantity (netagive -> sell, positive -> buy)"""
  active: bool
  """Whether the order is active in the market."""
  details: Any = None


@dataclass(frozen=True, kw_only=True)
class CancelAfter:
  """A venue's cancel-all timer (dead man's switch), as `Market.cancel_all_after` left it."""

  scope: Literal['market', 'account']
  """What the timer cancels when it fires: this market's orders (`'market'`), or every order of the account on the venue (`'account'`), other markets' included."""
  deadline: datetime | None
  """When the timer fires (UTC) unless pushed back or disarmed first; `None` when disarmed. Computed locally just before the request: the venue's own deadline may differ by the request's latency."""
  min_seconds: float | None = None
  """Shortest timer the venue accepts, in seconds; `None` without a minimum."""
  max_seconds: float | None = None
  """Longest timer the venue accepts, in seconds; `None` without a maximum."""

  @classmethod
  def checked(
    cls,
    seconds: float,
    *,
    scope: Literal['market', 'account'],
    min_seconds: float | None = None,
    max_seconds: float | None = None,
  ) -> 'CancelAfter':
    """The timer `seconds` from now, within the venue's bounds; `0` disarms it.

    Args:
      seconds: Seconds from now to the deadline; `0` disarms.
      scope: What the timer cancels.
      min_seconds: Shortest timer the venue accepts.
      max_seconds: Longest timer the venue accepts.

    Raises:
      BadRequest: `seconds` is negative or not finite, or outside `[min_seconds, max_seconds]`.
    """
    if not math.isfinite(seconds) or seconds < 0:
      raise BadRequest(
        f'Cancel-all timer seconds must be finite and not negative: {seconds:g}'
      )
    if seconds and min_seconds is not None and seconds < min_seconds:
      raise BadRequest(
        f'Cancel-all timer must be at least {min_seconds:g} s, not {seconds:g}'
      )
    if max_seconds is not None and seconds > max_seconds:
      raise BadRequest(
        f'Cancel-all timer must be at most {max_seconds:g} s, not {seconds:g}'
      )
    deadline = (
      datetime.now(timezone.utc) + timedelta(seconds=seconds) if seconds else None
    )
    return cls(
      scope=scope,
      deadline=deadline,
      min_seconds=min_seconds,
      max_seconds=max_seconds,
    )
