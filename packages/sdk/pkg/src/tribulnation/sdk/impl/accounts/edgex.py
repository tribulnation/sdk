"""edgeX account configuration; release evidence scopes this module to its venue."""

from typing_extensions import Literal
from dataclasses import dataclass, field

from .base import VenueAccount, resolve_env_var


@dataclass(frozen=True)
class Edgex(VenueAccount):
  """edgeX account. The API key reads it, and the signer key signs its orders. With
  `public`, market data only."""

  venue: Literal['edgex'] = 'edgex'
  trading_account_id: str = '$EDGEX_ACCOUNT_ID'
  """The edgeX account the API key belongs to."""
  api_key: str = field(default='$EDGEX_API_KEY', repr=False)
  """edgeX API key"""
  api_secret: str = field(default='$EDGEX_API_SECRET', repr=False)
  """edgeX API secret"""
  passphrase: str = field(default='$EDGEX_PASSPHRASE', repr=False)
  """edgeX API passphrase"""
  signer_private_key: str | None = field(default=None, repr=False)
  """The key that signs orders (hex). Optional: only placing orders needs it. Defaults to
  `$EDGEX_SIGNER_PRIVATE_KEY`, but only when `api_key` is left at its default too: another
  account's API key never gets that signer."""
  validate: bool = True
  """Whether to type-validate incoming responses."""

  @property
  def resolved_trading_account_id(self) -> str | None:
    """The edgeX account id; required unless `public`."""
    return resolve_env_var(self.trading_account_id, require=not self.public)

  @property
  def resolved_api_key(self) -> str | None:
    """The API key; required unless `public`."""
    return resolve_env_var(self.api_key, require=not self.public)

  @property
  def resolved_api_secret(self) -> str | None:
    """The API secret; required unless `public`."""
    return resolve_env_var(self.api_secret, require=not self.public)

  @property
  def resolved_passphrase(self) -> str | None:
    """The API passphrase; required unless `public`."""
    return resolve_env_var(self.passphrase, require=not self.public)

  @property
  def resolved_signer_private_key(self) -> str | None:
    """The signer key; always optional."""
    signer = self.signer_private_key
    if signer is None and self.api_key == Edgex.api_key:
      signer = '$EDGEX_SIGNER_PRIVATE_KEY'
    return resolve_env_var(signer, require=False)

  def verify_env_vars(self):
    """Fail before constructing clients when a private account lacks a credential."""
    self.resolved_trading_account_id
    self.resolved_api_key
    self.resolved_api_secret
    self.resolved_passphrase
