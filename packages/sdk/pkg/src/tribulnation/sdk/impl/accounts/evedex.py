"""EVEDEX account configuration; release evidence scopes this module to its venue."""

from typing_extensions import Literal
from dataclasses import dataclass, field, replace
from pathlib import Path

from .base import VenueAccount, resolve_env_var


@dataclass(frozen=True)
class Evedex(VenueAccount):
  """EVEDEX account on the production exchange (evedex.com). An API key alone serves
  every account read and unsigned account actions; the wallet's `private_key` also reads,
  places and cancels orders and opens the private fills stream. With `public` and
  neither, market data only."""

  venue: Literal['evedex'] = 'evedex'
  api_key: str | None = field(default=None, repr=False)
  """API key, for account reads; defaults to `EVEDEX_API_KEY`. Optional with a
  private key."""
  private_key: str | None = field(default=None, repr=False)
  """The wallet's private key, which signs orders; defaults to `EVEDEX_PRIVATE_KEY`.
  Optional with an API key; delegate mode disables this default."""
  delegate_private_key: str | None = field(default=None, repr=False)
  """Explicit key or environment reference for an authorized OCT signer."""
  owner_address: str | None = None
  """Expected exchange-wallet identity (literal or environment reference)."""
  login: Literal['auto', 'browser'] = 'auto'
  """Browser mode adds a persisted owner session without an owner signing key."""
  session_file: str | None = None
  """Private session file; relative to the configuration file on CLI startup."""
  validate: bool = True
  """Whether to type-validate incoming responses."""

  @property
  def delegated(self) -> bool:
    """Whether explicit delegate configuration disables owner-key defaults."""
    return self.delegate_private_key is not None or self.owner_address is not None

  @property
  def resolved_delegate_private_key(self) -> str | None:
    """Resolve only the explicit delegate key, never the owner's default."""
    if self.delegated:
      if (
        not self.delegate_private_key
        or not self.owner_address
        or self.private_key is not None
      ):
        raise ValueError(
          'EVEDEX delegate mode requires delegate_private_key and owner_address, without private_key'
        )
      return resolve_env_var(self.delegate_private_key, require=True)

  @property
  def resolved_owner_address(self) -> str | None:
    """Resolve the expected API-key account identity in delegate mode."""
    if self.delegated:
      return resolve_env_var(self.owner_address, require=True)

  @property
  def resolved_private_key(self) -> str | None:
    """The wallet key; always optional on its own."""
    if not self.delegated:
      return resolve_env_var(self.private_key or '$EVEDEX_PRIVATE_KEY', require=False)

  @property
  def resolved_api_key(self) -> str | None:
    """The API key; required unless `public` or a private key is configured."""
    if self.delegated:
      if not self.api_key:
        raise ValueError(
          'EVEDEX delegate mode requires an explicit api_key or environment reference'
        )
      return resolve_env_var(self.api_key, require=True)
    return resolve_env_var(
      self.api_key or '$EVEDEX_API_KEY',
      require=not self.public and self.resolved_private_key is None,
    )

  def verify_env_vars(self):
    """Fail before constructing clients when a private account has neither key."""
    if self.login == 'browser':
      if not self.delegated or not self.session_file or self.private_key is not None:
        raise ValueError(
          'Browser login requires delegate credentials and session_file, without private_key'
        )
    elif self.session_file is not None:
      raise ValueError('session_file requires login = "browser"')
    if self.delegated:
      if self.public:
        raise ValueError('EVEDEX delegate mode cannot be public')
      self.resolved_delegate_private_key
      self.resolved_owner_address
    self.resolved_api_key

  def relative_to(self, directory: Path) -> 'Evedex':
    """Resolve session storage against the containing config, independent of cwd."""
    if self.session_file is not None:
      path = Path(self.session_file).expanduser()
      return replace(self, session_file=str((directory / path).resolve()))
    else:
      return self
