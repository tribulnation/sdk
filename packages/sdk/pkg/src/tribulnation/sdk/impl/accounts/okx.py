"""OKX account configuration; release evidence scopes this module to its venue."""

from typing_extensions import Literal
from dataclasses import dataclass

from .base import VenueAccount, resolve_env_var


@dataclass(frozen=True)
class Okx(VenueAccount):
  """OKX account on one of its sites, live or demo trading. An API key, its secret and its
  passphrase serve account reads and trading; a `public` account needs none and serves
  market data only."""

  venue: Literal['okx', 'okx_testnet'] = 'okx'
  site: Literal['global', 'eea', 'us', 'tr'] = 'global'
  """Where the account was registered: `global` (www.okx.com), `eea` (my.okx.com), `us` for
  the US and Australia (app.okx.com), or `tr` (tr.okx.com), which has no demo trading. A
  key only works on its own site."""
  api_key: str | None = None
  """API key; defaults to the venue's `API_KEY` variable (`OKX_API_KEY`, or
  `OKX_TESTNET_API_KEY`)."""
  api_secret: str | None = None
  """The key's secret; defaults to the venue's `API_SECRET` variable."""
  passphrase: str | None = None
  """The key's passphrase; defaults to the venue's `PASSPHRASE` variable."""
  validate: bool = True
  """Whether to type-validate incoming responses."""

  def __post_init__(self):
    """Refuse a site without demo trading."""
    if self.venue == 'okx_testnet' and self.site == 'tr':
      raise ValueError('OKX documents no demo trading on its `tr` site')

  @property
  def prefix(self) -> str:
    """The credential variables' prefix: `OKX` on live, `OKX_TESTNET` on demo."""
    return 'OKX' if self.venue == 'okx' else 'OKX_TESTNET'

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

  @property
  def resolved_passphrase(self) -> str | None:
    """The key's passphrase, never mixing live and demo. A `public` account has none.

    Raises:
      ValueError: It is not set, or is blank.
    """
    if not self.public:
      return self.required('passphrase', self.passphrase)

  def required(
    self, field: Literal['api_key', 'api_secret', 'passphrase'], value: str | None
  ) -> str:
    """Resolve a credential, from the venue's variable when none is configured. Left out,
    the client would take one from the environment, which may be another account's.

    Raises:
      ValueError: It is blank, or names a variable that is unset or blank.
    """
    source = f'${self.prefix}_{field.upper()}' if value is None else value
    resolved = resolve_env_var(source, require=True)
    if not resolved or not resolved.strip():
      raise ValueError(f'The OKX {field} is blank')
    return resolved

  def verify_env_vars(self):
    """Fail before constructing clients when a private account misses a credential."""
    self.resolved_api_key
    self.resolved_api_secret
    self.resolved_passphrase
