"""Variational client ownership, venue constants and the reads markets share."""

from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from functools import cached_property
from time import monotonic
import asyncio

from typing_extensions import (
  Any,
  AsyncContextManager,
  Literal,
  TypedDict,
  TypeVar,
  cast,
)
from typed_variational import ApiError, Environment, RateLimited, Variational
from typed_variational.account.summary import AccountSummary
from typed_variational.legacy.stats import PerpetualListing, Stats, SwapListing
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
WINDOW = 60.0
"""The seconds of the venue's rate limit. What was spent in one such window fades out
over the next."""
DOWN = ('overloaded', 'service_unavailable')
"""Codes of a 503 about the whole API, not one market."""
LONGEST_WAIT = 1.5 * WINDOW
"""The longest pause the venue asks for that an order is followed through."""

wrap_exceptions = exception_wrapper()
"""Decorate a function so client failures surface as SDK exceptions."""


@dataclass
class RateLimit:
  """When the account may send again. The venue bans clients that go on over its limit,
  which all their requests share."""

  opens_at: float = 0
  """On the `monotonic` clock."""

  def left(self) -> float:
    """Seconds until the account may send; zero or less when it may now."""
    return self.opens_at - monotonic()

  def note(self, failure: ApiError):
    """After a 429, or when the whole API is `DOWN`, close for as long as the reply
    asks, or a whole `WINDOW` when it names no time. Other refusals can ask for a wait
    too, but only about their own market."""
    if not isinstance(failure, RateLimited) and failure.code not in DOWN:
      return
    asked = body(failure).get('retry_after_ms')
    wait = WINDOW if asked is None else float(asked) / 1000
    self.opens_at = max(self.opens_at, monotonic() + wait)

  @wrap_exceptions
  async def opened(self):
    """Wait until the account may send.

    Raises:
      RateLimited: That takes longer than `LONGEST_WAIT`, as in a ban.
    """
    while (left := self.left()) > 0:
      if left > LONGEST_WAIT:
        raise closed(left)
      await asyncio.sleep(left)


def body(failure: ApiError) -> Mapping[str, Any]:
  """The JSON body of a failed reply; empty when it has none."""
  reply = failure.args[1] if len(failure.args) > 1 else None
  return cast('dict[str, Any]', reply) if isinstance(reply, dict) else {}


def closed(left: float) -> RateLimited:
  """The failure of a request that was not sent."""
  return RateLimited(f'Not sent: Variational asked to wait {left:.0f} s more')


@dataclass(frozen=True, kw_only=True)
class Shared(SDK):
  """Own one client, and what its markets share."""

  client: Variational = field(repr=False)
  venue_id: VenueId = 'variational'
  account_id: str | None = None
  """Root SDK account key; `None` when built directly, reporting `venue_id` instead."""
  reads: SharedReads = field(default_factory=SharedReads)
  """Reads shared between markets and concurrent callers."""
  limit: RateLimit = field(default_factory=RateLimit)
  """The account's rate limit."""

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

  @wrap_exceptions
  async def request(self, fn: Callable[[], Awaitable[T]]) -> T:
    """Send one signed request, once: SDK retries do not apply, so it can place an order.

    Raises:
      RateLimited: Too many requests, or not sent because the venue asked to wait.
    """
    if (left := self.limit.left()) > 0:
      raise closed(left)
    try:
      return await fn()
    except ApiError as exc:
      self.limit.note(exc)
      raise

  @SDK.method
  async def call(self, fn: Callable[[], Awaitable[T]]) -> T:
    """Send one signed request: the unit SDK retries apply to."""
    return await self.request(fn)

  @SDK.method
  @wrap_exceptions
  async def stats(self) -> Stats:
    """The public statistics. Their rate limit is another one, per IP address."""
    return await self.client.legacy.stats()

  async def listings(self, *, ttl: timedelta | None) -> Mapping[str, Listing]:
    """The public statistics of every market, by symbol."""

    async def fetch() -> dict[str, Listing]:
      """Read them all: the venue has no call for one market."""
      stats = await self.stats()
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
