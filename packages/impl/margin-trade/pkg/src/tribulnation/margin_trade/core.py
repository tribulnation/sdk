"""margin.trade client ownership, cached metadata, shared streams and the request seam."""

from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from functools import cached_property
import asyncio
from typing_extensions import (
  Any,
  AsyncContextManager,
  AsyncIterable,
  AsyncIterator,
  Awaitable,
  Callable,
  Iterable,
  Literal,
  NamedTuple,
  TypedDict,
  TypeVar,
)
from typed_margin_trade import MarginTrade, Wallet
from typed_margin_trade.info.spot_clearinghouse_state import SpotClearinghouseState
from typed_margin_trade.schemas import (
  ActiveAssetData,
  ClearinghouseState,
  Fill,
  L2Book,
  OrderDetail,
  PerpAssetCtx,
  PerpUniverseItem,
  SpotPair,
  SpotToken,
)
from typed_margin_trade.info.frontend_open_orders import FrontendOpenOrder
from .perps import PERP_ITEMS, PerpItem
from tribulnation.sdk.core import (
  SharedReads,
  AuthError,
  ManagedResource,
  OverflowPolicy,
  SDK,
  SkippingView,
  Subscription,
  exception_wrapper,
)
from tribulnation.sdk.market import Book, OrderState, Trade

T = TypeVar('T')
U = TypeVar('U')
VenueId = Literal['margin-trade', 'margin-trade-testnet']
wrap_exceptions = exception_wrapper()

MAX_SIGNIFICANT_FIGURES = 5
"""Prices carry at most five significant figures; integer prices always pass
(Hyperliquid's tick rule, which margin.trade inherits)."""
PERP_PRICE_DECIMALS = 6
"""Perpetual prices carry at most `6 - szDecimals` decimals."""
SPOT_PRICE_DECIMALS = 8
"""Spot prices carry at most `8 - szDecimals` decimals."""
SPOT_ASSET_OFFSET = 10000
"""Order actions address spot pair `i` as asset `10000 + i`."""
FUNDING_INTERVAL = timedelta(hours=1)
"""Funding settles every hour, on the hour."""
PERP_ASSET = 'USDC'
"""The perpetual wallet's collateral, as transfer history and `perpBalance` name it."""
PERP_FEE_ASSET = 'USD'
"""The `feeToken` perpetual fills are charged in."""


class Settings(TypedDict, total=False):
  """margin.trade settings, under `settings['margin-trade']`."""

  limit_tif: Literal['Gtc', 'Ioc', 'Alo']
  """Time in force of a `LIMIT` order, as Hyperliquid's `limit_tif`. Defaults to
  `'Gtc'`; `'Ioc'` fills what it can at the limit price or better and cancels the rest,
  `'Alo'` only rests. `MARKET` and `POST_ONLY` orders ignore it."""


def tick_size(sz_decimals: int, *, max_decimals: int) -> Decimal:
  """The finest price step, `10^-(max_decimals - szDecimals)`; coarser prices also need
  at most `MAX_SIGNIFICANT_FIGURES` significant figures, integers excepted
  (`Rules.sig_figs`)."""
  return Decimal(10) ** -(max_decimals - sz_decimals)


def parse_book(raw: L2Book, levels: int | None = None) -> Book:
  """An `l2Book` snapshot; an empty book arrives as `levels: []`."""
  sides = raw['levels']
  bids, asks = (sides[0], sides[1]) if sides else ([], [])
  book = Book(
    bids=[Book.Entry(price=level['px'], qty=level['sz']) for level in bids],
    asks=[Book.Entry(price=level['px'], qty=level['sz']) for level in asks],
    time=raw['time'],
  )
  return book.limit(levels) if levels else book


def parse_trade(fill: Fill) -> Trade:
  """A fill, signed by side; `isTaker` decides the role (`crossed` can disagree)."""
  sign = 1 if fill['side'] == 'B' else -1
  return Trade(
    id=str(fill['tid']),
    order_id=str(fill['oid']),
    price=fill['px'],
    qty=sign * fill['sz'],
    time=fill['time'],
    maker=not fill['isTaker'],
    fee=Trade.Fee(amount=fill['fee'], asset=fill['feeToken']),
    details=fill,
  )


