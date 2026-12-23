"""BingX client ownership, request middleware, shared reads and shared streams."""

from dataclasses import dataclass, field
from datetime import timedelta
from functools import cached_property

from typing_extensions import (
  Any,
  AsyncContextManager,
  AsyncIterator,
  Awaitable,
  Callable,
  Iterable,
  Literal,
  Mapping,
  TypeVar,
)
from typed_bingx import BingX
from typed_bingx.spot.market.symbols import SpotSymbol
from typed_bingx.spot.market.ticker import SpotTicker
from typed_bingx.spot.streams.private.orders import OrderMessage
from typed_bingx.wallet.spot_balance import SpotAsset
from typed_core.util import StreamManager
from tribulnation.sdk import SDK
from tribulnation.sdk.core import (
  ManagedResource,
  SharedReads,
  Subscription,
  exception_wrapper,
)
from tribulnation.sdk.market import Book

T = TypeVar('T')
VenueId = Literal['bingx', 'bingx_testnet']
"""BingX's venue IDs: live, and demo trading as a separate venue."""
BookLevels = Literal[5, 10, 20, 50, 100, 500, 1000]
"""The depths BingX streams a book at."""

wrap_exceptions = exception_wrapper()

CACHED = timedelta.max
"""The `ttl` of reads that stay cached until refetched."""


def upstream(manager: Callable[[], StreamManager[T, Any, Any]]) -> Subscription[T]:
  """Share one client subscription, opened with its first subscriber and closed with its
  last, translating its exceptions."""

  @wrap_exceptions
  async def connect() -> Subscription.Context[T]:
    """Subscribe through the client."""
    stream = await manager()

    @wrap_exceptions
    async def items() -> AsyncIterator[T]:
      """Every message."""
      async for item in stream:
        yield item

    return Subscription.Context(items(), wrap_exceptions(stream.unsubscribe))

  return Subscription(connect)


@dataclass(frozen=True, kw_only=True)
class Shared(SDK):
  """Own one client for one account; share its reads and streams between markets."""

  client: BingX
  demo: bool = False
  """Whether the client is connected to demo trading."""
  account_id: str | None = None
  """Root SDK account key; `None` when built directly, reporting `venue_id` instead."""
  reads: SharedReads = field(default_factory=SharedReads)
  """Reads shared between markets and concurrent callers."""
  books: dict[tuple[str, BookLevels], Subscription[Book]] = field(
    default_factory=dict[tuple[str, BookLevels], Subscription[Book]]
  )
  """One shared upstream book per symbol and depth."""

  @classmethod
  def new(
    cls,
    *,
    api_key: str | None = None,
    api_secret: str | None = None,
    public: bool = False,
    demo: bool = False,
    validate: bool = True,
    account_id: str | None = None,
  ):
    """Build a client from explicit credentials; none are read from the environment.

    Args:
      api_key: API key. Required unless `public`.
      api_secret: The key's secret. Required unless `public`.
      public: Serve market data only, without credentials.
      demo: Use demo trading.
      validate: Validate responses.
      account_id: Root SDK account key, the first segment of every market ID;
        defaults to the venue ID.

    Raises:
      ValueError: `public` is false, and the key or the secret is missing or blank.
    """
    if not public and not all(key and key.strip() for key in (api_key, api_secret)):
      # The client would look for the missing one in the environment.
      raise ValueError('BingX needs both `api_key` and `api_secret`, or `public=True`')
    client = BingX.new(
      api_key=api_key,
      api_secret=api_secret,
      public=public,
      demo=demo,
      validate=validate,
    )
    return cls(client=client, demo=demo, account_id=account_id)

  @property
  def venue_id(self) -> VenueId:
    """The venue ID of live or demo trading."""
    return 'bingx_testnet' if self.demo else 'bingx'

  @cached_property
  def client_resource(self) -> ManagedResource[object]:
    """Own the client with the SDK's exception translation on entry and exit."""
    return ManagedResource(
      resource=self.client, wrap_enter=wrap_exceptions, wrap_exit=wrap_exceptions
    )

  def resources(self) -> Iterable[AsyncContextManager[object]]:
    """The client owns every connection."""
    yield self.client_resource

  @SDK.method
  @wrap_exceptions
  async def call(self, fn: Callable[[], Awaitable[T]]) -> T:
    """Translate one request, or one page: the unit SDK retries apply to."""
    return await fn()

  async def symbols(self, *, refetch: bool = False) -> Mapping[str, SpotSymbol]:
    """Every spot pair by symbol, delisted ones included, cached until `refetch`."""

    async def fetch() -> Mapping[str, SpotSymbol]:
      """One request for every pair."""
      found = await self.call(self.client.spot.market.symbols)
      return {row['symbol']: row for row in found['symbols'] or []}

    return await self.reads.read(('symbols',), fetch, ttl=None if refetch else CACHED)

  async def tickers(self, *, ttl: timedelta | None) -> Mapping[str, SpotTicker]:
    """The 24h ticker of every spot pair by symbol."""

    async def fetch() -> Mapping[str, SpotTicker]:
      """One request for every pair."""
      rows = await self.call(self.client.spot.market.ticker)
      return {row['symbol']: row for row in rows}

    return await self.reads.read(('tickers',), fetch, ttl=ttl)

  async def balances(self, *, ttl: timedelta | None) -> Mapping[str, SpotAsset]:
    """The spot account's balances by asset; an asset it never held may be missing."""

    async def fetch() -> Mapping[str, SpotAsset]:
      """One request for every asset."""
      found = await self.call(self.client.wallet.spot_balance)
      return {row['asset']: row for row in found['balances']}

    return await self.reads.read(('balances',), fetch, ttl=ttl)

  @cached_property
  def orders(self) -> Subscription[OrderMessage]:
    """The account's one upstream of spot order events, every market."""
    return upstream(lambda: self.client.spot.streams.private.orders())
