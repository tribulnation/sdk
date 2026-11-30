"""Hyperliquid account configuration; release evidence scopes this module to its venue."""

from typing_extensions import Literal
from dataclasses import dataclass

from .base import VenueAccount, RestWsUrls, resolve_env_var, resolve_url


@dataclass(frozen=True)
class Hyperliquid(VenueAccount):
  venue: Literal['hyperliquid', 'hyperliquid_testnet'] = 'hyperliquid'
  address: str = '$HYPERLIQUID_ADDRESS'
  """Wallet address (`0x...`). Read-only if no private key is provided."""
  private_key: str = '$HYPERLIQUID_PRIVATE_KEY'
  """Wallet private key (`0x...`)"""
  rest_url: str | None = None
  """HTTP API root serving `/info` and `/exchange`, e.g. `'http://127.0.0.1:8080'`;
  unset uses the network's (`https://api.hyperliquid.xyz`). May be a `$ENV_VAR`."""
  ws_url: str | None = None
  """WebSocket URL, e.g. `'ws://127.0.0.1:8080/ws'`; unset uses the network's
  (`wss://api.hyperliquid.xyz/ws`). May be a `$ENV_VAR`."""

  @property
  def resolved_address(self) -> str | None:
    return resolve_env_var(self.address, require=not self.public)

  @property
  def resolved_private_key(self) -> str | None:
    return resolve_env_var(self.private_key, require=not self.public)

  @property
  def resolved_urls(self) -> RestWsUrls:
    """Endpoint overrides; `None` keeps the network's default."""
    return {'rest_url': resolve_url(self.rest_url), 'ws_url': resolve_url(self.ws_url)}

  def verify_env_vars(self):
    self.resolved_address
    self.resolved_private_key
    self.resolved_urls
