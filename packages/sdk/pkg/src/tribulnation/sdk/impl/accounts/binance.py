"""Binance account configuration; release evidence scopes this module to its venue."""

from typing_extensions import Literal, TypedDict
from dataclasses import dataclass

from .base import VenueAccount, resolve_env_var, resolve_url


class BinanceUrls(TypedDict):
  """Resolved Binance USDⓈ-M futures endpoint overrides; `None` keeps the default."""

  rest_url: str | None
  ws_url: str | None
  public_ws_url: str | None
  user_stream_url: str | None
  ws_api_url: str | None


@dataclass(frozen=True)
class Binance(VenueAccount):
  venue: Literal['binance'] = 'binance'
  api_key: str = '$BINANCE_API_KEY'
  """Binance API key"""
  secret_key: str = '$BINANCE_SECRET_KEY'
  """Binance API secret"""
  validate: bool = True
  """Whether to type-validate incoming responses."""
  rest_url: str | None = None
  """USDⓈ-M futures REST base URL, e.g. `'http://127.0.0.1:8080'`; unset uses
  `https://fapi.binance.com`. May be a `$ENV_VAR`."""
  ws_url: str | None = None
  """USDⓈ-M futures combined market stream URL; unset uses
  `wss://fstream.binance.com/market/stream`. May be a `$ENV_VAR`."""
  public_ws_url: str | None = None
  """USDⓈ-M futures combined public (book ticker, depth) stream URL; unset uses
  `wss://fstream.binance.com/public/stream`. May be a `$ENV_VAR`."""
  user_stream_url: str | None = None
  """USDⓈ-M futures user-data stream base URL, the listenKey appended; unset uses
  `wss://fstream.binance.com/private/ws`. May be a `$ENV_VAR`."""
  ws_api_url: str | None = None
  """USDⓈ-M futures WS API URL; unset uses `wss://ws-fapi.binance.com/ws-fapi/v1`. May
  be a `$ENV_VAR`."""

  @property
  def resolved_api_key(self) -> str | None:
    return resolve_env_var(self.api_key, require=not self.public)

  @property
  def resolved_secret_key(self) -> str | None:
    return resolve_env_var(self.secret_key, require=not self.public)

  @property
  def resolved_urls(self) -> BinanceUrls:
    """USDⓈ-M futures endpoint overrides; `None` keeps the default."""
    return {
      'rest_url': resolve_url(self.rest_url),
      'ws_url': resolve_url(self.ws_url),
      'public_ws_url': resolve_url(self.public_ws_url),
      'user_stream_url': resolve_url(self.user_stream_url),
      'ws_api_url': resolve_url(self.ws_api_url),
    }

  def verify_env_vars(self):
    self.resolved_api_key
    self.resolved_secret_key
    self.resolved_urls
