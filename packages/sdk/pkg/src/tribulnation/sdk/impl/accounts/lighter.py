"""Lighter account configuration; release evidence scopes this module to its venue."""

from typing_extensions import Literal
from dataclasses import dataclass

from .base import VenueAccount, RestWsUrls, resolve_env_var, resolve_url


@dataclass(frozen=True)
class Lighter(VenueAccount):
  """Lighter account, isolated by network: an API key (trading and private reads), a
  read-only auth token (private reads), or neither (`public`, with an optional
  `account_index` or `address` for the account's public reads)."""

  venue: Literal['lighter', 'lighter_testnet'] = 'lighter'
  account_index: int | str | None = None
  """Account index; defaults to the network's `ACCOUNT_INDEX` variable. Optional with an
  auth token, which names its account."""
  api_key_index: int | str | None = None
  """API key slot; defaults to the network's `API_KEY_INDEX` variable."""
  api_private_key: str | None = None
  """API key private key; defaults to the network's `API_PRIVATE_KEY` variable."""
  auth_token: str | None = None
  """Read-only (`ro:`) auth token, an alternative to the API key for private reads;
  defaults to the network's `AUTH_TOKEN` variable."""
  address: str | None = None
  """L1 address owning the accounts; defaults to the network's `ADDRESS` variable.
  Optional: reports otherwise resolve it from the account index, and public market
  reads use its master account when no account index is configured."""
  validate: bool = True
  """Whether to type-validate incoming responses."""
  rest_url: str | None = None
  """REST API base URL, e.g. `'http://127.0.0.1:8080'`; unset uses the network's
  (`https://mainnet.zklighter.elliot.ai`). The chain id still follows `venue`. May be
  a `$ENV_VAR`."""
  ws_url: str | None = None
  """WebSocket stream URL, e.g. `'ws://127.0.0.1:8080/stream'`; unset uses the
  network's (`wss://mainnet.zklighter.elliot.ai/stream`). May be a `$ENV_VAR`."""

  @property
  def prefix(self) -> str:
    """The credential variables' prefix: `LIGHTER` on mainnet, `LIGHTER_TESTNET`."""
    return 'LIGHTER' if self.venue == 'lighter' else 'LIGHTER_TESTNET'

  @property
  def resolved_auth_token(self) -> str | None:
    """The read-only auth token, never mixing networks; always optional on its own."""
    return resolve_env_var(
      self.auth_token or f'${self.prefix}_AUTH_TOKEN', require=False
    )

  @property
  def requires_api_key(self) -> bool:
    """Whether the API key variables must be set: a private account without a token."""
    return not self.public and self.resolved_auth_token is None

  def resolve_int(self, value: int | str | None, name: str) -> int | None:
    """An integer setting, or the network's variable when unset."""
    if isinstance(value, int):
      return value
    resolved = resolve_env_var(
      value or f'${self.prefix}_{name}', require=self.requires_api_key
    )
    return None if resolved is None else int(resolved)

  @property
  def resolved_account_index(self) -> int | None:
    """The account index."""
    return self.resolve_int(self.account_index, 'ACCOUNT_INDEX')

  @property
  def resolved_api_key_index(self) -> int | None:
    """The API key slot."""
    return self.resolve_int(self.api_key_index, 'API_KEY_INDEX')

  @property
  def resolved_api_private_key(self) -> str | None:
    """The API key's private key, never mixing networks."""
    return resolve_env_var(
      self.api_private_key or f'${self.prefix}_API_PRIVATE_KEY',
      require=self.requires_api_key,
    )

  @property
  def resolved_address(self) -> str | None:
    """The L1 address, never mixing networks; optional even for private accounts."""
    return resolve_env_var(self.address or f'${self.prefix}_ADDRESS', require=False)

  def verify_env_vars(self):
    """Fail before constructing private clients when neither an API key nor an auth
    token is configured."""
    self.resolved_account_index
    self.resolved_api_key_index
    self.resolved_api_private_key
    self.resolved_urls

  @property
  def resolved_urls(self) -> RestWsUrls:
    """Endpoint overrides; `None` keeps the network's default."""
    return {'rest_url': resolve_url(self.rest_url), 'ws_url': resolve_url(self.ws_url)}
