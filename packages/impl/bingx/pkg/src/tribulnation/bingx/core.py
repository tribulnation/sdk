"""BingX client ownership, request middleware, shared reads and shared streams."""

from collections import deque
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from functools import cached_property
import asyncio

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
from typed_bingx import BingX
from typed_bingx.spot.market.symbols import SpotSymbol
from typed_bingx.spot.market.ticker import SpotTicker
from typed_bingx.spot.streams.private.orders import OrderMessage
from typed_bingx.swap.account.balance import SwapBalance
from typed_bingx.swap.account.positions import SwapPosition
from typed_bingx.swap.market.contracts import SwapContract
from typed_bingx.swap.market.schemas import SwapMarkPrice, SwapTicker
from typed_bingx.swap.trade.leverage import SwapLeverage
from typed_bingx.swap.trade.schemas import Order as SwapOrder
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
ExchangeId = Literal['spot', 'perp']
"""The exchanges that list markets. The same symbol can be on both."""
BookLevels = Literal[5, 10, 20, 50, 100, 500, 1000]
"""The depths BingX serves a book at. Streams of perpetuals end at 100."""
BookFeed = BookLevels | Literal[1]
"""A depth, or 1 for the best bid/offer channel."""

wrap_exceptions = exception_wrapper()

CACHED = timedelta(hours=1)
"""How long the lists of markets are reused. BingX cuts a price or size that is off its step
instead of refusing it, so old steps must not stay in use."""
MODE_TTL = timedelta(minutes=1)
"""How long the account's modes are reused, whatever `ttl` a caller gives: BingX allows 2
reads a second."""
PAUSE = 0.2
"""Seconds between two requests of a call BingX allows 5 times a second."""
MISSING_LIMIT = 10
"""How many missing perpetual orders end the lookups of placement calls, and how many
lookups run at once: together below the 20 after which BingX blocks the call."""


class Settings(TypedDict, total=False):
  """BingX settings, under `settings['bingx']`. Spot takes none."""

  reduce_only: bool
  """Only reduce the position on a perpetual, never open or grow one."""


@dataclass
class Paced:
  """One call's requests, sent one after another and `PAUSE` apart."""

  lock: asyncio.Lock = field(default_factory=asyncio.Lock)
  ready: float = 0
  """When the next one may go out."""

  async def send(self, fn: Callable[[], Awaitable[T]]) -> T:
    """Wait for its turn, then send it."""
    async with self.lock:
      loop = asyncio.get_running_loop()
      await asyncio.sleep(self.ready - loop.time())
      try:
        return await fn()
      finally:
        self.ready = loop.time() + PAUSE


