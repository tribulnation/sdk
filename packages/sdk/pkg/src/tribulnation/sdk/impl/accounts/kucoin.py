"""KuCoin account configuration; release evidence scopes this module to its venue."""

from typing_extensions import Literal
from dataclasses import dataclass

from .base import VenueAccount, resolve_env_var


@dataclass(frozen=True)
class Kucoin(VenueAccount):
  """Kucoin account, Classic or Unified Trading Account (UTA).

  One API key (key, secret and the passphrase chosen when creating it) serves the spot
  and futures hosts. A sub-account's own API key reads and trades that sub-account;
  `public=True` needs none, for public market data.
  """

  venue: Literal['kucoin'] = 'kucoin'
  api_key: str = '$KUCOIN_API_KEY'
  api_secret: str = '$KUCOIN_API_SECRET'
  api_passphrase: str = '$KUCOIN_API_PASSPHRASE'
  validate: bool = True
  mode: Literal['classic', 'unified'] | None = None
  """`'classic'` or `'unified'` (UTA). `None` lets the Market surface detect it once, on
  the first account read or trade. Needs `tribulnation-kucoin>=0.9.0` when set."""
  order_transport: Literal['rest', 'ws'] | None = None
  """How orders and cancels reach KuCoin: `'rest'`, or `'ws'` for the trade WebSocket
  with REST as the fallback whenever it is not logged in. `None` reads
  `KUCOIN_ORDER_TRANSPORT`, defaulting to `'rest'`. Needs `tribulnation-kucoin>=0.10.0`."""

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
