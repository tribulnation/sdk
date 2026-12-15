"""An account's volume quota: the budget of venue actions its trading volume earns."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal


@dataclass(frozen=True, kw_only=True)
class VolumeQuota:
  """How many more rate-limited actions the venue lets the account send, as `Exchange.volume_quota` read it.

  Some venues budget order actions by trading volume: each action spends one unit, and
  trading earns more. Units are the venue's own: Lighter counts quota (one per order
  create, modify or cancel-all transaction), Hyperliquid counts `/exchange` requests.
  The budget belongs to the venue account that spends it (a Lighter L1 address with
  all its sub-accounts, a Hyperliquid address), so every exchange of the account
  answers the same.
  """

  remaining: int
  """Actions the account may still send before the venue throttles it, in the venue's units. Never negative."""
  observed_at: datetime
  """When this was read (UTC): from the venue, or from the reply to the account's last order action that reported it."""
  cap: int | None = None
  """The budget `remaining` counts against, in the same units, where the venue reports one: Lighter's refill cap (trading volume refills up to it), Hyperliquid's request cap (grows with volume). `None` when unknown."""
  used: int | None = None
  """Actions already spent against `cap`, where the venue reports it; `None` when unknown."""
  volume: Decimal | None = None
  """Cumulative trading volume, in USD, that earned the budget, where the venue reports it; `None` when unknown."""