def order_state(order: OrderDetail | FrontendOpenOrder, *, active: bool) -> OrderState:
  """An order with signed quantities; the filled part is `origSz - sz`."""
  sign = 1 if order['side'] == 'B' else -1
  return OrderState(
    id=str(order['oid']),
    price=order['limitPx'] or Decimal(0),
    qty=sign * order['origSz'],
    filled_qty=sign * (order['origSz'] - order['sz']),
    active=active,
    details=order,
  )


class Pair(NamedTuple):
  """A spot pair with its base and quote tokens."""

  pair: SpotPair
  base: SpotToken
  quote: SpotToken


def new_client(
  *, address: str | None, private_key: str | None, mainnet: bool, validate: bool
) -> MarginTrade:
  """
  Build a client signing as the master key or as an approved agent of `address`.

  Args:
    address: Master account address; derived from the key when omitted.
    private_key: The master's key or an approved agent's; `None` builds a public client.
    mainnet: Use mainnet when true, testnet when false.
    validate: Validate responses.
  """
  if private_key is None:
    return MarginTrade.new(public=True, mainnet=mainnet, validate=validate)
  wallet = Wallet.parse(private_key)
  vault = address if address is not None and address != wallet.address else None
  return MarginTrade.new(wallet, vault=vault, mainnet=mainnet, validate=validate)


@dataclass
class MasterAccount:
  """The account a signed client acts for, as `getUser` names it on entry."""

  address: str | None = None


