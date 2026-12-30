"""Pacifica client ownership, request middleware, shared reads and shared streams."""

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
  Sequence,
  TypedDict,
  TypeVar,
)
from typed_core.util import StreamManager
from typed_pacifica import Pacifica
from typed_pacifica.core import Network
from typed_pacifica.account.info import AccountInfo
from typed_pacifica.account.positions import Position
from typed_pacifica.markets.info import Market
from typed_pacifica.orders.open import OpenOrder
from typed_pacifica.schemas import InstrumentType, MarketPrices
from typed_pacifica.streams.account_trades import Payload as Fills
from tribulnation.sdk import SDK
from tribulnation.sdk.core import (
  AuthError,
  ManagedResource,
  SharedReads,
  Subscription,
  exception_wrapper,
)
from tribulnation.sdk.market import Book

T = TypeVar('T')


class Settings(TypedDict, total=False):
  """Pacifica order settings, under `settings['pacifica']`."""

  reduce_only: bool
  """Only ever reduce the position. Defaults to false; spot orders refuse it."""


VenueId = Literal['pacifica', 'pacifica_testnet']
"""Pacifica's venue IDs: mainnet, and testnet as a separate venue."""

wrap_exceptions = exception_wrapper()

COLLATERAL = 'USDC'
"""The collateral and quote asset: PnL, funding and every fee but a spot buy's settle in
it."""
FUNDING_INTERVAL = timedelta(hours=1)
"""Pacifica settles funding every hour, on the hour."""
CACHED = timedelta.max
"""The `ttl` of reads that stay cached until refetched."""


def upstream(manager: Callable[[], StreamManager[T, Any, Any]]) -> Subscription[T]:
  """Share one client subscription, opened with its first subscriber and closed with its
  last, translating its exceptions."""

  @wrap_exceptions
  async def connect() -> Subscription.Context[T]:
    """Subscribe on the client's one WebSocket connection."""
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

  client: Pacifica
  network: Network = 'mainnet'
  """The deployment this client is connected to."""
  account_id: str | None = None
  """Root SDK account key; `None` when built directly, reporting `venue_id` instead."""
  address: str | None = None
  """The account every account read is for: Pacifica's account reads are public."""
  reads: SharedReads = field(default_factory=SharedReads)
  """Reads shared between markets and concurrent callers."""
  books: dict[str, Subscription[Book]] = field(
    default_factory=dict[str, Subscription[Book]]
  )
  """One shared upstream book per market."""
  quotes: dict[str, Subscription[Book]] = field(
    default_factory=dict[str, Subscription[Book]]
  )
  """One shared upstream best bid and offer per market."""

  @classmethod
  def new(
    cls,
    *,
    address: str | None = None,
    private_key: str | None = None,
    api_key: str | None = None,
    network: Network = 'mainnet',
    validate: bool = True,
    account_id: str | None = None,
  ):
    """Build a client for one account from explicit credentials.

    Args:
      address: The account's address; enough for every account read. Required with an
        agent key, which otherwise acts on its own address.
      private_key: The key that signs orders, cancels and leverage changes: the
        account's own, or an agent key bound to it.
      api_key: Raises the rate limits; gives no access.
      network: Pacifica deployment.
      validate: Validate responses.
      account_id: Root SDK account key, the first segment of every market ID;
        defaults to the venue ID.
    """
    if private_key:
      client = Pacifica.new(
        network=network,
        account=address,
        private_key=private_key,
        api_key=api_key,
        validate=validate,
      )
      address = client.api.credentials.account
    else:
      # A client given only an address would look for a key in the environment.
      client = Pacifica.new(
        network=network, api_key=api_key, public=True, validate=validate
      )
    return cls(
      client=client, network=network, account_id=account_id, address=address or None
    )

  @property
  def venue_id(self) -> VenueId:
    """The deployment's venue ID."""
    return 'pacifica' if self.network == 'mainnet' else 'pacifica_testnet'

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

  def require_account(self) -> str:
    """The account account reads are for, before any request.

    Raises:
      AuthError: Neither an address nor a key was configured.
    """
    if self.address is None:
      raise AuthError(
        'Pacifica account reads need the account: configure its `address` (or its key)'
      )
    return self.address

  async def markets(self, *, refetch: bool = False) -> Mapping[str, Market]:
    """Every listed market by symbol, spot included, cached until `refetch`."""

    async def fetch() -> Mapping[str, Market]:
      """One request for every market."""
      rows = await self.call(self.client.markets.info)
      return {m['symbol']: m for m in rows}

    return await self.reads.read(('markets',), fetch, ttl=None if refetch else CACHED)

  async def market(
    self, symbol: str, kind: InstrumentType, *, refetch: bool = False
  ) -> Market:
    """One market's row.

    Raises:
      ValueError: Pacifica lists no market of that symbol and kind.
    """
    row = (await self.markets(refetch=refetch)).get(symbol)
    if row is None or row['instrument_type'] != kind:
      raise ValueError(f'Unknown Pacifica {kind} market: {symbol!r}')
    return row

  async def spot_assets(self) -> Mapping[str, str]:
    """The base asset of every listed spot market, by symbol."""
    rows = await self.markets()
    return {
      s: m['base_asset'] for s, m in rows.items() if m['instrument_type'] == 'spot'
    }

  async def prices(self, *, ttl: timedelta | None) -> Mapping[str, MarketPrices]:
    """Every market's prices, funding, open interest and volume by symbol."""

    async def fetch() -> Mapping[str, MarketPrices]:
      """One request for every market."""
      rows = await self.call(self.client.markets.prices)
      return {p['symbol']: p for p in rows}

    return await self.reads.read(('prices',), fetch, ttl=ttl)

  async def info(self, *, ttl: timedelta | None) -> AccountInfo:
    """The account's balances, margin and fee rates."""
    account = self.require_account()
    return await self.reads.read(
      ('info',),
      lambda: self.call(lambda: self.client.account.info(account)),
      ttl=ttl,
    )

  async def positions(self, *, ttl: timedelta | None) -> Sequence[Position]:
    """Every open position of the account."""
    account = self.require_account()
    found = await self.reads.read(
      ('positions',),
      lambda: self.call(lambda: self.client.account.positions(account)),
      ttl=ttl,
    )
    return found['data']

  async def open_orders(self, *, ttl: timedelta | None) -> Sequence[OpenOrder]:
    """The account's resting limit orders in every market; stop, take-profit and TWAP
    orders are left out."""
    account = self.require_account()
    found = await self.reads.read(
      ('open_orders',),
      lambda: self.call(lambda: self.client.orders.open(account)),
      ttl=ttl,
    )
    return [o for o in found['data'] if o['order_type'] == 'limit']

  @cached_property
  def fills(self) -> Subscription[Fills]:
    """The account's one fills upstream, every market.

    Raises:
      AuthError: Neither an address nor a key was configured.
    """
    account = self.require_account()
    return upstream(lambda: self.client.streams.account_trades(account))
