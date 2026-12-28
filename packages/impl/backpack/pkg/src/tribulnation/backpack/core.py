"""Backpack client ownership, request middleware, shared reads and shared streams."""

from dataclasses import dataclass, field
from datetime import timedelta
from functools import cached_property

from typing_extensions import (
  AsyncContextManager,
  Awaitable,
  Callable,
  AsyncIterator,
  Iterable,
  Mapping,
  TypedDict,
  TypeVar,
)
from typed_backpack import Backpack
from typed_backpack.core import Region
from typed_backpack.futures.mark_prices import MarkPrice
from typed_backpack.position.list import FuturesPosition
from typed_backpack.schemas import Market, MarketType
from typed_backpack.streams.private.order_update import OrderUpdate
from tribulnation.sdk import SDK
from tribulnation.sdk.core import (
  ManagedResource,
  SharedReads,
  Subscription,
  exception_wrapper,
)
from tribulnation.sdk.market import Book

T = TypeVar('T')


class Settings(TypedDict, total=False):
  """Backpack order settings, under `settings['backpack']`."""

  reduce_only: bool
  """Only ever reduce the position. Defaults to false; spot orders refuse it."""


wrap_exceptions = exception_wrapper()

COLLATERAL = 'USDC'
"""The quote asset of every market, which PnL and funding settle in."""
CACHED = timedelta(minutes=5)
"""How long the list of markets is reused."""


@dataclass(frozen=True, kw_only=True)
class Shared(SDK):
  """Own one client for one account; share its reads and streams between markets."""

  client: Backpack
  account_id: str | None = None
  """Root SDK account key; `None` when built directly, reporting `'backpack'` instead."""
  reads: SharedReads = field(default_factory=SharedReads)
  """Reads shared between markets and concurrent callers."""
  books: dict[str, Subscription[Book]] = field(
    default_factory=dict[str, Subscription[Book]]
  )
  """One shared upstream book per market."""

  @classmethod
  def new(
    cls,
    api_secret: str | None = None,
    *,
    region: Region = 'global',
    validate: bool = True,
    account_id: str | None = None,
  ):
    """Build a client for one account.

    Args:
      api_secret: The API secret, which the API key derives from; without it, market data
        only.
      region: Where the account was registered.
      validate: Validate responses.
      account_id: Root SDK account key, the first segment of every market ID.
    """
    return cls(
      client=Backpack.new(
        api_secret=api_secret,
        region=region,
        public=not api_secret,
        validate=validate,
      ),
      account_id=account_id,
    )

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

  async def markets(self, *, refetch: bool = False) -> Mapping[str, Market]:
    """Every market by symbol, closed ones included; `refetch` skips the cache."""

    async def fetch() -> Mapping[str, Market]:
      """One request for every market."""
      return {m['symbol']: m for m in await self.call(self.client.markets.list)}

    return await self.reads.read(('markets',), fetch, ttl=None if refetch else CACHED)

  async def market(
    self, symbol: str, kind: MarketType, *, refetch: bool = False
  ) -> Market:
    """One market's row.

    Raises:
      ValueError: Backpack has no market of that symbol and kind.
    """
    row = (await self.markets(refetch=refetch)).get(symbol)
    if row is None or row['marketType'] != kind:
      raise ValueError(f'Unknown Backpack {kind} market: {symbol!r}')
    return row

  async def mark_prices(self, *, ttl: timedelta | None) -> Mapping[str, MarkPrice]:
    """Every perpetual's index, mark and funding estimate, by symbol."""

    async def fetch() -> Mapping[str, MarkPrice]:
      """One request for every perpetual."""
      rows = await self.call(self.client.futures.mark_prices)
      return {p['symbol']: p for p in rows}

    return await self.reads.read(('mark_prices',), fetch, ttl=ttl)

  async def positions(self, *, ttl: timedelta | None) -> Mapping[str, FuturesPosition]:
    """The account's open perpetual positions, by symbol.

    Raises:
      NotImplementedError: Some are on isolated margin, which Backpack keeps in a
        subaccount per market.
    """

    async def fetch() -> Mapping[str, FuturesPosition]:
      """One request for every position."""
      rows = await self.call(lambda: self.client.position.list(market_type='PERP'))
      positions = {p['symbol']: p for p in rows}
      if len(positions) < len(rows) or len({p.get('subaccountId') for p in rows}) > 1:
        raise NotImplementedError('Backpack isolated positions are not supported')
      return positions

    return await self.reads.read(('positions',), fetch, ttl=ttl)

  @cached_property
  def orders(self) -> Subscription[OrderUpdate]:
    """The account's one stream of order events, of every market."""

    @wrap_exceptions
    async def connect() -> Subscription.Context[OrderUpdate]:
      """Subscribe on the client's one WebSocket connection."""
      stream = await self.client.streams.private.order_update()

      @wrap_exceptions
      async def events() -> AsyncIterator[OrderUpdate]:
        """Every event."""
        async for event in stream:
          yield event

      return Subscription.Context(events(), wrap_exceptions(stream.unsubscribe))

    return Subscription(connect)
