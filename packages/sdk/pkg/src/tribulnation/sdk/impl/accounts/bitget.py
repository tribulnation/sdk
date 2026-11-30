"""Bitget account configuration; release evidence scopes this module to its venue."""

from typing_extensions import Literal
from dataclasses import dataclass

from .base import VenueAccount, resolve_env_var


@dataclass(frozen=True)
class Bitget(VenueAccount):
  venue: Literal['bitget'] = 'bitget'
  access_key: str = '$BITGET_ACCESS_KEY'
  """Bitget API access key"""
  secret_key: str = '$BITGET_SECRET_KEY'
  """Bitget API secret key"""
  passphrase: str = '$BITGET_PASSPHRASE'
  """Bitget API passphrase"""
  validate: bool = True
  """Whether to type-validate incoming responses."""
  uta: bool | None = None
  """Is this account in UTA mode? If None, it will be auto-detected on first use."""

  @property
  def resolved_access_key(self) -> str | None:
    return resolve_env_var(self.access_key, require=not self.public)

  @property
  def resolved_secret_key(self) -> str | None:
    return resolve_env_var(self.secret_key, require=not self.public)

  @property
  def resolved_passphrase(self) -> str | None:
    return resolve_env_var(self.passphrase, require=not self.public)

  def verify_env_vars(self):
    self.resolved_access_key
    self.resolved_secret_key
    self.resolved_passphrase
