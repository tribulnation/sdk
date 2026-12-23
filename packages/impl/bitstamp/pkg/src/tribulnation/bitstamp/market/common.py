"""The base of Bitstamp's venue, exchange and market objects."""

from dataclasses import dataclass

from typing_extensions import AsyncContextManager, Iterable, Literal
from tribulnation.sdk import SDK

from ..core import Shared


@dataclass(frozen=True, kw_only=True)
class Public(SDK):
  """Share one resource owner across venue, exchange and market objects."""

  shared: Shared

  @property
  def venue_id(self) -> Literal['bitstamp']:
    """Always `'bitstamp'`."""
    return 'bitstamp'

  @property
  def account_id(self) -> str:
    """Root SDK account key this object was opened under, else `venue_id`."""
    return self.shared.account_id or self.venue_id

  def resources(self) -> Iterable[AsyncContextManager[object]]:
    """Enter the shared owner through the SDK lifecycle."""
    yield self.shared
