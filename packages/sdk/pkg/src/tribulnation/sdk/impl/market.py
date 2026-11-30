from typing_extensions import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from tribulnation.sdk.market import TradingMarkets, TradingVenue
from .ownership import VenueOwner
from .accounts import Account, load_accounts
from .dispatch.market import MarketDispatch


@dataclass(frozen=True)
class MarketSDK(TradingMarkets, VenueOwner[TradingVenue], MarketDispatch):
  accounts: Mapping[str, Account] = field(default_factory=dict[str, Account])

  @classmethod
  def load(cls, path: Path | str = 'sdk.toml') -> 'MarketSDK':
    """Construct a `MarketSDK` from a TOML file's `[accounts.<id>]` tables.

    Args:
      path: Path to a TOML file with an `[accounts]` table.
    """
    return cls(accounts=load_accounts(path))

  def _venue(self, id: str, /) -> TradingVenue:
    if (account := self.accounts.get(id)) is None:
      raise ValueError(f'No account found for venue id: {id}')
    return self.dispatch(account, id)

  async def venue(self, id: str, /) -> TradingVenue:
    """Borrow a cached venue inside an entered root, otherwise construct a fresh one.

    The venue is built with `account_id=id`, so it and the exchanges and markets it
    creates report IDs that round-trip through this SDK.
    """
    return await self.venue_registry.get(id, lambda: self._venue(id))

  async def venues(self) -> Sequence[str]:
    return list(self.accounts)

  @property
  def all(self) -> dict[str, TradingVenue]:
    """Construct caller-managed venues outside a root context, or return live ones.

    Inside an entered root, first acquire any new venue with `await venue(id)`;
    synchronous construction cannot acquire its async resources.
    """
    return {
      id: self.venue_registry.unmanaged(id, lambda: self._venue(id))
      for id in self.accounts
    }
