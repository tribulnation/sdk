from typing_extensions import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from tribulnation.sdk.wallet import Wallet
from .accounts import Account, load_accounts
from .dispatch.wallet import WalletDispatch


@dataclass
class WalletSDK(WalletDispatch):
  accounts: Mapping[str, Account] = field(default_factory=dict[str, Account])

  @classmethod
  def load(cls, path: Path | str = 'sdk.toml') -> 'WalletSDK':
    """Construct a `WalletSDK` from a TOML file's `[accounts.<id>]` tables.

    Args:
      path: Path to a TOML file with an `[accounts]` table.
    """
    return cls(accounts=load_accounts(path))

  @property
  def all(self) -> dict[str, Wallet]:
    return {id: self.venue(id) for id in self.accounts}

  def venue(self, id: str, /) -> Wallet:
    if (account := self.accounts.get(id)) is None:
      raise ValueError(f'No account found for venue id: {id}')
    return self.dispatch(account)

  def venues(self) -> list[str]:
    return list(self.accounts)
