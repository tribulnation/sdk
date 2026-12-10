"""Coinbase account configuration; release evidence scopes this module to its venue."""

from typing_extensions import Literal
from dataclasses import dataclass

from .base import VenueAccount, resolve_env_var


@dataclass(frozen=True)
class Coinbase(VenueAccount):
  venue: Literal['coinbase'] = 'coinbase'
  key_name: str = '$COINBASE_API_KEY_NAME'
  """CDP API key name"""
  private_key: str = '$COINBASE_PRIVATE_KEY'
  """CDP API key's private key"""

  @property
  def resolved_key_name(self) -> str | None:
    return resolve_env_var(self.key_name, require=not self.public)

  @property
  def resolved_private_key(self) -> str | None:
    return resolve_env_var(self.private_key, require=not self.public)

  def verify_env_vars(self):
    self.resolved_key_name
    self.resolved_private_key
