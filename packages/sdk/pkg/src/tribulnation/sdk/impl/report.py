from typing_extensions import Mapping, TypedDict, TYPE_CHECKING
from dataclasses import dataclass, field
from pathlib import Path

from tribulnation.sdk.reporting import Report
from tribulnation.sdk.reporting.config import ProvidersConfig
from .accounts import Account, load_accounts
from .dispatch.report import ReportDispatch


if TYPE_CHECKING:
  from tribulnation.ethereum.reporting import EvmConfig
  from tribulnation.dydx.report import DydxConfig
  from tribulnation.hyperliquid.report import HyperliquidConfig

  class Config(TypedDict, total=False):
    evm: EvmConfig
    dydx: DydxConfig
    hyperliquid: HyperliquidConfig
else:
  Config = dict


@dataclass
class ReportSDK(ReportDispatch):
  accounts: Mapping[str, Account]
  providers: ProvidersConfig | None = field(default=None, kw_only=True)
  config: 'Config' = field(default_factory=Config, kw_only=True)

  @classmethod
  def load(cls, path: Path | str = 'sdk.toml') -> 'ReportSDK':
    """Construct a `ReportSDK` from a TOML file's `[accounts.<id>]` tables.

    Args:
      path: Path to a TOML file with an `[accounts]` table.
    """
    return cls(accounts=load_accounts(path))

  def venue(self, id: str, /) -> Report:
    if (account := self.accounts.get(id)) is None:
      raise ValueError(f'No account found for venue id: {id}')
    return self.dispatch(account, id)

  @property
  def all(self) -> dict[str, Report]:
    return {id: self.venue(id) for id in self.accounts}
