"""Bybit account configuration; release evidence scopes this module to its venue."""

from typing_extensions import Literal
from dataclasses import dataclass

from .base import VenueAccount, resolve_env_var


@dataclass(frozen=True)
class Bybit(VenueAccount):
  venue: Literal['bybit'] = 'bybit'
  api_key: str = '$BYBIT_API_KEY'
  """Bybit API key"""
  api_secret: str = '$BYBIT_API_SECRET'
  """Bybit API secret"""
  validate: bool = True
  """Whether to type-validate incoming responses."""

  @property
  def resolved_api_key(self) -> str | None:
    return resolve_env_var(self.api_key, require=not self.public)

  @property
  def resolved_api_secret(self) -> str | None:
    return resolve_env_var(self.api_secret, require=not self.public)

  def verify_env_vars(self):
    self.resolved_api_key
    self.resolved_api_secret
