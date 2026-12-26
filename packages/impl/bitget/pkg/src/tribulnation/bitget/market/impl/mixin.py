"""Shared state for the Bitget market surface: instrument catalogues and live streams.

Bitget's public market data is one API whatever the account's mode, so the venue, its
four exchanges and every market are built off the same client and share one cache of
catalogues, one set of order book subscriptions and one account-mode detection.
"""

from typing_extensions import (
  Any,
  AsyncContextManager,
  AsyncIterable,
  AsyncIterator,
  Awaitable,
  Callable,
  Iterable,
  Literal,
  Mapping,
  TypeVar,
  cast,
)
from dataclasses import dataclass, field
from datetime import timedelta
from uuid import uuid4
import asyncio

from tribulnation.sdk.core import (
  SDK,
  NetworkError,
  OverflowPolicy,
  SharedReads,
  Subscription,
)
from tribulnation.sdk.market import Book, Fees
from typed_bitget import Bitget
from typed_bitget.classic.mix.market.contracts import MixContract
from typed_bitget.classic.spot.symbols import SpotSymbol
from typed_bitget.classic_streams.fill import MixFill1, SpotFill
from typed_bitget.classic_streams.orderbook import OrderBookPush
from typed_bitget.uta_streams.fill import FillUpdate
from typed_bitget.uta_streams.orderbook import OrderbookPush as UtaOrderBookPush

from tribulnation.bitget.core import SdkMixin, wrap_exceptions
from .parse import (
  MARGIN,
  PERP,
  ClassicProduct,
  MarginInstrument,
  PerpProduct,
  Product,
  classic_product,
  parse_book,
)

T = TypeVar('T')


def open_subscription(
  subscribe: Callable[
    [], Awaitable[tuple[AsyncIterable[T], Callable[[], Awaitable[Any]]]]
  ],
) -> Subscription[T]:
  """Build a fan-out `Subscription` from a subscribe callback.

  `Subscription.of` declares that callback's unsubscribe half as a bare `Awaitable`,
  which reads as an implicit `Any` under this repo's type settings. Spelling the
  callback type out here keeps that to one suppressed line rather than one per
  subscription.
  """
  return Subscription.of(subscribe)  # pyright: ignore[reportUnknownVariableType]


async def merged_books(
  pushes: AsyncIterable[OrderBookPush | UtaOrderBookPush],
) -> AsyncIterator[Book]:
  """Fold Bitget's `books` channel pushes into whole books.

  The channel pushes one full `snapshot` on subscribe (up to 500 levels a side, 200 on
  many coins and usually at most 50 on a stock token; confirmed live) and then
  `update`s carrying only the changed levels, a zero size meaning the level was removed -- `Book.update`'s exact
  contract. Each yielded book is `Book.frozen`, so a later push never mutates it;
  `depth_stream` gives each subscriber its own copy.

  Updates chain, on spot and futures alike: each one's `pseq` is the previous push's
  `seq` (confirmed live, 2026-11-16 and 2026-12-26, unbroken over every update
  observed; the futures `books` channel carries no `checksum`). A broken chain means a
  lost update, so the stream fails with `NetworkError` and subscribers reconnect from a
  fresh snapshot instead of keeping a wrong book. A push without a `pseq` is not
  checked. The first update after a snapshot may follow a push older than the snapshot,
  which already includes it: stock tokens' snapshots are often numbered later than the
  last change (confirmed live, 2026-12-26).

  An empty snapshot numbered 0 is how Bitget answers for a book the channel does not
  serve, so it is not delivered. A served book with no orders has a real number.

  Raises:
    NetworkError: An update did not follow the previous push.
  """
  book = Book()
  seq: int | None = None
  after_snapshot = False
  async for push in pushes:
    for levels in push['data']:
      if 'a' in levels:
        delta = parse_book(levels['b'], levels['a'])
      else:
        delta = parse_book(levels['bids'], levels['asks'])
      pseq = levels.get('pseq')
      if push['action'] == 'snapshot':
        book = delta
      elif pseq and (seq is None or pseq > seq or (pseq < seq and not after_snapshot)):
        arg = push['arg']
        symbol = arg['symbol'] if 'symbol' in arg else arg['instId']
        raise NetworkError(
          f'Bitget book {symbol} out of sequence: '
          f'update follows {pseq}, last seen {seq}'
        )
      else:
        book.update(delta)
      after_snapshot = push['action'] == 'snapshot'
      seq = levels['seq']
      if seq == 0 and not book.bids and not book.asks:
        continue
      yield book.frozen()


