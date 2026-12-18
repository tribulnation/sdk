"""Read SDK gateway socket configuration."""

from pathlib import Path
from dataclasses import dataclass
from urllib.parse import urlsplit
import ipaddress
import sys

if sys.version_info >= (3, 11):
  import tomllib
else:
  import tomli as tomllib


DEFAULT_SOCKET = '/tmp/tribulnation-sdk.sock'


def gateway_socket(path: Path) -> str:
  """Read gateway.socket or use the SDK default."""
  with path.open('rb') as stream:
    data = tomllib.load(stream)
  gateway = data.get('gateway', {})
  socket = gateway.get('socket', DEFAULT_SOCKET)
  if not isinstance(socket, str) or not socket:
    raise ValueError('Gateway socket must be a non-empty string')
  return socket


@dataclass(frozen=True)
class BrowserConfig:
  """The gateway-owned wallet-login listener, independent of Engine's dashboard."""

  host: str = '127.0.0.1'
  port: int = 3122
  public_url: str | None = None
  """Browser-visible HTTPS origin behind a reverse proxy; no path or credentials."""

  def __post_init__(self):
    """Require a safe origin and an explicit HTTPS URL for non-loopback binds."""
    if not 1 <= self.port <= 65535:
      raise ValueError('Browser login port must be between 1 and 65535')
    local = self.host == 'localhost'
    try:
      local = local or ipaddress.ip_address(self.host).is_loopback
    except ValueError:
      pass
    if self.public_url is not None:
      parsed = urlsplit(self.public_url)
      if (
        parsed.scheme != 'https'
        or not parsed.hostname
        or parsed.path not in ('', '/')
        or parsed.query
        or parsed.fragment
        or parsed.username
        or parsed.password
      ):
        raise ValueError('Browser public_url must be an HTTPS origin without a path')
    elif not local:
      raise ValueError('Non-loopback browser login requires an HTTPS public_url')

  @property
  def origin(self) -> str:
    """The one permitted browser origin; forwarded headers are never trusted."""
    if self.public_url is not None:
      return self.public_url.rstrip('/')
    else:
      host = f'[{self.host}]' if ':' in self.host else self.host
      return f'http://{host}:{self.port}'


def browser_config(path: Path) -> BrowserConfig:
  """Read the same optional [auth.browser] block for gateway and Engine."""
  with path.open('rb') as stream:
    data = tomllib.load(stream)
  return BrowserConfig(**data.get('auth', {}).get('browser', {}))
