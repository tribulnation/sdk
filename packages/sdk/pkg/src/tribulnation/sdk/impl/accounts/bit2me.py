"""Bit2Me account configuration; release evidence scopes this module to its venue."""

from typing_extensions import Literal
from dataclasses import dataclass

from .base import VenueAccount, resolve_env_var


@dataclass(frozen=True)
class Bit2Me(VenueAccount):
  venue: Literal['bit2me'] = 'bit2me'
  api_key: str = '$BIT2ME_API_KEY'
  """Bit2Me API key"""
  api_secret: str = '$BIT2ME_SECRET_KEY'
  """Bit2Me API secret (note: the client reads `BIT2ME_SECRET_KEY`, not `BIT2ME_API_SECRET`)"""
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
