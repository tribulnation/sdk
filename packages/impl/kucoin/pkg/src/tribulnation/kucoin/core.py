"""Kucoin client construction and ownership, request middleware and inclusive history
windows."""

from functools import cached_property

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing_extensions import (
  Any,
  AsyncContextManager,
  Awaitable,
  Callable,
  Iterable,
  Iterator,
  Literal,
  Mapping,
  TypeVar,
)
from typed_kucoin import KuCoin
from tribulnation.sdk import SDK
from tribulnation.sdk.core import ManagedResource, exception_wrapper

T = TypeVar('T')
MILLISECOND = timedelta(milliseconds=1)

Connection = Literal[
  'rest',
  'futures_rest',
  'broker_rest',
  'spot_ws',
  'futures_ws',
  'uta_private_ws',
  'trade_ws',
  'uta_trade_ws',
]
"""A KuCoin connection whose host can be overridden, as typed-kucoin names it: the
spot, futures and broker REST base URLs, the Classic spot and futures WebSockets, the UTA
private push, and Classic and UTA order entry."""
Hosts = Mapping[Connection, str]
"""Hostname (no scheme, no path) per overridden connection, e.g. the dedicated hosts
KuCoin assigns a colocated account; the others keep their public host."""


def new_client(
  api_key: str | None = None,
  api_secret: str | None = None,
  api_passphrase: str | None = None,
  *,
  public: bool,
  validate: bool,
  hosts: Hosts | None = None,
) -> KuCoin:
  """Create the typed client.

  `hosts` is passed only when given, so a typed-kucoin release without host overrides
  still builds every client that sets none; without it the client reads `KUCOIN_HOSTS`
  where it supports overrides.

  Args:
    api_key: KuCoin API key.
    api_secret: KuCoin API secret.
    api_passphrase: The passphrase chosen when creating the key.
    public: Build a credential-free client.
    validate: Validate responses against the typed client's schemas.
    hosts: Dedicated hostnames per connection. Needs a typed-kucoin release with
      `KuCoin.new(hosts=...)`.
  """
  overrides: dict[str, Any] = {'hosts': dict(hosts)} if hosts is not None else {}
  return KuCoin.new(
    api_key=api_key,
    api_secret=api_secret,
    api_passphrase=api_passphrase,
    public=public,
    validate=validate,
    **overrides,
  )


def windows(
  start: datetime, end: datetime, width: timedelta
) -> Iterator[tuple[datetime, datetime]]:
  """Tile an inclusive millisecond range without overlapping adjacent queries."""
  while start <= end:
    upper = min(start + width - MILLISECOND, end)
    yield start, upper
    start = upper + MILLISECOND


@dataclass(frozen=True, kw_only=True)
class Mixin(SDK):
  """One owned Typed client with the SDK's error and retry seam."""

  client: KuCoin

  @classmethod
  def new(
    cls,
    api_key: str | None = None,
    api_secret: str | None = None,
    api_passphrase: str | None = None,
    *,
    public: bool = False,
    validate: bool = True,
    hosts: Hosts | None = None,
  ):
    """Create a surface, using the client's standard credential defaults.

    Args:
      api_key: KuCoin API key.
      api_secret: KuCoin API secret.
      api_passphrase: The passphrase chosen when creating the key.
      public: Build a credential-free client.
      validate: Validate responses against the typed client's schemas.
      hosts: Dedicated hostnames per connection (see `Hosts`); `None` keeps the public
        hosts, or `KUCOIN_HOSTS` with a typed-kucoin release that reads it.
    """
    return cls(
      client=new_client(
        api_key,
        api_secret,
        api_passphrase,
        public=public,
        validate=validate,
        hosts=hosts,
      )
    )

  @cached_property
  def client_resource(self) -> ManagedResource[object]:
    """Own client with the venue's entry and cleanup policies."""
    return ManagedResource(
      resource=self.client,
      wrap_enter=exception_wrapper(),
      wrap_exit=exception_wrapper(),
    )

  def resources(self) -> Iterable[AsyncContextManager[object]]:
    """The surface owns all transports through the client root."""
    yield self.client_resource

  @SDK.method
  @exception_wrapper()
  async def call(self, fn: Callable[[], Awaitable[T]]) -> T:
    """Translate and retry one request without restarting an account sweep."""
    return await fn()
