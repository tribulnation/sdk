"""Ownership of the Bitstamp client, and the reads and streams its markets share."""

import asyncio
from dataclasses import dataclass, field
from datetime import timedelta
from functools import cached_property

from typing_extensions import (
  AsyncContextManager,
  Awaitable,
  Callable,
  Iterable,
  Literal,
  Mapping,
  TypeVar,
)
from typed_bitstamp import Bitstamp
from typed_bitstamp.market.markets import MarketInfo
from typed_bitstamp.market.tickers import ListedTicker
from tribulnation.sdk import SDK
from tribulnation.sdk.core import (
  ManagedResource,
  SharedReads,
  Subscription,
  exception_wrapper,
)
from tribulnation.sdk.market import Book

T = TypeVar('T')
Kind = Literal['spot', 'perp']
"""What a market trades; also the ID of the exchange that lists it."""
wrap_exceptions = exception_wrapper()


def market_kind(row: MarketInfo) -> Kind | None:
  """Whether a market is spot or a linear perpetual with contracts of one base unit.

  Amounts on any other perpetual would not be in base units: those have no kind.
  """
  if row['market_type'] == 'SPOT':
    return 'spot'
  elif row.get('payoff_type') == 'Linear' and row.get('contract_size') == 1:
    return 'perp'


@dataclass(frozen=True, kw_only=True)
class Shared(SDK):
  """Own one client; cache the markets; share reads and stream fan-outs."""

  client: Bitstamp = field(repr=False)
  account_id: str | None = None
  """Root SDK account key; `None` when built directly, reporting `venue_id` instead."""
  markets: dict[str, MarketInfo] = field(default_factory=dict[str, MarketInfo])
  """Every market by name, disabled ones included."""
  lock: asyncio.Lock = field(default_factory=asyncio.Lock)
  books: dict[str, Subscription[Book]] = field(
    default_factory=dict[str, Subscription[Book]]
  )
  """One shared order book upstream per market name."""
  reads: SharedReads = field(default_factory=SharedReads)
  """Reads shared between concurrent callers (`tickers`)."""

  @classmethod
  def new(
    cls,
    *,
    api_key: str | None = None,
    api_secret: str | None = None,
    account_id: str | None = None,
  ):
    """Build a client for one account, or for public data without a key and its secret.
    The environment is never read.

    Args:
      api_key: The account's API key.
      api_secret: The key's secret.
      account_id: Root SDK account key, the first segment of every market ID;
        defaults to the venue ID.
    """
    if api_key and api_secret:
      client = Bitstamp.new(api_key=api_key, api_secret=api_secret)
    else:
      client = Bitstamp.new(public=True)
    return cls(client=client, account_id=account_id)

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

  async def load_markets(self, *, refetch: bool = False) -> Mapping[str, MarketInfo]:
    """Every market by name, from one request, cached until `refetch`."""
    async with self.lock:
      if refetch or not self.markets:
        rows = await self.call(self.client.market.markets)
        self.markets.clear()
        self.markets.update((row['name'], row) for row in rows)
    return self.markets

  async def listed(self, kind: Kind) -> list[str]:
    """The names of every market of one kind, disabled ones included."""
    markets = await self.load_markets()
    return [name for name, row in markets.items() if market_kind(row) == kind]

  async def row(
    self, name: str, *, kind: Kind | None = None, refetch: bool = False
  ) -> MarketInfo:
    """One market by name, of `kind` when given. Its `market_symbol` is what requests
    and channels take.

    Raises:
      ValueError: Bitstamp lists no market of that name (and kind).
    """
    row = (await self.load_markets(refetch=refetch)).get(name)
    if row is None or kind not in (None, market_kind(row)):
      label = 'market' if kind is None else f'{kind} market'
      raise ValueError(f'Unknown Bitstamp {label}: {name!r}')
    return row

  async def tickers(self, *, ttl: timedelta | None) -> Mapping[str, ListedTicker]:
    """The ticker of every market by name, spot and perpetual, from one request shared
    for `ttl` (see `SharedReads`)."""

    async def fetch() -> Mapping[str, ListedTicker]:
      """Request the tickers and key them by market name."""
      rows = await self.call(self.client.market.tickers)
      return {row['market']: row for row in rows}

    return await self.reads.read('tickers', fetch, ttl=ttl)
