"""Ondo Perps account configuration; release evidence scopes this module to its venue."""

from typing_extensions import Literal
from dataclasses import dataclass, field

from .base import VenueAccount, resolve_env_var


@dataclass(frozen=True)
class OndoPerps(VenueAccount):
  """Ondo Perps account, live or on its sandbox. An API key and its secret serve candles,
  account reads and orders; a `public` account needs neither and serves all other market data."""

  venue: Literal['ondo-perps', 'ondo-perps-testnet'] = 'ondo-perps'
  api_key: str | None = field(default=None, repr=False)
  """API key id; defaults to the venue's `API_KEY` variable (`ONDO_PERPS_API_KEY`, or
  `ONDO_PERPS_TESTNET_API_KEY`)."""
  api_secret: str | None = field(default=None, repr=False)
  """The key's secret; defaults to the venue's `API_SECRET` variable."""
  validate: bool = True
  """Whether to type-validate incoming responses."""

  @property
  def prefix(self) -> str:
    """The credential variables' prefix: `ONDO_PERPS` live, `ONDO_PERPS_TESTNET`."""
    return 'ONDO_PERPS' if self.venue == 'ondo-perps' else 'ONDO_PERPS_TESTNET'

  @property
  def resolved_api_key(self) -> str | None:
    """The API key id, never mixing live and sandbox. A `public` account has none.

    Raises:
      ValueError: It is not set, or is blank.
    """
    if not self.public:
      return self.required('api_key', self.api_key)

  @property
  def resolved_api_secret(self) -> str | None:
    """The key's secret, never mixing live and sandbox. A `public` account has none.

    Raises:
      ValueError: It is not set, or is blank.
    """
    if not self.public:
      return self.required('api_secret', self.api_secret)

  def required(self, name: Literal['api_key', 'api_secret'], value: str | None) -> str:
    """Resolve a credential, from the venue's variable when none is configured. Left out,
    the client would take one from the environment, which may be another account's.

    Raises:
      ValueError: It is blank, or names a variable that is unset or blank.
    """
    source = f'${self.prefix}_{name.upper()}' if value is None else value
    resolved = resolve_env_var(source, require=True)
    if not resolved or not resolved.strip():
      raise ValueError(f'The Ondo Perps {name} is blank')
    return resolved

  def verify_env_vars(self):
    """Fail before constructing clients when a private account misses a credential."""
    self.resolved_api_key
    self.resolved_api_secret
