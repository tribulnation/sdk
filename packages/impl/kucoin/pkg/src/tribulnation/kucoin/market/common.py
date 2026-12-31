"""Shared client ownership, instrument metadata, account reads and native identities."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from functools import cached_property
from typing_extensions import (
  AsyncContextManager,
  AsyncIterable,
  AsyncIterator,
  Awaitable,
  Callable,
  Iterable,
  Literal,
  TypeVar,
)

from typed_kucoin.account import Account
from typed_kucoin.account.futures_account import FuturesAccountOverview
from typed_kucoin.account.spot_accounts import SpotAccountEntry
from typed_kucoin.schemas import (
  FuturesContract,
  FuturesOrderEvent,
  PositionDetail,
  SpotSymbol,
)
from typed_kucoin.schemas import UtaExecutionEvent, UtaPosition
from typed_kucoin.streams.spot_margin_private.order_v2 import OrderChangeEvent
from typed_kucoin.uta.account.balance import UtaAccountBalance
from typed_kucoin.uta.account.overview import UtaAccountOverview
from tribulnation.sdk import SDK
from tribulnation.sdk.core import (
  ApiError,
  ManagedResource,
  OverflowPolicy,
  SharedReads,
  SkippingView,
  Subscription,
  exception_wrapper,
)
from tribulnation.sdk.market import Book
from ..core import Mixin
from ..errors import error_code
from .transport import DEFAULT_TRANSPORT, OrderSockets, OrderTransport

U = TypeVar('U')
Scope = Literal['spot', 'perp']
"""The two product lines: spot and linear perpetual futures."""
Mode = Literal['classic', 'unified']
"""The account's mode: Classic (separate spot and futures accounts and APIs) or Unified
Trading Account (one account and one API for every product line)."""
Feed = Literal['spot', 'perp', 'unified']
"""A private order-event upstream: one per Classic product line, one for UTA."""
OrderEvent = OrderChangeEvent | FuturesOrderEvent | UtaExecutionEvent
"""A private push of a fill or order change: Classic spot or futures order lifecycle, or
a UTA execution."""
SPOT_ACCOUNTS = 'spot_accounts'
"""`SharedReads` key of the spot `trade` account balances."""
POSITIONS = 'positions'
"""`SharedReads` key of the all-symbol futures position list."""
UTA_BALANCE = 'uta_balance'
"""`SharedReads` key of the UTA per-currency assets."""
UTA_OVERVIEW = 'uta_overview'
"""`SharedReads` key of the UTA margin overview."""
UTA_POSITIONS = 'uta_positions'
"""`SharedReads` key of the UTA open futures positions."""
POSITIONS_PAGE = 200
"""Most rows one UTA position or open-order page holds."""
UNLISTED_CODES: dict[Scope, str] = {'spot': '900001', 'perp': '404000'}
"""Answer of the one-instrument endpoints for a symbol the venue does not list."""
LIST_TTL = timedelta(hours=1)
"""How long a downloaded instrument list serves plain reads before the next read
downloads it again, so discovery picks up new listings and drops delisted instruments."""


def linear_perpetual(row: FuturesContract) -> bool:
  """Select perpetuals whose positive multiplier converts lots to base units."""
  return (
    row['expireDate'] is None
    and not row['isInverse']
    and row['settleCurrency'] == row['quoteCurrency']
    and row['multiplier'] > 0
  )


@dataclass(frozen=True, kw_only=True)
class Shared(Mixin):
  """Own one client and cache instrument definitions, account reads and shared feeds."""

  account_id: str | None = None
  """Root SDK account key; `None` when built directly, reporting `venue_id` instead."""
  spot: dict[str, SpotSymbol] = field(default_factory=dict[str, SpotSymbol])
  perp: dict[str, FuturesContract] = field(default_factory=dict[str, FuturesContract])
  lock: asyncio.Lock = field(default_factory=asyncio.Lock)
  books: dict[tuple[str, str], Subscription[Book]] = field(
    default_factory=dict[tuple[str, str], Subscription[Book]]
  )
  """One five-level upstream per exchange and symbol."""
  quotes: dict[tuple[str, str], Subscription[Book]] = field(
    default_factory=dict[tuple[str, str], Subscription[Book]]
  )
  """One best bid/offer upstream per exchange and symbol."""
  orders: dict[Feed, Subscription[OrderEvent]] = field(
    default_factory=dict[Feed, Subscription[OrderEvent]]
  )
  """One private order-event upstream per feed, fanned out to every market."""
  mode: Mode | None = None
  """The account mode this client was built for; `None` detects it on first use."""
  detected: dict[Literal['mode'], Mode] = field(
    default_factory=dict[Literal['mode'], Mode]
  )
  """The detected account mode, once read."""
  reads: SharedReads = field(default_factory=SharedReads)
  """Account-wide reads shared between markets and concurrent callers (ADR 0054)."""
  leverages: dict[str, int] = field(default_factory=dict[str, int])
  """Last cross leverage read or set per perpetual, sent with each order."""
  order_transport: OrderTransport = DEFAULT_TRANSPORT
  """How orders and cancels are sent: REST, or the trade WebSocket with REST fallback."""
  downloads: dict[Scope, int] = field(default_factory=dict[Scope, int])
  """Complete instrument-list downloads finished so far. A refetch that finds the count
  moved while it waited on `lock` reuses that download instead of repeating it: the
  futures list is about 1.5 MB and blocks the loop for tens of ms to decode and
  validate."""
  loaded_at: dict[Scope, float] = field(default_factory=dict[Scope, float])
  """Loop time at which each list's last download started, for `LIST_TTL`. A list given
  at construction has none and is kept until a refetch."""

  @cached_property
  def sockets(self) -> OrderSockets:
    """The account's order-entry connections, shared by every market."""
    return OrderSockets(
      client=self.client, call=self.call, transport=self.order_transport
    )

  def resources(self) -> Iterable[AsyncContextManager[object]]:
    """The client, then the order sockets' background connects, stopped first on exit."""
    yield from super().resources()
    yield ManagedResource(
      resource=self.sockets.closing(),
      wrap_enter=exception_wrapper(),
      wrap_exit=exception_wrapper(),
    )

  @cached_property
  def futures_api(self) -> Account:
    """Account endpoints that live on the futures host: the futures account overview and
    futures fee rates. typed-kucoin roots every Account endpoint at the spot host, where
    these two do not exist, so they are rebound to the futures connection here."""
    return Account(client=self.client.futures_rest_client)

  @property
  def private(self) -> bool:
    """Whether the client carries credentials."""
    return self.client.default_client.credentials is not None

  async def account_mode(self) -> Mode:
    """The account's mode: the one passed to `new`, else detected once and cached.

    A public client is Classic without a request; it reads only public data, which is
    the same in both modes. Otherwise `GET /api/ua/v2/account/mode` (weight 30, any
    key) answers `CLASSIC` or `UNIFIED` for the key's own account.
    """
    if self.mode is not None:
      return self.mode
    elif not self.private:
      return 'classic'
    else:
      async with self.lock:
        if 'mode' not in self.detected:
          row = await self.call(self.client.uta.account.mode)
          self.detected['mode'] = (
            'unified' if row['selfAccountMode'] == 'UNIFIED' else 'classic'
          )
      return self.detected['mode']

  def must_download(
    self, scope: Scope, *, loaded: bool, refetch: bool, seen: int
  ) -> bool:
    """Whether a list read, holding `lock`, has to download the list.

    It does when nothing is loaded, when the last download is older than `LIST_TTL`,
    or on a refetch when no download has finished since the caller read `seen`, the
    download count before it waited on `lock`. A refetch queued behind a download in
    flight therefore shares it, so its data can be up to one request older than the
    call.
    """
    if not loaded or (refetch and self.downloads.get(scope, 0) == seen):
      return True
    started = self.loaded_at.get(scope)
    now = asyncio.get_running_loop().time()
    return started is not None and now - started >= LIST_TTL.total_seconds()

  def downloaded(self, scope: Scope, *, started: float):
    """Record a finished download of `scope`'s list that started at loop time `started`."""
    self.downloads[scope] = self.downloads.get(scope, 0) + 1
    self.loaded_at[scope] = started

  async def spot_symbols(self, *, refetch: bool = False) -> dict[str, SpotSymbol]:
    """Cache the venue's complete spot definitions, including disabled pairs.

    A plain read downloads only when nothing is cached or the list is older than
    `LIST_TTL`; see `must_download`.

    Args:
      refetch: Serve a download that finished after this call, or that was in flight
        when it was made, rather than the cached list.
    """
    seen = self.downloads.get('spot', 0)
    async with self.lock:
      if self.must_download('spot', loaded=bool(self.spot), refetch=refetch, seen=seen):
        started = asyncio.get_running_loop().time()
        rows = await self.call(self.client.spot.all_symbols)
        self.spot.clear()
        self.spot.update((row['symbol'], row) for row in rows)
        self.downloaded('spot', started=started)
    return self.spot

  async def perp_symbols(self, *, refetch: bool = False) -> dict[str, FuturesContract]:
    """Cache active linear perpetuals, excluding inverse and dated contracts.

    Args:
      refetch: As for `spot_symbols`.
    """
    seen = self.downloads.get('perp', 0)
    async with self.lock:
      if self.must_download('perp', loaded=bool(self.perp), refetch=refetch, seen=seen):
        started = asyncio.get_running_loop().time()
        rows = await self.call(self.client.futures.all_symbols)
        self.perp.clear()
        self.perp.update(
          (row['symbol'], row)
          for row in rows
          if linear_perpetual(row) and row['status'] == 'Open'
        )
        self.downloaded('perp', started=started)
    return self.perp

  async def spot_symbol(self, symbol: str, *, refetch: bool = False) -> SpotSymbol:
    """One spot pair's definition from the cache; `refetch` re-reads only this pair.

    The refresh reads `GET /api/v2/symbols/{symbol}` rather than the whole list. A
    pair the venue no longer lists leaves the cache, raising `KeyError` as a
    full refetch would. The first read still loads the complete list, and so does a
    read once the list is older than `LIST_TTL`. The row is written without `lock`: if
    a full download finishes meanwhile, the later of the two answers is kept.
    """
    if refetch and self.spot:
      try:
        row = await self.call(lambda: self.client.spot.symbol(symbol))
      except ApiError as exc:
        if error_code(exc) != UNLISTED_CODES['spot']:
          raise
        self.spot.pop(symbol, None)
      else:
        self.spot[symbol] = row
    return (await self.spot_symbols())[symbol]

  async def perp_contract(
    self, symbol: str, *, refetch: bool = False
  ) -> FuturesContract:
    """One linear perpetual's definition from the cache; `refetch` re-reads only this
    contract.

    The refresh reads `GET /api/v1/contracts/{symbol}` (a few KB) rather than the
    whole list (about 1.5 MB). A contract no longer open, no longer a linear
    perpetual or no longer listed leaves the cache, raising `KeyError` as a full
    refetch would. The first read still loads the complete list, and so does a read
    once the list is older than `LIST_TTL`. The row is written as in `spot_symbol`.
    """
    if refetch and self.perp:
      try:
        row = await self.call(lambda: self.client.futures.symbol(symbol))
      except ApiError as exc:
        if error_code(exc) != UNLISTED_CODES['perp']:
          raise
        self.perp.pop(symbol, None)
      else:
        if linear_perpetual(row) and row['status'] == 'Open':
          self.perp[symbol] = row
        else:
          self.perp.pop(symbol, None)
    return (await self.perp_symbols())[symbol]

  async def spot_accounts(self, *, ttl: timedelta | None) -> list[SpotAccountEntry]:
    """The spot `trade` account's balances, the only account HF orders spend from."""

    async def fetch() -> list[SpotAccountEntry]:
      """One signed request for every currency."""
      return await self.call(lambda: self.client.account.spot_accounts(type='trade'))

    return await self.reads.read(SPOT_ACCOUNTS, fetch, ttl=ttl)

  async def positions(self, *, ttl: timedelta | None) -> list[PositionDetail]:
    """Every futures position row of the account, one request for all symbols."""

    async def fetch() -> list[PositionDetail]:
      """One signed request for every symbol."""
      return await self.call(self.client.futures.positions.get_position_list)

    return await self.reads.read(POSITIONS, fetch, ttl=ttl)

  async def futures_account(
    self, currency: str, *, ttl: timedelta | None
  ) -> FuturesAccountOverview:
    """The futures account overview of one settlement currency."""

    async def fetch() -> FuturesAccountOverview:
      """One signed request for the currency's pool."""
      return await self.call(lambda: self.futures_api.futures_account(currency))

    return await self.reads.read(('futures_account', currency), fetch, ttl=ttl)

  async def uta_balance(self, *, ttl: timedelta | None) -> UtaAccountBalance:
    """The UTA per-currency assets, one request for every currency."""

    async def fetch() -> UtaAccountBalance:
      """One signed request."""
      return await self.call(self.client.uta.account.balance)

    return await self.reads.read(UTA_BALANCE, fetch, ttl=ttl)

  async def uta_overview(self, *, ttl: timedelta | None) -> UtaAccountOverview:
    """The UTA account-level margin summary, in USD."""

    async def fetch() -> UtaAccountOverview:
      """One signed request."""
      return await self.call(self.client.uta.account.overview)

    return await self.reads.read(UTA_OVERVIEW, fetch, ttl=ttl)

  async def uta_positions(self, *, ttl: timedelta | None) -> list[UtaPosition]:
    """Every open UTA futures position, every page."""

    async def fetch() -> list[UtaPosition]:
      """Page until a short page."""
      rows: list[UtaPosition] = []
      page = 1
      while True:
        batch = await self.call(
          lambda: self.client.uta.positions.open_positions(
            page_number=page, page_size=POSITIONS_PAGE
          )
        )
        rows.extend(batch)
        if len(batch) < POSITIONS_PAGE:
          return rows
        page += 1

    return await self.reads.read(UTA_POSITIONS, fetch, ttl=ttl)

  @asynccontextmanager
  async def stream(
    self,
    scope: Feed,
    connect: Callable[[], Awaitable[Subscription.Context[OrderEvent]]],
    *,
    select: Callable[[OrderEvent], U | None],
    queue_size: int,
    overflow: OverflowPolicy,
  ) -> AsyncIterator[AsyncIterable[U]]:
    """Subscribe to the product line's shared order-event upstream, mapping per market.

    The upstream opens with its first subscriber and closes with its last. When the
    connection drops every subscriber fails with `NetworkError`; subscribing again
    reconnects with a fresh bullet token and resubscribes.
    """
    if scope not in self.orders:
      self.orders[scope] = Subscription(connect)
    async with self.orders[scope].subscribe(
      queue_size=queue_size, overflow=overflow
    ) as upstream:

      async def selected() -> AsyncIterator[U]:
        """Yield this subscriber's view of each shared event."""
        async for item in upstream:
          if (value := select(item)) is not None:
            yield value

      yield SkippingView(selected(), upstream)


@dataclass(frozen=True, kw_only=True)
class Public(SDK):
  """Share one resource owner across venue, exchange and market objects."""

  shared: Shared

  @property
  def venue_id(self) -> Literal['kucoin']:
    """The Catalogue platform ID."""
    return 'kucoin'

  @property
  def account_id(self) -> str:
    """Root SDK account key this object was opened under, else `venue_id`."""
    return self.shared.account_id or self.venue_id

  def resources(self) -> Iterable[AsyncContextManager[object]]:
    """Enter the shared owner through the SDK lifecycle."""
    yield self.shared
