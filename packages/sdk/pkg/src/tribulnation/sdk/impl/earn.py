from typing_extensions import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from tribulnation.sdk.earn import Earn
from .accounts import Account, load_accounts
from .dispatch.earn import EarnDispatch


@dataclass
class EarnSDK(EarnDispatch):
  accounts: Mapping[str, Account] = field(default_factory=dict[str, Account])

  @classmethod
  def load(cls, path: Path | str = 'sdk.toml') -> 'EarnSDK':
    """Construct an `EarnSDK` from a TOML file's `[accounts.<id>]` tables.

    Args:
      path: Path to a TOML file with an `[accounts]` table.
    """
    return cls(accounts=load_accounts(path))

  @property
  def all(self) -> dict[str, Earn]:
    out: dict[str, Earn] = {}
    for id, account in self.accounts.items():
      try:
        out[id] = self.venue(id)
      except NotImplementedError:
        ...
    return out

  def venue(self, id: str, /) -> Earn:
    if (account := self.accounts.get(id)) is None:
      raise ValueError(f'No account found for venue id: {id}')
    return self.dispatch(account)

  def venues(self) -> list[str]:
    return list(self.accounts)