@dataclass
class Missing:
  """The account's lookups of perpetual orders that BingX did not find."""

  times: deque[float] = field(
    default_factory=lambda: deque[float](maxlen=MISSING_LIMIT)
  )
  """When the last ones were."""
  slots: asyncio.Semaphore = field(
    default_factory=lambda: asyncio.Semaphore(MISSING_LIMIT)
  )
  """Held during a lookup of a placement call, which may miss too."""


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
  books: dict[tuple[ExchangeId, str, BookFeed], Subscription[Book]] = field(
    default_factory=dict[tuple[ExchangeId, str, BookFeed], Subscription[Book]]
  )
  """One shared upstream book per market and depth."""
  leverage_reads: Paced = field(default_factory=Paced)
  open_orders_reads: Paced = field(default_factory=Paced)
  """Reads of perpetuals that go once per market or order. One too many blocks the call for
  about 5 minutes."""
  missing: Missing = field(default_factory=Missing)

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

  def margin_coin(self, settlement: str) -> str:
    """The coin of the money behind contracts that settle in `settlement`: on demo
    trading BingX says `USDT` and uses virtual money, `VST`."""
    return 'VST' if self.demo else settlement

  @SDK.method
  @wrap_exceptions
  async def call(self, fn: Callable[[], Awaitable[T]]) -> T:
    """Translate one request, or one page: the unit SDK retries apply to."""
    return await fn()

  async def symbols(self, *, refetch: bool = False) -> Mapping[str, SpotSymbol]:
    """Every spot pair by symbol, delisted ones included, at most `CACHED` old."""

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

  async def contracts(self, *, refetch: bool = False) -> Mapping[str, SwapContract]:
    """Every USDT-M contract by symbol, delisted ones included, at most `CACHED` old."""

    async def fetch() -> Mapping[str, SwapContract]:
      """One request for every contract."""
      rows = await self.call(self.client.swap.market.contracts)
      return {row['symbol']: row for row in rows}

    return await self.reads.read(('contracts',), fetch, ttl=None if refetch else CACHED)

  async def swap_tickers(self, *, ttl: timedelta | None) -> Mapping[str, SwapTicker]:
    """The 24h ticker by symbol of every contract whose market is open."""

    async def fetch() -> Mapping[str, SwapTicker]:
      """One request for every contract."""
      found = await self.call(self.client.swap.market.ticker)
      rows = found if isinstance(found, list) else [found]
      return {row['symbol']: row for row in rows}

    return await self.reads.read(('swap_tickers',), fetch, ttl=ttl)

  async def premiums(
    self, symbol: str | None = None, *, ttl: timedelta | None
  ) -> Mapping[str, SwapMarkPrice]:
    """Index, mark and funding by symbol, of one contract or of every one whose market is
    open."""

    async def fetch() -> Mapping[str, SwapMarkPrice]:
      """One request."""
      found = await self.call(lambda: self.client.swap.market.premium_index(symbol))
      rows = found if isinstance(found, list) else [found]
      return {row['symbol']: row for row in rows}

    return await self.reads.read(('premiums', symbol), fetch, ttl=ttl)

  async def hedge_mode(self) -> bool:
    """Whether the account holds long and short positions apart, not one per contract."""

    async def fetch() -> bool:
      """One request."""
      found = await self.call(self.client.swap.trade.position_mode)
      return found['dualSidePosition']

    return await self.reads.read(('hedge_mode',), fetch, ttl=MODE_TTL)

  async def multi_assets(self) -> bool:
    """Whether several assets back the account's perpetuals. Demo trading has no such
    mode, nor the call."""

    async def fetch() -> bool:
      """One request."""
      found = await self.call(self.client.swap.trade.asset_mode)
      return found['assetMode'] == 'multiAssetsMode'

    if self.demo:
      return False
    else:
      return await self.reads.read(('multi_assets',), fetch, ttl=MODE_TTL)

  async def swap_balances(self, *, ttl: timedelta | None) -> Mapping[str, SwapBalance]:
    """The balances behind the perpetuals, by coin: the only source of a pool's figures.

    Raises:
      NotImplementedError: The account is in multi-assets mode.
    """

    async def fetch() -> Mapping[str, SwapBalance]:
      """One request for every coin."""
      currency = 'VST' if self.demo else None
      rows = await self.call(lambda: self.client.swap.account.balance(currency))
      return {row['asset']: row for row in rows}

    if await self.multi_assets():
      raise NotImplementedError(
        'BingX publishes no collateral figures for an account in multi-assets mode. '
        'Switch to single-asset mode. What works in this mode: `collateral_id()`, the '
        'collateral of isolated positions by market, positions and public data.'
      )
    return await self.reads.read(('swap_balances',), fetch, ttl=ttl)

  async def swap_positions(self, *, ttl: timedelta | None) -> Sequence[SwapPosition]:
    """The account's open positions, every contract."""

    async def fetch() -> Sequence[SwapPosition]:
      """One request for every contract."""
      return await self.call(self.client.swap.account.positions)

    return await self.reads.read(('swap_positions',), fetch, ttl=ttl)

  async def leverage_row(self, symbol: str) -> SwapLeverage:
    """The contract's leverage and its maximum. One request, in turn."""
    return await self.leverage_reads.send(
      lambda: self.call(lambda: self.client.swap.trade.leverage(symbol))
    )

  async def leverage(self, symbol: str, *, ttl: timedelta | None) -> Decimal:
    """The contract's leverage, the lower one where its two sides differ."""

    async def fetch() -> Decimal:
      """One request."""
      row = await self.leverage_row(symbol)
      return Decimal(min(row['longLeverage'], row['shortLeverage']))

    return await self.reads.read(('leverage', symbol), fetch, ttl=ttl)

  async def set_leverage(self, symbol: str, leverage: int):
    """Set the contract's leverage in one-way mode, and forget the one read.

    Raises:
      ValueError: It is above the contract's maximum. BingX would set the maximum, and
        reply as if it had set the leverage asked for.
    """
    row = await self.leverage_row(symbol)
    maximum = min(row['maxLongLeverage'], row['maxShortLeverage'])
    if leverage > maximum:
      raise ValueError(f'The highest leverage of {symbol} is {maximum}, not {leverage}')
    try:
      await self.call(
        lambda: self.client.swap.trade.set_leverage(
          symbol, side='BOTH', leverage=leverage
        )
      )
    finally:  # A failed request may have changed it too.
      self.reads.forget(('leverage', symbol))

  async def swap_open_orders(self, symbol: str) -> Sequence[SwapOrder]:
    """The contract's open limit orders. Callers share a request that waits for its turn,
    never one already sent, which may miss an order placed since."""
    key = ('swap_open_orders', symbol)

    async def fetch() -> Sequence[SwapOrder]:
      """One request."""
      self.reads.forget(key)  # It goes out now: later callers need another.
      found = await self.call(
        lambda: self.client.swap.trade.open_orders(symbol, type='LIMIT')
      )
      return found['orders']

    return await self.reads.read(
      key, lambda: self.open_orders_reads.send(fetch), ttl=timedelta(0)
    )
