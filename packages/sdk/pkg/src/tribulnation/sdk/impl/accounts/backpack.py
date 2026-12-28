"""Backpack account configuration; release evidence scopes this module to its venue."""

from typing_extensions import Literal
from dataclasses import dataclass

from .base import VenueAccount, resolve_env_var


@dataclass(frozen=True)
class Backpack(VenueAccount):
  """Backpack account. Its API secret serves account reads and trading; a `public` account
  needs none and serves market data only."""

  venue: Literal['backpack'] = 'backpack'
  api_secret: str = '$BACKPACK_API_SECRET'
  """The API secret Backpack shows once; the API key derives from it."""
  region: Literal['global', 'eu'] = 'global'
  """Where the account was registered: `eu` for one of eu.backpack.exchange."""
  validate: bool = True
  """Whether to type-validate incoming responses."""

  @property
  def resolved_api_secret(self) -> str | None:
    """The API secret. A `public` account has none.

    Raises:
      ValueError: It is not set, or is blank.
    """
    if not self.public:
      secret = resolve_env_var(self.api_secret, require=True)
      if not secret or not secret.strip():
        raise ValueError('The Backpack api_secret is blank')
      return secret

  def verify_env_vars(self):
    """Fail before constructing clients when a private account misses its secret."""
    self.resolved_api_secret
