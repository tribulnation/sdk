"""Bitstamp account configuration; release evidence scopes this module to its venue."""

from typing_extensions import Literal
from dataclasses import dataclass, field

from .base import VenueAccount, resolve_env_var


@dataclass(frozen=True)
class Bitstamp(VenueAccount):
  """Bitstamp account, or subaccount, of one API key, for spot balances and orders.
  `public=True` uses none, for public market data only."""

  venue: Literal['bitstamp'] = 'bitstamp'
  api_key: str | None = field(default=None, repr=False)
  """API key; defaults to `BITSTAMP_API_KEY`."""
  api_secret: str | None = field(default=None, repr=False)
  """The key's secret; defaults to `BITSTAMP_API_SECRET`."""

  @property
  def resolved_api_key(self) -> str | None:
    """The API key; required unless `public`."""
    return resolve_env_var(self.api_key or '$BITSTAMP_API_KEY', require=not self.public)

  @property
  def resolved_api_secret(self) -> str | None:
    """The key's secret; required unless `public`."""
    return resolve_env_var(
      self.api_secret or '$BITSTAMP_API_SECRET', require=not self.public
    )

  def verify_env_vars(self):
    """Fail before constructing clients when a private account lacks a credential."""
    self.resolved_api_key
    self.resolved_api_secret
