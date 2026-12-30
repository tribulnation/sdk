"""Read SDK gateway configuration."""

from typing_extensions import Annotated
from pathlib import Path
from dataclasses import dataclass
from urllib.parse import urlsplit
import ipaddress
import os
import sys

import pydantic

if sys.version_info >= (3, 11):
  import tomllib
else:
  import tomli as tomllib


DEFAULT_SOCKET = '/tmp/tribulnation-sdk.sock'


@dataclass(frozen=True)
class GatewayConfig:
  """One gateway process: where it listens and the accounts it serves."""

  __pydantic_config__ = pydantic.ConfigDict(extra='forbid')

  socket: Annotated[str, pydantic.Field(min_length=1)]
  accounts: Annotated[list[str], pydantic.Field(min_length=1)]


def gateway_configs(path: Path) -> dict[str | None, GatewayConfig]:
  """Read every gateway by name: `None` is `[gateway]`, which serves the accounts that no
  `[gateway.<name>]` lists.

  Raises:
    ValueError: An account is unknown or in two gateways, or two share a socket.
  """
  with path.open('rb') as stream:
    data = tomllib.load(stream)
  gateway = data.get('gateway', {})
  socket = gateway.get('socket', DEFAULT_SOCKET)
  if not isinstance(socket, str) or not socket:
    raise ValueError('Gateway socket must be a non-empty string')
  named = pydantic.TypeAdapter(dict[str, GatewayConfig]).validate_python(
    {name: table for name, table in gateway.items() if isinstance(table, dict)}
  )
  unlisted = list(data.get('accounts', {}))
  for name, config in named.items():
    for account in config.accounts:
      if account not in data.get('accounts', {}):
        raise ValueError(f'Gateway {name!r} lists an unknown account: {account!r}')
      if account not in unlisted:
        raise ValueError(f'Account {account!r} is listed twice in the gateways')
      unlisted.remove(account)
  configs: dict[str | None, GatewayConfig] = {None: GatewayConfig(socket, unlisted)}
  configs |= named
  if len({os.path.abspath(c.socket) for c in configs.values()}) < len(configs):
    raise ValueError('Two gateways have the same socket')
  return configs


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
