from typing_extensions import Any, TypedDict, Literal, NotRequired
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from tribulnation.sdk.core import BadRequest
from tribulnation.sdk.util import Num


class Order(TypedDict):
  qty: Num
  """Quantity of the order in the base asset. Negative -> sell, positive -> buy."""
  price: Num
  """Limit price; for `MARKET`, the worst acceptable price."""
  type: Literal['MARKET', 'LIMIT', 'POST_ONLY']
  """`LIMIT` may rest; `POST_ONLY` only adds liquidity. `MARKET` is immediate and price-protected: it never rests, and never fills worse than `price` (the most a buy pays, the least a sell accepts); it may fill partly or not at all. See `Market.place_order`."""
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
  min_after: timedelta | None = None
  """Shortest timer the venue accepts; `None` without a minimum."""
  max_after: timedelta | None = None
  """Longest timer the venue accepts; `None` without a maximum."""

  @classmethod
  def checked(
    cls,
    after: timedelta,
    *,
    scope: Literal['market', 'account'],
    min_after: timedelta | None = None,
    max_after: timedelta | None = None,
  ) -> 'CancelAfter':
    """The timer `after` from now, within the venue's bounds; `timedelta(0)` disarms it.

    Args:
      after: Time from now to the deadline; `timedelta(0)` disarms.
      scope: What the timer cancels.
      min_after: Shortest timer the venue accepts.
      max_after: Longest timer the venue accepts.

    Raises:
      BadRequest: `after` is negative, or outside `[min_after, max_after]`.
    """
    if after < timedelta(0):
      raise BadRequest(f'Cancel-all timer must not be negative: {after}')
    if after and min_after is not None and after < min_after:
      raise BadRequest(f'Cancel-all timer must be at least {min_after}, not {after}')
    if max_after is not None and after > max_after:
      raise BadRequest(f'Cancel-all timer must be at most {max_after}, not {after}')
    deadline = datetime.now(timezone.utc) + after if after else None
    return cls(scope=scope, deadline=deadline, min_after=min_after, max_after=max_after)
