"""Shared base object and order settings."""

from dataclasses import dataclass

from typing_extensions import AsyncContextManager, Iterable, TypedDict
from tribulnation.sdk import SDK

from ..core import Shared
from ..network import VenueId


class Settings(TypedDict, total=False):
  """GMX order settings, under `settings['gmx']`."""

  reduce_only: bool
  """Only close: refuse the order when there is no opposite position."""


@dataclass(frozen=True, kw_only=True)
class Public(SDK):
  """Share one resource owner across venue, exchange and market objects."""

  shared: Shared

  @property
  def venue_id(self) -> VenueId:
    """The venue ID, `'gmx'` or `'gmx_testnet'`."""
    return self.shared.venue_id

  @property
  def account_id(self) -> str:
    """Root SDK account key this object was opened under, else `venue_id`."""
    return self.shared.account_id or self.shared.venue_id

  def resources(self) -> Iterable[AsyncContextManager[object]]:
    """Enter the shared owner through the SDK lifecycle."""
    yield self.shared
