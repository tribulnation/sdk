"""Variational client ownership, venue constants and the reads markets share."""

from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from functools import cached_property

from typing_extensions import AsyncContextManager, Literal, TypedDict, TypeVar
from typed_variational import Environment, Variational
from typed_variational.account.summary import AccountSummary
from typed_variational.legacy.stats import PerpetualListing, SwapListing
from typed_variational.schemas import Position, Ticker
from tribulnation.sdk import SDK
from tribulnation.sdk.core import ManagedResource, SharedReads, exception_wrapper

T = TypeVar('T')
VenueId = Literal['variational', 'variational_testnet']
Listing = PerpetualListing | SwapListing
"""One market in the venue's public statistics."""


class Settings(TypedDict, total=False):
  """Variational order settings, under `settings['variational']`."""

  reduce_only: bool
  """Only ever reduce the position. Defaults to false."""


COLLATERAL = 'USDC'
"""Margin, P&L and funding settle in it."""
STATS_TTL = timedelta(seconds=2)
"""How old the statistics behind a book may be. One reply has every market, and an IP
address may ask 10 times in 10 seconds."""

wrap_exceptions = exception_wrapper()
"""Decorate a function so client failures surface as SDK exceptions."""


@dataclass(frozen=True, kw_only=True)
class Shared(SDK):
  """Own one client, and what its markets share."""

  client: Variational = field(repr=False)
  venue_id: VenueId = 'variational'
  account_id: str | None = None
  """Root SDK account key; `None` when built directly, reporting `venue_id` instead."""
  reads: SharedReads = field(default_factory=SharedReads)
  """Reads shared between markets and concurrent callers."""

  @classmethod
  def new(
    cls,
    private_key: str | None = None,
    *,
    environment: Environment = 'mainnet',
    public: bool = False,
    validate: bool = True,
    account_id: str | None = None,
  ):
    """Build a client for one account; see `VariationalMarket.new`."""
    client = Variational.new(
      private_key=private_key,
      environment=environment,
      public=public,
      validate=validate,
    )
    return cls(
      client=client,
      venue_id='variational' if environment == 'mainnet' else 'variational_testnet',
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
    """Translate one request: the unit SDK retries apply to."""
    return await fn()

  async def listings(self, *, ttl: timedelta | None) -> Mapping[str, Listing]:
    """The public statistics of every market, by symbol."""

    async def fetch() -> dict[str, Listing]:
      """Read them all: the venue has no call for one market."""
      stats = await self.call(self.client.legacy.stats)
      return {row['ticker']: row for row in stats['listings']}

    return await self.reads.read('listings', fetch, ttl=ttl)

  async def listing(self, symbol: str, *, ttl: timedelta | None) -> Listing:
    """The public statistics of one market.

    Raises:
      ValueError: Variational does not list it.
    """
    row = (await self.listings(ttl=ttl)).get(symbol)
    if row is None:
      raise ValueError(f'Variational has no market {symbol!r}')
    return row

  async def prices(self, *, ttl: timedelta | None) -> Mapping[str, Ticker]:
    """The mark and index prices of every market, by symbol. Needs an API key."""

    async def fetch() -> dict[str, Ticker]:
      """Read every price."""
      page = await self.call(self.client.ticker.list)
      return {row['symbol']: row for row in page['results']}

    return await self.reads.read('prices', fetch, ttl=ttl)

  async def position(self, symbol: str, *, ttl: timedelta | None) -> Position:
    """The account's position in one market, with its margin mode and leverage; its size
    is zero when there is none."""
    return await self.reads.read(
      ('position', symbol),
      lambda: self.call(lambda: self.client.account.position(symbol)),
      ttl=ttl,
    )

  async def positions(self, *, ttl: timedelta | None) -> Sequence[Position]:
    """The account's open positions."""

    async def fetch() -> Sequence[Position]:
      """Read them all."""
      return (await self.call(self.client.account.positions))['results']

    return await self.reads.read('positions', fetch, ttl=ttl)

  async def summary(self, *, ttl: timedelta | None) -> AccountSummary:
    """The account's equity and margin."""
    return await self.reads.read(
      'summary', lambda: self.call(self.client.account.summary), ttl=ttl
    )
