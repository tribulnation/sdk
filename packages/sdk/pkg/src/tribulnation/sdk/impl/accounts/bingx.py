"""BingX account configuration; release evidence scopes this module to its venue."""

from typing_extensions import Literal
from dataclasses import dataclass

from .base import VenueAccount, resolve_env_var


@dataclass(frozen=True)
class Bingx(VenueAccount):
  """BingX account, live or demo trading. An API key and its secret serve account reads
  and trading; a `public` account needs neither and serves market data only."""

  venue: Literal['bingx', 'bingx_testnet'] = 'bingx'
  api_key: str | None = None
  """API key; defaults to the venue's `API_KEY` variable (`BINGX_API_KEY`, or
  `BINGX_TESTNET_API_KEY`)."""
  api_secret: str | None = None
  """The key's secret; defaults to the venue's `API_SECRET` variable."""
  validate: bool = True
  """Whether to type-validate incoming responses."""

  @property
  def prefix(self) -> str:
    """The credential variables' prefix: `BINGX` on live, `BINGX_TESTNET` on demo."""
    return 'BINGX' if self.venue == 'bingx' else 'BINGX_TESTNET'

  @property
  def resolved_api_key(self) -> str | None:
    """The API key, never mixing live and demo. A `public` account has none.

    Raises:
      ValueError: It is not set, or is blank.
    """
    if not self.public:
      return self.required('api_key', self.api_key)

  @property
  def resolved_api_secret(self) -> str | None:
    """The key's secret, never mixing live and demo. A `public` account has none.

    Raises:
      ValueError: It is not set, or is blank.
    """
    if not self.public:
      return self.required('api_secret', self.api_secret)

  def required(self, field: Literal['api_key', 'api_secret'], value: str | None) -> str:
    """Resolve a credential, from the venue's variable when none is configured. Left out,
    the client would take one from the environment, which may be another account's.

    Raises:
      ValueError: It is blank, or names a variable that is unset or blank.
    """
    source = f'${self.prefix}_{field.upper()}' if value is None else value
    resolved = resolve_env_var(source, require=True)
    if not resolved or not resolved.strip():
      raise ValueError(f'The BingX {field} is blank')
    return resolved

  def verify_env_vars(self):
    """Fail before constructing clients when a private account misses a credential."""
    self.resolved_api_key
    self.resolved_api_secret
