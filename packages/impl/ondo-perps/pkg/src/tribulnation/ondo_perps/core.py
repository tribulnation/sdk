"""Ondo Perps client ownership, request middleware, shared reads and shared streams."""

from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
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
  Sequence,
  TypedDict,
  TypeVar,
)
from typed_core.util import StreamManager
from typed_ondo_perps import OndoPerps
from typed_ondo_perps.fees.account_tier import AccountFeeTier
from typed_ondo_perps.funding_rate.mark_prices import MarkPrice
from typed_ondo_perps.market_data.contracts import Contract
from typed_ondo_perps.markets.list import Markets, PerpsMarket, SpotMarket
from typed_ondo_perps.schemas import (
  FeeTier,
  FundingRate,
  MarginBalance,
  Position,
  SpotBalance,
)
from typed_ondo_perps.spot.market_data.tickers import SpotTicker
from typed_ondo_perps.streams.private.fills import FillsUpdate
from typed_ondo_perps.streams.spot_private.fills import SpotFillsUpdate
from tribulnation.sdk import SDK
from tribulnation.sdk.core import (
  NetworkError,
  MissingData,
  ManagedResource,
  SharedReads,
  Subscription,
  exception_wrapper,
)
from tribulnation.sdk.market import Book

T = TypeVar('T')

Kind = Literal['perp', 'spot']
"""The two kinds of market, also the exchange ids."""
VenueId = Literal['ondo-perps', 'ondo-perps-testnet']
"""Ondo Perps' venue IDs: production, and the sandbox as a separate venue."""

wrap_exceptions = exception_wrapper()

COLLATERAL = 'USDC'
"""What perpetuals settle and pay their fees in."""
FUNDING_INTERVAL = timedelta(hours=1)
"""Funding is paid every hour, on the hour."""
CACHED = timedelta(hours=1)
"""How long the market list and the fee schedule are reused, unless refetched."""


class Settings(TypedDict, total=False):
  """Ondo Perps order settings, under `settings['ondo-perps']`."""

  reduce_only: bool
  """Only reduce the open position. Perpetuals only."""


def missing(market: str, field: str) -> MissingData:
  """The error of a reply that leaves out a listed market."""
  return MissingData(
    f'Ondo Perps sent no {field} for {market}', market_id=market, field=field
  )


Fills = TypeVar('Fills', FillsUpdate, SpotFillsUpdate)
"""A stream message of new fills, which are all of one market."""


def fills_upstream(
  manager: Callable[[], StreamManager[Fills, Any, Any]],
) -> Subscription[Fills]:
  """Share one client subscription, opened with its first subscriber and closed with its
  last, translating its exceptions.

  Its stream raises `NetworkError` when a fill may be missing: Ondo Perps numbers the messages
  of each market, and a number neither follows nor repeats the last.
  """

  @wrap_exceptions
  async def connect() -> Subscription.Context[Fills]:
    """Subscribe on the client's one WebSocket connection."""
    stream = await manager()

    @wrap_exceptions
    async def items() -> AsyncIterator[Fills]:
      """Every message, as long as none is missing."""
      seen: dict[str, int] = {}
      async for update in stream:
        if update['data']:
          market, number = update['data'][0]['market'], update['sequence']
          last = seen.get(market, number)
          if number not in (last, last + 1):
            raise NetworkError(f'Ondo Perps may have skipped fills of {market}')
          seen[market] = number
        yield update

    return Subscription.Context(items(), wrap_exceptions(stream.unsubscribe))

  return Subscription(connect)