async def flatten(pushes: AsyncIterable[Mapping[str, Any]], key: str):
  """Split batched stream pushes into their individual `data` rows."""
  async for push in pushes:
    for row in push[key]:
      yield row


@wrap_exceptions
async def wrapped(stream: AsyncIterable[T]) -> AsyncIterator[T]:
  """`stream`, its errors raised as `tribulnation.sdk.core` errors.

  The subscribe call alone being wrapped is not enough: a socket that drops mid-stream
  raises from the `async for`, and subscribers expect an SDK `NetworkError` then.
  """
  async for item in stream:
    yield item


FEES_TTL = timedelta(days=365)
"""How long `fees()` reuses an answer without `refetch`: until asked again."""

SPOT_TYPES_TTL = timedelta(days=365)
"""How long `is_stock_token` reuses the catalogue for a symbol it lists."""

NEW_LISTING_TTL = timedelta(minutes=1)
"""How old a catalogue without the asked symbol may be before it is read again."""

MAX_SPOT_LEVELS = 150
"""Most levels a side Classic v2 answers for a spot book, asked of v3 too."""


@dataclass
class Cache:
  """Account key, catalogues and subscriptions shared by every market built off one
  client."""

  account_id: str | None = None
  """Root SDK account key; `None` when built directly, reporting `'bitget'` instead."""
  spot: dict[str, SpotSymbol] = field(default_factory=dict[str, SpotSymbol])
  margin: dict[str, MarginInstrument] = field(
    default_factory=dict[str, MarginInstrument]
  )
  perp: dict[PerpProduct, dict[str, MixContract]] = field(
    default_factory=dict[PerpProduct, dict[str, MixContract]]
  )
  depth: dict[str, Subscription[Book]] = field(
    default_factory=dict[str, Subscription[Book]]
  )
  classic_fills: dict[str, 'Subscription[SpotFill | MixFill1]'] = field(
    default_factory=dict[str, 'Subscription[SpotFill | MixFill1]']
  )
  uta_fills: Subscription[FillUpdate] | None = None
  reads: SharedReads = field(default_factory=SharedReads, repr=False)
  """Reads shared by every market and task of the client: fees per symbol, the
  kind of every spot symbol, `uta.account.settings`, spot balances. A gateway's
  restarting tasks then ask once, not once each."""
  spot_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)
  margin_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)
  perp_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)


