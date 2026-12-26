"""What the venue, exchange and market objects share."""

from collections.abc import Iterable
from dataclasses import dataclass

from typing_extensions import AsyncContextManager
from tribulnation.sdk import SDK

from ..core import Shared, VenueId


@dataclass(frozen=True, kw_only=True)
class Public(SDK):
  """Share one client between venue, exchange and market objects."""

  shared: Shared

  @property
  def venue_id(self) -> VenueId:
    """`'variational'`, or `'variational_testnet'`."""
    return self.shared.venue_id

  @property
  def account_id(self) -> str:
    """Root SDK account key this object was opened under, else `venue_id`."""
    return self.shared.account_id or self.shared.venue_id

  def resources(self) -> Iterable[AsyncContextManager[object]]:
    """Enter the shared client through the SDK lifecycle."""
    yield self.shared
