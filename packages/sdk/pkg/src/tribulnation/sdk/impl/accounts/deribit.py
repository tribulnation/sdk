"""Deribit account configuration; release evidence scopes this module to its venue."""

from typing_extensions import Literal
from dataclasses import dataclass

from .base import VenueAccount, resolve_env_var


@dataclass(frozen=True)
class Deribit(VenueAccount):
  """Deribit account with separate mainnet and testnet credential defaults."""

  venue: Literal['deribit', 'deribit_testnet'] = 'deribit'
  client_id: str | None = None
  """API client id; defaults to the network's `DERIBIT_CLIENT_ID` variable"""
  client_secret: str | None = None
  """API client secret; defaults to the network's `DERIBIT_CLIENT_SECRET` variable"""
  validate: bool = True
  """Whether to type-validate incoming responses."""

  @property
  def resolved_client_id(self) -> str | None:
    """Select the credential default for this account's environment."""
    default = (
      '$TEST_DERIBIT_CLIENT_ID'
      if self.venue == 'deribit_testnet'
      else '$DERIBIT_CLIENT_ID'
    )
    return resolve_env_var(self.client_id or default, require=not self.public)

  @property
  def resolved_client_secret(self) -> str | None:
    """Never fall back from a missing mainnet secret to a testnet secret."""
    default = (
      '$TEST_DERIBIT_CLIENT_SECRET'
      if self.venue == 'deribit_testnet'
      else '$DERIBIT_CLIENT_SECRET'
    )
    return resolve_env_var(self.client_secret or default, require=not self.public)

  def verify_env_vars(self):
    """Validate the credentials for the selected environment."""
    self.resolved_client_id
    self.resolved_client_secret