@dataclass(kw_only=True, frozen=True)
class VenueMixin(SDK):
  """Everything the venue, its exchanges and its markets all need."""

  account: SdkMixin
  """Owns the client and the account-mode detection every account-scoped call keys off."""
  cache: Cache = field(default_factory=Cache)

  @property
  def client(self) -> Bitget:
    return self.account.client

  @property
  def validate(self) -> bool:
    """Whether responses are validated against the client's declared schemas."""
    return self.account.validate

  @classmethod
  def new(
    cls,
    access_key: str | None = None,
    secret_key: str | None = None,
    passphrase: str | None = None,
    *,
    uta: bool | None = None,
    public: bool = False,
    validate: bool = True,
    account_id: str | None = None,
  ):
    """Build a surface over a fresh Bitget client.

    Args:
      access_key: Bitget access key; read from `BITGET_ACCESS_KEY` when omitted.
      secret_key: Bitget secret key; read from `BITGET_SECRET_KEY` when omitted.
      passphrase: Bitget API passphrase; read from `BITGET_PASSPHRASE` when omitted.
      uta: Whether the account is in UTA mode. Auto-detected on the first
        account-scoped call when omitted; public market data never needs it.
      public: Build a credential-free client, restricted to public endpoints.
      validate: Validate responses.
      account_id: Root SDK account key, the first segment of every market ID;
        defaults to the venue ID.
    """
    client = Bitget.new(
      access_key=access_key,
      secret_key=secret_key,
      passphrase=passphrase,
      public=public,
      validate=validate,
    )
    return cls(
      account=SdkMixin(client=client, uta=uta, validate=validate),
      cache=Cache(account_id=account_id),
    )

  @property
  def venue_id(self) -> Literal['bitget']:
    """The venue ID."""
    return 'bitget'

  @property
  def account_id(self) -> str:
    """Root SDK account key this object was opened under, else `venue_id`."""
    return self.cache.account_id or self.venue_id

  def resources(self) -> Iterable[AsyncContextManager[Any]]:
    yield from super().resources()
    yield self.account

  @SDK.method
  @wrap_exceptions
  async def call(self, fn: Callable[[], Awaitable[T]]) -> T:
    """Call Bitget under the SDK exception wrapper.

    Every individual request -- and every individual *page* of a paged sweep -- goes
    through here, so retry middleware binds to the one request that failed instead of
    to the whole sweep.
    """
    return await fn()

  @wrap_exceptions
  async def is_uta(self) -> bool:
    """Whether the account is in UTA mode, detecting it on first use.

    Detection calls an authenticated endpoint, so on a credential-free client it
    raises the SDK's `AuthError` rather than answering.
    """
    return await self.account.is_uta()

  async def spot_symbols(self, *, refetch: bool = False) -> Mapping[str, SpotSymbol]:
    """Fetch every spot symbol and its rules, keyed by symbol.

    Args:
      refetch: Refresh the catalogue even when one is already cached.
    """
    if self.cache.spot and not refetch:
      return self.cache.spot
    async with self.cache.spot_lock:
      if self.cache.spot and not refetch:
        return self.cache.spot
      symbols = await self.call(
        lambda: self.client.classic.spot.symbols(validate=self.validate)
      )
      self.cache.spot = {s['symbol']: s for s in symbols}
      return self.cache.spot

  async def is_stock_token(self, symbol: str) -> bool:
    """Whether a spot symbol is a tokenized stock or fund, e.g. `RMSTRUSDT`.

    UTA v3 serves all their order books. Classic v2 refuses nearly every one (`40502`)
    and streams it as one empty snapshot. Only the v3 `SPOT` catalogue tells them apart:
    v2 has no such field, and v3 `MARGIN` rows call them `crypto`.

    The catalogue is read whole, once per client, so that opening many books at once
    stays within Bitget's rate limit, and again when it lacks `symbol`. It is read
    unvalidated, so that other fields cannot break a coin's book.
    """

    async def fetch() -> dict[str, str]:
      rows = await self.call(
        lambda: self.client.uta.market.instruments('SPOT', validate=False)
      )
      return {r['symbol']: r['symbolType'] for r in rows}

    read = self.cache.reads.read
    types = await read('spot_types', fetch, ttl=SPOT_TYPES_TTL)
    if symbol not in types:
      types = await read('spot_types', fetch, ttl=NEW_LISTING_TTL)
    return types.get(symbol) == 'stock'

  async def margin_instruments(
    self, *, refetch: bool = False
  ) -> Mapping[str, MarginInstrument]:
    """Fetch every UTA spot-margin pair and its rules, keyed by symbol.

    Read unvalidated: the typed client's `Instrument` refuses margin rows (see
    `MarginInstrument`).

    Args:
      refetch: Refresh the catalogue even when one is already cached.
    """
    if self.cache.margin and not refetch:
      return self.cache.margin
    async with self.cache.margin_lock:
      if self.cache.margin and not refetch:
        return self.cache.margin
      rows = await self.call(
        lambda: self.client.uta.market.instruments(MARGIN, validate=False)
      )
      self.cache.margin = {
        r['symbol']: cast(MarginInstrument, r)
        for r in cast(list[dict[str, Any]], rows)
        if r['category'] == MARGIN
      }
      return self.cache.margin

  async def perp_contracts(
    self, product: PerpProduct = PERP, *, refetch: bool = False
  ) -> Mapping[str, MixContract]:
    """Fetch one product line's perpetual contracts, keyed by native symbol.

    The product line can also carry dated delivery contracts (`symbolType ==
    'delivery'`); they settle on a date and pay no funding, so nothing about
    `PerpMarket` describes them and they are dropped here.

    Args:
      refetch: Refresh the catalogue even when one is already cached.
    """
    if product in self.cache.perp and not refetch:
      return self.cache.perp[product]
    async with self.cache.perp_lock:
      if product in self.cache.perp and not refetch:
        return self.cache.perp[product]
      contracts = await self.call(
        lambda: self.client.classic.mix.market.contracts(
          product, validate=self.validate
        )
      )
      self.cache.perp[product] = {
        c['symbol']: c for c in contracts if c['symbolType'] == 'perpetual'
      }
      return self.cache.perp[product]

  def depth_subscription(
    self, product: ClassicProduct, symbol: str
  ) -> Subscription[Book]:
    """Get (or open) the shared full-depth order book subscription for one symbol.

    Public channels are served by the Classic v2 socket in either account mode, except
    stock tokens' books, which only the UTA v3 one serves (see `is_stock_token`).
    """
    key = f'{product}.{symbol}'
    subscription = self.cache.depth.get(key)
    if subscription is None:

      @wrap_exceptions
      async def subscribe():
        if product == 'SPOT' and await self.is_stock_token(symbol):
          stream = await self.client.uta_streams.orderbook(
            'spot', symbol=symbol, depth='', validate=self.validate
          )
        else:
          stream = await self.client.classic_streams.orderbook(
            product, inst_id=symbol, depth='', validate=self.validate
          )
        # Fold to whole books once here, not per consumer: subscribers then buffer
        # snapshots rather than a growing backlog of deltas they'd have to replay.
        return wrapped(merged_books(stream.stream)), stream.unsubscribe

      subscription = open_subscription(subscribe)
      self.cache.depth[key] = subscription
    return subscription

  def classic_fill_subscription(
    self, product: ClassicProduct, symbol: str
  ) -> 'Subscription[SpotFill | MixFill1]':
    """Get (or open) a Classic-mode account's fill subscription for one symbol.

    Classic v2 splits its private `fill` channel by product line and symbol, so there
    is one subscription per market.
    """
    key = f'{product}.{symbol}'
    subscription = self.cache.classic_fills.get(key)
    if subscription is None:

      @wrap_exceptions
      async def subscribe():
        stream = await self.client.classic_streams.fill(
          product, inst_id=symbol, validate=self.validate
        )
        return wrapped(flatten(stream.stream, 'data')), stream.unsubscribe

      subscription = open_subscription(subscribe)
      self.cache.classic_fills[key] = subscription
    return subscription

  def uta_fill_subscription(self) -> Subscription[FillUpdate]:
    """Get (or open) a UTA-mode account's fill subscription.

    UTA v3's private `fill` channel carries every product line on one connection, so
    there is exactly one of these per client and each market filters it down.
    """
    if self.cache.uta_fills is None:

      @wrap_exceptions
      async def subscribe():
        stream = await self.client.uta_streams.fill('UTA', validate=self.validate)
        return wrapped(flatten(stream.stream, 'data')), stream.unsubscribe

      self.cache.uta_fills = open_subscription(subscribe)
    return self.cache.uta_fills