@dataclass(frozen=True, kw_only=True)
class Shared(SDK):
  """Own one client, its market metadata and the account's shared streams."""

  client: MarginTrade
  mainnet: bool
  maybe_address: str | None = None
  """The configured account address: the master's."""
  master: MasterAccount = field(default_factory=MasterAccount)
  """The signing key's master account, settled on entry (`checked_master`)."""
  account_id: str | None = None
  """Root SDK account key; `None` when built directly, reporting `venue_id` instead."""
  perps: dict[str, PerpItem] = field(default_factory=dict[str, PerpItem])
  pairs: dict[str, Pair] = field(default_factory=dict[str, Pair])
  margin_tables: list[tuple[int, Any]] = field(default_factory=list[tuple[int, Any]])
  """`meta`'s margin tables, cached with `perps` and not validated. Each is named by the
  maximum leverage of the markets that use it."""
  reads: SharedReads = field(default_factory=SharedReads)
  """Account reads shared between concurrent callers."""
  lock: asyncio.Lock = field(default_factory=asyncio.Lock)
  books: dict[str, Subscription[Book]] = field(
    default_factory=dict[str, Subscription[Book]]
  )
  """One `l2Book` upstream per coin."""
  fills: dict[str, Subscription[Trade]] = field(
    default_factory=dict[str, Subscription[Trade]]
  )
  """One `userFills` upstream per coin: the venue pushes fills only per coin."""

  @property
  def venue_id(self) -> VenueId:
    """The network-specific venue ID."""
    return 'margin-trade' if self.mainnet else 'margin-trade-testnet'

  @property
  def address(self) -> str:
    """The account address, required by every account read: the configured one, else
    the signing key's master account (settled on entry), else the key's own address."""
    address = self.maybe_address or self.master.address or self.client.account
    if address is None:
      raise AuthError('margin.trade account reads need an `address` or a private key')
    return address

  @cached_property
  def client_resource(self) -> ManagedResource[object]:
    """Own the client with the venue's entry and cleanup policies."""
    return ManagedResource(
      resource=self.client, wrap_enter=wrap_exceptions, wrap_exit=wrap_exceptions
    )

  def resources(self) -> Iterable[AsyncContextManager[object]]:
    """The client root owns both transports; a signed client also checks its account."""
    yield self.client_resource
    if self.client.credentials is not None:
      yield ManagedResource(
        resource=self.checked_master(),
        wrap_enter=wrap_exceptions,
        wrap_exit=wrap_exceptions,
      )

  @asynccontextmanager
  async def checked_master(self) -> AsyncIterator[None]:
    """Settle the account the signing key acts for: `getUser`'s master account.

    An agent's orders land on its master whatever `address` says, so a mismatch would
    read one account and trade another.

    Raises:
      AuthError: `address` is set and is not the key's master account.
    """
    user = await self.call(self.client.user.get_user)
    master = user['masterAccount']
    if self.maybe_address is not None and self.maybe_address != master:
      raise AuthError(
        f'margin.trade key acts for account {master}, not the configured address '
        f'{self.maybe_address}: set `address` to the master account'
      )
    self.master.address = master
    yield

  @SDK.method
  @wrap_exceptions
  async def call(self, fn: Callable[[], Awaitable[T]]) -> T:
    """Translate and retry one request or one paginator page."""
    return await fn()

  async def perp_universe(self, *, refetch: bool = False) -> dict[str, PerpItem]:
    """Cache the perpetual universe by name, with each market's trading state.

    `meta` is read unvalidated and validated here, since typed-margin-trade's schema drops
    `tradingState` and `venueHalted`.
    """
    async with self.lock:
      if refetch or not self.perps:
        meta = await self.call(lambda: self.client.info.meta(validate=False))
        items = PERP_ITEMS.python(meta['universe'])
        self.perps.clear()
        self.perps.update((item['name'], item) for item in items)
        self.margin_tables[:] = meta.get('marginTables') or []
    return self.perps

  async def spot_pairs(self, *, refetch: bool = False) -> dict[str, Pair]:
    """Cache the spot pairs by name, with their tokens."""
    async with self.lock:
      if refetch or not self.pairs:
        meta = await self.call(self.client.info.spot_meta)
        tokens = {t['index']: t for t in meta['tokens']}
        self.pairs.clear()
        self.pairs.update(
          (p['name'], Pair(p, tokens[p['tokens'][0]], tokens[p['tokens'][1]]))
          for p in meta['universe']
        )
    return self.pairs

  async def clearinghouse_state(self, *, ttl: timedelta | None) -> ClearinghouseState:
    """The perpetual wallet's positions and margin, shared by every perpetual.

    Args:
      ttl: How old a shared answer may be; `None` asks afresh (see `SharedReads`).
    """
    return await self.reads.read(
      'clearinghouseState',
      lambda: self.call(
        lambda: self.client.info.clearinghouse_state(user=self.address)
      ),
      ttl=ttl,
    )

  async def spot_state(self, *, ttl: timedelta | None) -> SpotClearinghouseState:
    """The spot wallet's balances, shared like `clearinghouse_state`."""
    return await self.reads.read(
      'spotClearinghouseState',
      lambda: self.call(
        lambda: self.client.info.spot_clearinghouse_state(self.address)
      ),
      ttl=ttl,
    )

  async def asset_data(self, coin: str, *, ttl: timedelta | None) -> ActiveAssetData:
    """The account's leverage and order sizes on one perpetual, shared like
    `clearinghouse_state`."""
    return await self.reads.read(
      ('activeAssetData', coin),
      lambda: self.call(
        lambda: self.client.info.active_asset_data(user=self.address, coin=coin)
      ),
      ttl=ttl,
    )

  async def resting_orders(self, *, ttl: timedelta | None) -> list[FrontendOpenOrder]:
    """Every resting order of the account, spot and perpetual, shared like
    `clearinghouse_state`."""
    return await self.reads.read(
      'frontendOpenOrders',
      lambda: self.call(
        lambda: self.client.info.frontend_open_orders(user=self.address)
      ),
      ttl=ttl,
    )

  async def contexts(self) -> dict[str, tuple[PerpUniverseItem, PerpAssetCtx]]:
    """Every perpetual with its live context, joined by asset `index`.

    The venue does not list the contexts in universe order.
    """
    meta, ctxs = await self.call(self.client.info.meta_and_asset_ctxs)
    by_index = {ctx['index']: ctx for ctx in ctxs}
    return {
      item['name']: (item, by_index[item['index']])
      for item in meta['universe']
      if item['index'] in by_index
    }

  @asynccontextmanager
  async def stream(
    self,
    subscriptions: dict[str, Subscription[T]],
    key: str,
    connect: Callable[[], Awaitable[Subscription.Context[T]]],
    *,
    select: Callable[[T], U],
    queue_size: int,
    overflow: OverflowPolicy,
  ) -> AsyncIterator[AsyncIterable[U]]:
    """Subscribe to one shared upstream, mapping each item for this subscriber.

    The upstream opens with its first subscriber and closes with its last.
    """
    if key not in subscriptions:
      subscriptions[key] = Subscription(connect)
    async with subscriptions[key].subscribe(
      queue_size=queue_size, overflow=overflow
    ) as upstream:

      async def selected() -> AsyncIterator[U]:
        """This subscriber's view of each shared item."""
        async for item in upstream:
          yield select(item)

      yield SkippingView(selected(), upstream)

  async def connect_book(self, coin: str) -> Subscription.Context[Book]:
    """Open the `l2Book` upstream of one coin; every push is a full snapshot."""
    stream = await self.call(lambda: self.client.streams.l2_book(coin).connect())

    @wrap_exceptions
    async def books() -> AsyncIterator[Book]:
      """Parse each snapshot, translating a dropped socket."""
      async for raw in stream:
        yield parse_book(raw)

    return Subscription.Context(books(), stream.unsubscribe)

  async def connect_fills(self, coin: str) -> Subscription.Context[Trade]:
    """Open the account's `userFills` upstream of one coin."""
    stream = await self.call(
      lambda: self.client.streams.user_fills(user=self.address, coin=coin).connect()
    )

    @wrap_exceptions
    async def trades() -> AsyncIterator[Trade]:
      """Each pushed fill; a snapshot push would repeat history, so it is skipped."""
      async for push in stream:
        if not push.get('isSnapshot'):
          for fill in push['fills']:
            yield parse_trade(fill)

    return Subscription.Context(trades(), stream.unsubscribe)


