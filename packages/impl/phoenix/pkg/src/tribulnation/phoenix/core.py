"""Phoenix client ownership, request middleware, shared reads and shared streams."""

from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from functools import cached_property
import asyncio

from pydantic import Field, StrictBool, TypeAdapter, with_config
from typing_extensions import (
  Annotated,
  Any,
  AsyncContextManager,
  AsyncIterator,
  Awaitable,
  Callable,
  Iterable,
  Literal,
  Mapping,
  TypedDict,
  TypeVar,
)
from typed_core.util import StreamManager
from typed_phoenix import Phoenix, RateLimited as ClientRateLimited
from typed_phoenix.exchange.get import Exchange
from typed_phoenix.schemas import ExchangeMarket, LatestMarketStats, SubaccountState
from typed_phoenix.streams.trader_state import TraderStateMessage
from typed_phoenix.trader.state import TraderSnapshot
from tribulnation.sdk import SDK
from tribulnation.sdk.core import (
  AuthError,
  ManagedResource,
  MissingData,
  NetworkError,
  RateLimited,
  SharedReads,
  Subscription,
  exception_wrapper,
)
from tribulnation.sdk.market import Book

from .sender import PRIORITY_FEE, Sender

T = TypeVar('T')
VenueId = Literal['phoenix']
"""Phoenix's venue ID."""


@with_config({'extra': 'forbid'})
class Settings(TypedDict, total=False):
  """Phoenix settings, under `settings['phoenix']`. A cancel reads only `priority_fee`."""

  reduce_only: StrictBool
  """Only ever reduce the position. Defaults to false."""
  valid_for: Annotated[timedelta, Field(gt=timedelta(0))]
  """About how long the order is valid: what has not filled by then never will, resting
  or not. Defaults to 10 seconds for `MARKET`, and to no limit for the others."""
  priority_fee: Annotated[Decimal, Field(ge=0)]
  """SOL to pay for each transaction to land sooner, on top of Solana's own fee. Defaults to
  the account's."""


settings_adapter = TypeAdapter(Settings)


COLLATERAL = 'USDC'
"""The quote asset: PnL, funding and fees settle in it."""
MARKETS_TTL = timedelta(minutes=1)
"""How old the market list may be: caps and statuses change, and a symbol listed again is a
new market."""
FRESH = timedelta(seconds=1)
"""How old the market list of an order may be, so that a burst of orders reads it once."""
PATIENCE = 60.0
"""Seconds a request may spend waiting out rate limits."""

wrap_exceptions = exception_wrapper()
"""Decorate a function so Phoenix client failures surface as SDK exceptions."""


