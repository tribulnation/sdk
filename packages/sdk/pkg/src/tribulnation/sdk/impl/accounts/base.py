"""Account configuration shared by every venue: env-var resolution, `VenueId`, the
account bases and `load_accounts`. Release evidence treats it as shared."""

from typing_extensions import Literal, TypedDict, TYPE_CHECKING
from dataclasses import dataclass
from pathlib import Path
import sys

import pydantic

if sys.version_info >= (3, 11):
  import tomllib
else:
  import tomli as tomllib

if TYPE_CHECKING:
  from . import Account


def resolve_env_var(value: str | None, *, require: bool) -> str | None:
  """Resolve an environment variable if the value is in the form $ENV_VAR."""
  import os

  if value is not None and value.startswith('$'):
    var = value.removeprefix('$')
    if (resolved := os.getenv(var)) is None and require:
      raise ValueError(f'Environment variable {var} is not set')
    return resolved
  return value


def resolve_url(value: str | None) -> str | None:
  """Resolve an optional venue URL setting; a `$ENV_VAR` that is set must resolve."""
  return resolve_env_var(value, require=True)


class RestWsUrls(TypedDict):
  """Resolved REST and WebSocket overrides; `None` keeps the default."""

  rest_url: str | None
  ws_url: str | None


VenueId = Literal[
  'dydx',
  'dydx_testnet',
  'hyperliquid',
  'hyperliquid_testnet',
  'deribit',
  'deribit_testnet',
  'aster',
  'aster_testnet',
  'extended',
  'extended_testnet',
  'lighter',
  'lighter_testnet',
  'margin-trade',
  'margin-trade-testnet',
  'grvt',
  'grvt_testnet',
  'mexc',
  'nado',
  'nado_testnet',
  'risex',
  'risex_testnet',
  'edgex',
  'pacifica',
  'pacifica_testnet',
  'backpack',
  'evedex',
  'ondo-perps',
  'ondo-perps-testnet',
  'okx',
  'okx_testnet',
  'gate',
  'gate_testnet',
  'bingx',
  'bingx_testnet',
  'gtrade',
  'bitstamp',
  'gmx',
  'gmx_testnet',
  'phoenix',
  'bit2me',
  'bitget',
  'binance',
  'bybit',
  'coinbase',
  'kraken',
  'kraken_testnet',
  'kucoin',
]
"""A trading venue, testnets included: the `venue` of a trading account and the
`venue_id` its venues, exchanges and markets report."""


@dataclass(kw_only=True, frozen=True)
class BaseAccount:
  """Account configuration; immutable once constructed."""

  __pydantic_config__ = pydantic.ConfigDict(use_attribute_docstrings=True)
  """Field docstrings become JSON schema descriptions (`tn engine schema`)."""

  public: bool = False
  """Whether to allow public usage (i.e. whether unset credentials are OK)."""

  def verify_env_vars(self) -> None:
    """Verify that all required environment variables are set."""
    raise NotImplementedError('Subclasses must implement verify_env_vars()')


@dataclass(kw_only=True, frozen=True)
class VenueAccount(BaseAccount):
  """An account on a trading venue; each subclass narrows `venue` to its own venues."""

  venue: VenueId
  """The venue this account trades on, e.g. `'dydx'` or `'dydx_testnet'`."""


def load_accounts(path: Path | str) -> 'dict[str, Account]':
  """Load and validate accounts from a TOML file's `[accounts.<id>]` tables.

  Mirrors the fail-fast behavior expected of any accounts source: every parsed
  account has `verify_env_vars()` called immediately, so a missing required
  environment variable raises here rather than on first use.

  Args:
    path: Path to a TOML file with an `[accounts]` table, e.g.:
      ```toml
      [accounts.hl]
      venue = "hyperliquid"
      address = "$HYPERLIQUID_ADDRESS"
      private_key = "$HYPERLIQUID_PRIVATE_KEY"
      ```

  Returns:
    Accounts keyed by id, ready to pass as an SDK's `accounts` field.

  Raises:
    ValueError: If the file does not exist.
  """
  from . import Account

  p = Path(path)
  if not p.exists():
    raise ValueError(f'Config file not found at "{p}"')
  with open(p, 'rb') as f:
    data = tomllib.load(f)
  accounts = pydantic.TypeAdapter(dict[str, Account]).validate_python(
    data.get('accounts', {})
  )
  return configured_accounts(accounts, p.parent)


def configured_accounts(
  accounts: 'dict[str, Account]', directory: Path
) -> 'dict[str, Account]':
  """Resolve config-relative state paths, then check explicit credential references."""
  from .evedex import Evedex

  resolved = {
    id: acc.relative_to(directory) if isinstance(acc, Evedex) else acc
    for id, acc in accounts.items()
  }
  for acc in resolved.values():
    acc.verify_env_vars()
  return resolved