@dataclass(kw_only=True, frozen=True)
class MarketMixin(VenueMixin):
  """One market: a product line plus the symbol addressed within it."""

  symbol: str

  def require_account_surface(self):
    """Keep newly added public products out of unqualified account-data adapters."""
    if self.product not in ('SPOT', MARGIN, PERP):
      raise NotImplementedError(
        'Bitget USDC and coin futures support public market data only.'
      )

  def random_client_order_id(self) -> str:
    """A fresh 32-character client order ID, Bitget's maximum."""
    return uuid4().hex

  async def fees(self, *, refetch: bool = False) -> Fees:
    """Read this account's symbol-specific rates, in its actual account mode.

    Each endpoint returns applicable rates, not the public contract's base tier; no
    optional fee-token discount is applied here. The answer is kept for the client:
    later calls reuse it, and concurrent ones share one request, until `refetch`
    asks again.
    """
    self.require_account_surface()

    async def fetch() -> Fees:
      if await self.is_uta():
        rates = await self.call(
          lambda: self.client.uta.account.fee_rate(
            self.product,
            symbol=self.symbol,
            validate=self.validate,
          )
        )
      else:
        rates = await self.call(
          lambda: self.client.classic.common.trade_rate(
            self.symbol,
            business_type='spot' if self.product == 'SPOT' else 'mix',
            validate=self.validate,
          )
        )
      return Fees.symmetric(maker=rates['makerFeeRate'], taker=rates['takerFeeRate'])

    ttl = None if refetch else FEES_TTL
    return await self.cache.reads.read(
      ('fees', self.product, self.symbol), fetch, ttl=ttl
    )

  @property
  def product(self) -> Product:
    """The Bitget product line this market is addressed under."""
    raise NotImplementedError

  async def spot_depth(self, levels: int | None) -> Book:
    """Fetch the symbol's spot book, which its margin pair shares.

    Bitget serves up to 150 levels a side (the default), usually up to 50 on stock
    tokens, whose book comes from UTA v3 (see `is_stock_token`).
    """
    if await self.is_stock_token(self.symbol):
      # Sent explicitly: v3 answers 5 levels by default and refuses very large limits.
      limit = MAX_SPOT_LEVELS if levels is None else min(levels, MAX_SPOT_LEVELS)
      stock_book = await self.call(
        lambda: self.client.uta.market.orderbook(
          'SPOT', symbol=self.symbol, limit=limit, validate=self.validate
        )
      )
      return parse_book(stock_book['b'], stock_book['a'])
    book = await self.call(
      lambda: self.client.classic.spot.orderbook(
        self.symbol, limit=levels, validate=self.validate
      )
    )
    return parse_book(book['bids'], book['asks'])

  def subscribe_depth(
    self, *, queue_size: int = 1, overflow: OverflowPolicy = 'latest'
  ):
    """Subscribe to this market's shared order book stream."""
    product = classic_product(self.product)
    return self.depth_subscription(product, self.symbol).subscribe(
      queue_size=queue_size, overflow=overflow
    )

  def subscribe_classic_fills(
    self, *, queue_size: int = 1000, overflow: OverflowPolicy = 'fail'
  ):
    """Subscribe to this market's Classic-mode fill stream."""
    self.require_account_surface()
    if self.product == MARGIN:
      raise NotImplementedError('Bitget spot margin is UTA-only: no Classic fills.')
    return self.classic_fill_subscription(self.product, self.symbol).subscribe(
      queue_size=queue_size, overflow=overflow
    )

  def subscribe_uta_fills(
    self, *, queue_size: int = 1000, overflow: OverflowPolicy = 'fail'
  ):
    """Subscribe to the account-wide UTA-mode fill stream."""
    self.require_account_surface()
    return self.uta_fill_subscription().subscribe(
      queue_size=queue_size, overflow=overflow
    )
