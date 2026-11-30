"""Aster account configuration; release evidence scopes this module to its venue."""

from typing_extensions import Literal, TypedDict
from dataclasses import dataclass

from .base import VenueAccount, resolve_env_var, resolve_url


class AsterUrls(TypedDict):
  """Resolved Aster futures endpoint overrides; `None` keeps the default."""

  rest_url: str | None
  ws_url: str | None
  user_stream_url: str | None


@dataclass(frozen=True)
class Aster(VenueAccount):
  """Aster main-wallet address and trading agent, isolated by network."""

  venue: Literal['aster', 'aster_testnet'] = 'aster'
  user: str | None = None
  """Main-wallet address; defaults to the selected network's USER variable."""
  signer: str | None = None
  """Trading agent private key; no main-wallet signing key is needed."""
  validate: bool = True
  """Whether to type-validate incoming responses."""
  rest_url: str | None = None
  """Futures REST base URL, version prefix included, e.g.
  `'http://127.0.0.1:8080/fapi/v3'`; unset uses the network's
  (`https://fapi.asterdex.com/fapi/v3`). May be a `$ENV_VAR`."""
  ws_url: str | None = None
  """Futures combined market stream URL, e.g. `'ws://127.0.0.1:8080/stream'`; unset
  uses the network's (`wss://fstream.asterdex.com/stream`). May be a `$ENV_VAR`."""
  user_stream_url: str | None = None
  """Futures user-data stream base URL, the listenKey appended, e.g.
  `'ws://127.0.0.1:8080/ws'`; unset uses the network's
  (`wss://fstream.asterdex.com/ws`). May be a `$ENV_VAR`."""

  @property
  def resolved_user(self) -> str | None:
    """Resolve the account address without mixing mainnet and testnet defaults."""
    prefix = 'ASTER' if self.venue == 'aster' else 'TEST_ASTER'
    return resolve_env_var(self.user or f'${prefix}_USER', require=not self.public)

  @property
  def resolved_signer(self) -> str | None:
    """Resolve only the selected network's trading-agent secret."""
    prefix = 'ASTER' if self.venue == 'aster' else 'TEST_ASTER'
    return resolve_env_var(
      self.signer or f'${prefix}_SIGNER_PRIVATE_KEY', require=not self.public
    )

  @property
  def resolved_urls(self) -> AsterUrls:
    """Futures endpoint overrides; `None` keeps the network's default."""
    return {
      'rest_url': resolve_url(self.rest_url),
      'ws_url': resolve_url(self.ws_url),
      'user_stream_url': resolve_url(self.user_stream_url),
    }

  def verify_env_vars(self):
    """Fail before constructing private clients when credentials are missing."""
    self.resolved_user
    self.resolved_signer
    self.resolved_urls