@dataclass(frozen=True, kw_only=True)
class Public(SDK):
  """Share one resource owner across venue, exchange, market and report objects."""

  shared: Shared

  @classmethod
  def new(
    cls,
    *,
    address: str | None = None,
    private_key: str | None = None,
    mainnet: bool = True,
    validate: bool = True,
    account_id: str | None = None,
  ):
    """
    Create a surface over a new client.

    Args:
      address: Master account address (base58). Alone, it serves the account's reads.
        With `private_key`, entering checks it is the key's master account (`getUser`)
        and raises `AuthError` otherwise; omitted, the master account is used.
      private_key: The master's key, or an approved agent's; any format
        `typed_margin_trade.Wallet.parse` accepts. Needed for trading.
      mainnet: Use mainnet when true, testnet when false.
      validate: Validate responses against the typed client's schemas.
      account_id: Root SDK account key, the first segment of every market ID;
        defaults to the venue ID.
    """
    client = new_client(
      address=address, private_key=private_key, mainnet=mainnet, validate=validate
    )
    return cls(
      shared=Shared(
        client=client,
        mainnet=mainnet,
        maybe_address=address,
        account_id=account_id,
      )
    )

  @property
  def client(self) -> MarginTrade:
    """The shared typed client."""
    return self.shared.client

  @property
  def venue_id(self) -> VenueId:
    """The network-specific venue ID."""
    return self.shared.venue_id

  @property
  def account_id(self) -> str:
    """Root SDK account key this object was opened under, else `venue_id`."""
    return self.shared.account_id or self.shared.venue_id

  def resources(self) -> Iterable[AsyncContextManager[Any]]:
    """Enter the shared owner through the SDK lifecycle."""
    yield self.shared
