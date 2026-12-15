"""KuCoin account configuration; release evidence scopes this module to its venue."""

from typing_extensions import Literal
from dataclasses import dataclass

from .base import VenueAccount, resolve_env_var


KucoinConnection = Literal[
  'rest',
  'futures_rest',
  'broker_rest',
  'spot_ws',
  'futures_ws',
  'uta_private_ws',
  'trade_ws',
  'uta_trade_ws',
]
"""A KuCoin connection whose host an account can override, as typed-kucoin names it:
the spot, futures and broker REST base URLs, the Classic spot and futures WebSockets,
the UTA private push, and Classic and UTA order entry."""


@dataclass(frozen=True)
class Kucoin(VenueAccount):
  """Kucoin account, Classic or Unified Trading Account (UTA).

  One API key (key, secret and the passphrase chosen when creating it) serves the spot
  and futures hosts. A sub-account's own API key reads and trades that sub-account;
  `public=True` needs none, for public market data.
  """

  venue: Literal['kucoin'] = 'kucoin'
  api_key: str = '$KUCOIN_API_KEY'
  """KuCoin API key"""
  api_secret: str = '$KUCOIN_API_SECRET'
  """KuCoin API secret"""
  api_passphrase: str = '$KUCOIN_API_PASSPHRASE'
  """Passphrase chosen when creating the API key"""
  validate: bool = True
  """Whether to type-validate incoming responses."""
  mode: Literal['classic', 'unified'] | None = None
  """`'classic'` or `'unified'` (UTA). `None` lets the Market surface detect it once, on
  the first account read or trade. Needs `tribulnation-kucoin>=0.9.0` when set."""
  order_transport: Literal['rest', 'ws'] | None = None
  """How orders and cancels reach KuCoin: `'rest'`, or `'ws'` for the trade WebSocket
  with REST as the fallback whenever it is not logged in. `None` reads
  `KUCOIN_ORDER_TRANSPORT`, defaulting to tribulnation-kucoin's default (`'ws'` from 0.14.0,
  `'rest'` before). Needs `tribulnation-kucoin>=0.10.0`."""
  hosts: dict[KucoinConnection, str] | None = None
  """Dedicated hostnames (no scheme, no path) per connection, e.g. the ones KuCoin
  assigns a colocated account: `{'rest': ..., 'futures_rest': ..., 'futures_ws': ...}`.
  Every surface built from the account uses them; other connections keep their public
  host. `None` keeps the public hosts, or `KUCOIN_HOSTS` with a typed-kucoin release that
  reads it. Needs the tribulnation-kucoin release that adds `hosts`, over a typed-kucoin
  release with host overrides."""

  @property
  def resolved_api_key(self) -> str | None:
    """Resolve the API key without requiring credentials for public reads."""
    return resolve_env_var(self.api_key, require=not self.public)

  @property
  def resolved_api_secret(self) -> str | None:
    """Resolve the signing secret."""
    return resolve_env_var(self.api_secret, require=not self.public)

  @property
  def resolved_api_passphrase(self) -> str | None:
    """Resolve the API passphrase."""
    return resolve_env_var(self.api_passphrase, require=not self.public)

  def verify_env_vars(self):
    """Validate every required credential before constructing a client."""
    self.resolved_api_key
    self.resolved_api_secret
    self.resolved_api_passphrase
