"""Variational account configuration; release evidence scopes this module to its venue."""

from typing_extensions import Literal
from dataclasses import dataclass, field

from .base import VenueAccount, resolve_env_var


@dataclass(frozen=True)
class Variational(VenueAccount):
  """Variational account, isolated by environment. A `public` one has no key: it lists the
  markets and serves their quotes, volume and funding."""

  venue: Literal['variational', 'variational_testnet'] = 'variational'
  private_key: str | None = field(default=None, repr=False)
  """Private half of an API key; defaults to `VARIATIONAL_PRIVATE_KEY`, or
  `VARIATIONAL_TESTNET_PRIVATE_KEY` on testnet. Not used by a `public` account."""
  validate: bool = True
  """Whether to type-validate incoming responses."""

  @property
  def resolved_private_key(self) -> str | None:
    """The key, never mixing environments; required unless `public`."""
    if self.public:
      return None
    elif self.venue == 'variational':
      default = '$VARIATIONAL_PRIVATE_KEY'
    else:
      default = '$VARIATIONAL_TESTNET_PRIVATE_KEY'
    return resolve_env_var(self.private_key or default, require=True)

  def verify_env_vars(self):
    """Fail before constructing clients when a private account lacks its key."""
    self.resolved_private_key