@dataclass(frozen=True, kw_only=True)
class Shared(SDK):
  """Own one client for one account; share its reads and streams between markets."""

  client: OndoPerps
  sandbox: bool = False
  """Whether the client is connected to the sandbox."""
  account_id: str | None = None
  """Root SDK account key; `None` when built directly, reporting `venue_id` instead."""
  reads: SharedReads = field(default_factory=SharedReads)
  """Reads shared between markets and concurrent callers."""
  books: dict[str, Subscription[Book]] = field(
    default_factory=dict[str, Subscription[Book]]
  )
  """One shared upstream book per market."""

  @property
  def venue_id(self) -> VenueId:
    """The deployment's venue ID."""
    return 'ondo-perps-testnet' if self.sandbox else 'ondo-perps'

  @cached_property
  def client_resource(self) -> ManagedResource[object]:
    """Own the client with the SDK's exception translation on entry and exit."""
    return ManagedResource(
      resource=self.client, wrap_enter=wrap_exceptions, wrap_exit=wrap_exceptions
    )

  @cached_property
  def perp_fills(self) -> Subscription[FillsUpdate]:
    """The account's one upstream of perpetual fills, every market."""
    return fills_upstream(self.client.streams.private.fills)

  @cached_property
  def spot_fills(self) -> Subscription[SpotFillsUpdate]:
    """The account's one upstream of spot fills, every market."""
    return fills_upstream(self.client.streams.spot_private.fills)

  def resources(self) -> Iterable[AsyncContextManager[object]]:
    """The client owns every connection."""
    yield self.client_resource

  @SDK.method
  @wrap_exceptions
  async def call(self, fn: Callable[[], Awaitable[T]]) -> T:
    """Send one request, or read one page: the unit that a caller's retries repeat.

    Never place an order through it, since a retry would send a second one.
    """
    return await fn()

  async def listed(self, *, refetch: bool = False) -> Markets:
    """Every listed market, at most `CACHED` old."""
    return await self.reads.read(
      ('markets',),
      lambda: self.call(self.client.markets.list),
      ttl=None if refetch else CACHED,
    )

  async def perp_markets(self, *, refetch: bool = False) -> Mapping[str, PerpsMarket]:
    """Every listed perpetual, by id."""
    found = await self.listed(refetch=refetch)
    return {m['market']: m for m in found['perps']['tradingPairs']}

  async def spot_markets(self, *, refetch: bool = False) -> Mapping[str, SpotMarket]:
    """Every listed spot market, by id."""
    found = await self.listed(refetch=refetch)
    return {m['market']: m for m in found['spot']['tradingPairs'] or []}

  async def standard_fees(self, *, refetch: bool = False) -> FeeTier | None:
    """The lowest tier of the fee schedule, or `None` while Ondo Perps does not apply it,
    as on the sandbox."""
    found = await self.reads.read(
      ('fee_tiers',),
      lambda: self.call(self.client.fees.tiers),
      ttl=None if refetch else CACHED,
    )
    if found['enabled']:
      return min(found['tiers'], key=lambda tier: tier['index'], default=None)

  async def account_fees(self) -> AccountFeeTier:
    """The account's rates in every market."""
    return await self.call(self.client.fees.account_tier)

  async def contracts(self, *, ttl: timedelta | None) -> Mapping[str, Contract]:
    """Every perpetual's prices, volume, funding and open interest."""
    found = await self.reads.read(
      ('contracts',), lambda: self.call(self.client.market_data.contracts), ttl=ttl
    )
    return {c['market']: c for c in found}

  async def spot_tickers(self, *, ttl: timedelta | None) -> Sequence[SpotTicker]:
    """Every spot market's prices and volume."""
    return await self.reads.read(
      ('spot_tickers',),
      lambda: self.call(self.client.spot.market_data.tickers),
      ttl=ttl,
    )

  async def mark_prices(self, *, ttl: timedelta | None) -> Mapping[str, MarkPrice]:
    """Every perpetual's mark and oracle price."""
    return await self.reads.read(
      ('mark_prices',),
      lambda: self.call(self.client.funding_rate.mark_prices),
      ttl=ttl,
    )

  async def next_funding(self, market: str, *, ttl: timedelta | None) -> FundingRate:
    """A perpetual's funding estimate for the current hour."""
    return await self.reads.read(
      ('next_funding', market),
      lambda: self.call(lambda: self.client.funding_rate.current(market)),
      ttl=ttl,
    )

  async def leverage(self, market: str, *, ttl: timedelta | None) -> Decimal:
    """The account's leverage on a perpetual.

    Raises:
      MissingData: Ondo Perps sent none for the market.
    """
    rows = await self.reads.read(
      ('leverage', market),
      lambda: self.call(lambda: self.client.positions.leverage(market)),
      ttl=ttl,
    )
    for row in rows:
      if row['market'] == market:
        return row['leverage']
    raise missing(market, 'leverage')

  async def positions(self, *, ttl: timedelta | None) -> Sequence[Position]:
    """Every open position of the account."""
    return await self.reads.read(
      ('positions',), lambda: self.call(self.client.positions.list), ttl=ttl
    )

  async def margin(self, *, ttl: timedelta | None) -> MarginBalance:
    """The account's perpetual margin."""
    return await self.reads.read(
      ('margin',), lambda: self.call(self.client.margin_account.balance), ttl=ttl
    )

  async def spot_balances(self, *, ttl: timedelta | None) -> Sequence[SpotBalance]:
    """The account's spot balances."""
    return await self.reads.read(
      ('spot_balances',), lambda: self.call(self.client.spot.balances.list), ttl=ttl
    )