def upstream(manager: Callable[[], StreamManager[T, Any, Any]]) -> Subscription[T]:
  """Share one client subscription, opened with its first subscriber and closed with its
  last, translating its exceptions."""

  @wrap_exceptions
  async def connect() -> Subscription.Context[T]:
    """Subscribe on the client's WebSocket connection."""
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
  """Own one client for one wallet; share its reads and streams between markets."""

  client: Phoenix = field(repr=False)
  address: str | None = None
  """The wallet that owns the account, which every account read is for."""
  priority_fee: Decimal = PRIORITY_FEE
  """SOL that each transaction pays to land sooner, unless its settings say otherwise."""
  account_id: str | None = None
  """Root SDK account key; `None` when built directly, reporting `venue_id` instead."""
  reads: SharedReads = field(default_factory=SharedReads)
  """Reads shared between markets and concurrent callers."""
  books: dict[str, Subscription[Book]] = field(
    default_factory=dict[str, Subscription[Book]]
  )
  """One shared upstream book per market."""

  @classmethod
  def new(
    cls,
    *,
    address: str | None = None,
    private_key: str | None = None,
    rpc_url: str | None = None,
    priority_fee: Decimal = PRIORITY_FEE,
    account_id: str | None = None,
  ):
    """Build a client for one wallet; the environment is never read.

    Args:
      address: The wallet that owns the account; enough for every account read. The key's
        own by default, so it is required with a position authority's key.
      private_key: The key that signs orders: a position authority's, or the wallet's own.
      rpc_url: URL of the Solana node that orders are sent through. Required with a key.
      priority_fee: SOL that each transaction pays to land sooner.
      account_id: Root SDK account key, the first segment of every market ID;
        defaults to the venue ID.

    Raises:
      ValueError: There is a key and no node.
    """
    if private_key:
      if not rpc_url:
        raise ValueError('Phoenix orders need a Solana node: pass its `rpc_url`')
      client = Phoenix.new(
        private_key=private_key, authority=address or None, rpc_url=rpc_url
      )
      address = client.credentials.authority
    else:
      # Given only an address, the client would look for a node in the environment.
      client = Phoenix.new(public=True, rpc_url=rpc_url)
    return cls(
      client=client,
      address=address or None,
      priority_fee=priority_fee,
      account_id=account_id,
    )

  @property
  def venue_id(self) -> VenueId:
    """The venue ID."""
    return 'phoenix'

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
  async def call(
    self, fn: Callable[[], Awaitable[T]], *, patience: float = PATIENCE
  ) -> T:
    """Translate one read, or one page: the unit SDK retries apply to. A read that Phoenix
    refuses for its rate limit is sent again after the wait it asks for.

    Args:
      fn: The read.
      patience: Seconds that the waits may add up to.

    Raises:
      RateLimited: They add up to more.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + patience
    while True:
      try:
        return await fn()
      except ClientRateLimited as exc:
        wait = (exc.args[-1] or 0) + 1
        if loop.time() + wait > deadline:
          raise
      await asyncio.sleep(wait)

  def require_address(self) -> str:
    """The wallet account reads are for, before any request.

    Raises:
      AuthError: Neither an address nor a key was configured.
    """
    if self.address is None:
      raise AuthError('Phoenix account reads need the wallet: configure its `address`')
    return self.address

  @cached_property
  def sender(self) -> Sender:
    """What signs, sends and remembers the wallet's orders."""
    return Sender(client=self.client, priority_fee=self.priority_fee)

  def require_key(self):
    """Check that orders can be signed, before any request.

    Raises:
      AuthError: No key was configured.
    """
    if self.client.credentials.key is None:
      raise AuthError('Phoenix orders need a `private_key` and an `rpc_url`')

  async def exchange(
    self,
    *,
    refetch: bool = False,
    ttl: timedelta = MARKETS_TTL,
    patience: float = PATIENCE,
  ) -> Exchange:
    """Every market's parameters and the addresses orders need."""
    # The wait for a rate limit is each caller's own: an order never joins one.
    return await self.call(
      lambda: self.reads.read(
        'exchange', self.client.exchange.get, ttl=None if refetch else ttl
      ),
      patience=patience,
    )

  async def order_exchange(self, *, max_age: timedelta) -> Exchange:
    """What orders and cancels are built from, read now: a symbol listed again is a new
    market. While Phoenix refuses or fails to answer, the last one read, without waiting.

    Args:
      max_age: How old that one may be.

    Raises:
      RateLimited: There is none that young. Nothing was sent.
      NetworkError: The same.
    """
    try:
      return await self.exchange(ttl=FRESH, patience=0)
    except (NetworkError, RateLimited) as exc:
      if (last := self.reads.answers.get('exchange')) is not None:
        if asyncio.get_running_loop().time() - last[0] < max_age.total_seconds():
          return last[1]
      if isinstance(exc, RateLimited):
        raise
      raise NetworkError('Nothing was sent: Phoenix did not answer') from exc

  async def markets(self, *, refetch: bool = False) -> Mapping[str, ExchangeMarket]:
    """Every listed market by symbol, whatever its status."""
    found = await self.exchange(refetch=refetch)
    return {row['symbol']: row for row in found['markets']}

  async def market(self, symbol: str, *, refetch: bool = False) -> ExchangeMarket:
    """One market's parameters.

    Raises:
      ValueError: Phoenix lists no such market.
    """
    row = (await self.markets(refetch=refetch)).get(symbol)
    if row is None:
      raise ValueError(f'Unknown Phoenix market: {symbol!r}')
    return row

  async def stats(self, *, ttl: timedelta | None) -> Mapping[str, LatestMarketStats]:
    """Prices, funding, open interest and volume by symbol. A market listed minutes ago is
    absent."""
    found = await self.reads.read(
      'stats', lambda: self.call(self.client.exchange.latest_stats), ttl=ttl
    )
    return {row['symbol']: row for row in found['markets']}

  async def market_stats(
    self, symbol: str, *, ttl: timedelta | None
  ) -> LatestMarketStats:
    """One market's statistics.

    Raises:
      MissingData: Phoenix has none yet.
    """
    row = (await self.stats(ttl=ttl)).get(symbol)
    if row is None:
      raise MissingData(
        f'Phoenix has no statistics of {symbol} yet', market_id=symbol, field='stats'
      )
    return row

  async def state(self, *, ttl: timedelta | None) -> TraderSnapshot:
    """The wallet's accounts: balances, positions, resting orders and margin."""
    address = self.require_address()
    found = await self.reads.read(
      'state',
      lambda: self.call(lambda: self.client.trader.state(address)),
      ttl=ttl,
    )
    return found['snapshot']

  async def cross(self, *, ttl: timedelta | None) -> SubaccountState | None:
    """The wallet's cross-margin account, the one the market surface is about; `None` when
    it has none."""
    for account in (await self.state(ttl=ttl))['subaccounts']:
      if account['subaccountIndex'] == 0:
        return account

  @cached_property
  def trader_updates(self) -> Subscription[TraderStateMessage]:
    """The wallet's one upstream of changes, in every market.

    Raises:
      AuthError: Neither an address nor a key was configured.
    """
    address = self.require_address()
    return upstream(
      lambda: self.client.streams.trader_state(address, trader_pda_index=0)
    )
