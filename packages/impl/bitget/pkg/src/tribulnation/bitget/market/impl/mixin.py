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
  Sequence,
  TypeVar,
  cast,
)
from dataclasses import dataclass, field
from datetime import timedelta
from uuid import uuid4
import asyncio
import time

from tribulnation.sdk.core import (
  SDK,
  MissingData,
  NetworkError,
  OverflowPolicy,
  SharedReads,
  Subscription,
)
from tribulnation.sdk.market import Book, Fees, Settings
from typed_bitget import Bitget
from typed_bitget.core import ApiError
from typed_bitget.classic.mix.market.contracts import MixContract
from typed_bitget.classic.spot.symbols import SpotSymbol
from typed_bitget.classic_streams.fill import MixFill1, SpotFill
from typed_bitget.uta_streams.fill import FillUpdate
from typed_bitget.uta_streams.orderbook import OrderbookPush

from tribulnation.bitget.core import SdkMixin, wrap_exceptions
from .parse import (
  MARGIN,
  PERP,
  ClassicProduct,
  MarginInstrument,
  PerpProduct,
  Product,
  STREAM_TYPES,
  parse_book,
  public_category,
)

T = TypeVar('T')

Depth = Literal['1', '50', '']
"""Levels per side of Bitget's order book channels; empty for the full book."""
Row = TypeVar('Row', bound=Mapping[str, object])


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


async def merged_books(pushes: AsyncIterable[OrderbookPush]) -> AsyncIterator[Book]:
  """Fold the pushes of a v3 `books`, `books50` or `books1` channel into whole books.

  `books1` pushes only `snapshot`s, each the whole best bid and ask. The others push one on
  subscribe and then `update`s carrying only the changed levels, a zero size meaning the level was
  removed -- `Book.update`'s exact contract. Each yielded book is `Book.frozen`, so a
  later push never mutates it; `depth_stream` gives each subscriber its own copy.

  Updates chain: each one's `pseq` is the previous push's `seq`. The first one after a
  snapshot may follow an older push, which the snapshot already includes: stock tokens'
  snapshots are often numbered later than the last change. Any other break means a lost
  update, so the stream fails and subscribers reconnect from a fresh snapshot instead of
  keeping a wrong book. A `pseq` of 0 is not checked: Bitget sends it when it restarts
  its numbering. (Checked live on spot and futures, 2026-12-26.)

  Raises:
    NetworkError: An update did not follow the previous push.
  """
  book = Book()
  seq: int | None = None
  after_snapshot = False
  async for push in pushes:
    snapshot = push['action'] == 'snapshot'
    for levels in push['data']:
      delta = parse_book(levels['b'], levels['a'], time=levels['ts'])
      pseq = levels['pseq']
      if snapshot:
        book = delta
      elif pseq and (seq is None or pseq > seq or (pseq < seq and not after_snapshot)):
        raise NetworkError(
          f'Bitget book {push["arg"]["symbol"]} out of sequence: '
          f'update follows {pseq}, last seen {seq}'
        )
      else:
        book.update(delta)
      after_snapshot = snapshot
      seq = levels['seq']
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

NEW_LISTING_TTL = timedelta(minutes=1)
"""How old a fee table without the asked symbol may be before it is read again."""

CATALOGUE_TTL = timedelta(minutes=15)
"""How old a catalogue may be when listing its markets, before it is read again."""

UNLISTED_CODES = frozenset({'40034', '40309', '25100'})
"""Bitget's error codes when a catalogue is asked for a symbol it does not list: one it
does not know, one removed from `spot` or a futures line, and a pair not on `margin`."""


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
  read_at: dict[Product, float] = field(default_factory=dict[Product, float])
  """When each product's whole catalogue was last read (`time.monotonic`). One not read
  yet may still hold a few single rows."""
  depth: dict[str, Subscription[Book]] = field(
    default_factory=dict[str, Subscription[Book]]
  )
  classic_fills: dict[str, 'Subscription[SpotFill | MixFill1]'] = field(
    default_factory=dict[str, 'Subscription[SpotFill | MixFill1]']
  )
  uta_fills: Subscription[FillUpdate] | None = None
  reads: SharedReads = field(default_factory=SharedReads, repr=False)
  """Account reads shared by every market and task of the client: fees,
  `uta.account.settings`, spot balances. A gateway's restarting tasks then ask once,
  not once each."""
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

  def has_catalogue(self, product: Product, max_age: timedelta | None) -> bool:
    """Whether the product's whole catalogue is cached and no older than `max_age`."""
    read_at = self.cache.read_at.get(product)
    return read_at is not None and (
      max_age is None or time.monotonic() - read_at < max_age.total_seconds()
    )

  async def spot_symbols(
    self, *, max_age: timedelta | None = None
  ) -> Mapping[str, SpotSymbol]:
    """Fetch every spot symbol and its rules, keyed by symbol.

    Args:
      max_age: Read the catalogue again if it is older; `None` takes any age.
    """
    if self.has_catalogue('SPOT', max_age):
      return self.cache.spot
    async with self.cache.spot_lock:
      if self.has_catalogue('SPOT', max_age):
        return self.cache.spot
      symbols = await self.call(
        lambda: self.client.classic.spot.symbols(validate=self.validate)
      )
      self.cache.spot = {s['symbol']: s for s in symbols}
      if symbols:
        self.cache.read_at['SPOT'] = time.monotonic()
      return self.cache.spot

  async def spot_symbol(self, symbol: str, *, refetch: bool = False) -> SpotSymbol:
    """Fetch one spot symbol's rules; see `catalogue_row`."""
    return await self.catalogue_row(
      symbol,
      lambda: self.cache.spot,
      lambda: self.client.classic.spot.symbols(symbol, validate=self.validate),
      lock=self.cache.spot_lock,
      refetch=refetch,
    )

  async def margin_instruments(
    self, *, max_age: timedelta | None = None
  ) -> Mapping[str, MarginInstrument]:
    """Fetch every UTA spot-margin pair and its rules, keyed by symbol.

    Args:
      max_age: Read the catalogue again if it is older; `None` takes any age.
    """
    if self.has_catalogue(MARGIN, max_age):
      return self.cache.margin
    async with self.cache.margin_lock:
      if self.has_catalogue(MARGIN, max_age):
        return self.cache.margin
      rows = await self.call(self.margin_rows)
      self.cache.margin = {r['symbol']: r for r in rows}
      if rows:
        self.cache.read_at[MARGIN] = time.monotonic()
      return self.cache.margin

  async def margin_instrument(
    self, symbol: str, *, refetch: bool = False
  ) -> MarginInstrument:
    """Fetch one UTA spot-margin pair's rules; see `catalogue_row`."""
    return await self.catalogue_row(
      symbol,
      lambda: self.cache.margin,
      lambda: self.margin_rows(symbol),
      lock=self.cache.margin_lock,
      refetch=refetch,
    )

  async def margin_rows(self, symbol: str | None = None) -> list[MarginInstrument]:
    """Request the `MARGIN` rows, of one symbol or of all.

    Read unvalidated: the typed client's `Instrument` refuses margin rows (see
    `MarginInstrument`).
    """
    rows = await self.client.uta.market.instruments(
      MARGIN, symbol=symbol, validate=False
    )
    return [
      cast(MarginInstrument, r)
      for r in cast(list[dict[str, Any]], rows)
      if r['category'] == MARGIN
    ]

  async def perp_contracts(
    self, product: PerpProduct = PERP, *, max_age: timedelta | None = None
  ) -> Mapping[str, MixContract]:
    """Fetch one product line's perpetual contracts, keyed by native symbol.

    The product line can also carry dated delivery contracts (`symbolType ==
    'delivery'`); they settle on a date and pay no funding, so nothing about
    `PerpMarket` describes them and they are dropped here.

    Args:
      max_age: Read the catalogue again if it is older; `None` takes any age.
    """
    if self.has_catalogue(product, max_age):
      return self.cache.perp[product]
    async with self.cache.perp_lock:
      if self.has_catalogue(product, max_age):
        return self.cache.perp[product]
      contracts = await self.call(lambda: self.perp_rows(product))
      self.cache.perp[product] = {c['symbol']: c for c in contracts}
      if contracts:
        self.cache.read_at[product] = time.monotonic()
      return self.cache.perp[product]

  async def perp_contract(
    self, product: PerpProduct, symbol: str, *, refetch: bool = False
  ) -> MixContract:
    """Fetch one perpetual contract's rules; see `catalogue_row`."""
    return await self.catalogue_row(
      symbol,
      lambda: self.cache.perp.setdefault(product, {}),
      lambda: self.perp_rows(product, symbol),
      lock=self.cache.perp_lock,
      refetch=refetch,
    )

  async def perp_rows(
    self, product: PerpProduct, symbol: str | None = None
  ) -> list[MixContract]:
    """Request a product line's perpetual contracts, of one symbol or of all."""
    contracts = await self.client.classic.mix.market.contracts(
      product, symbol=symbol, validate=self.validate
    )
    return [c for c in contracts if c['symbolType'] == 'perpetual']

  async def catalogue_row(
    self,
    symbol: str,
    cached: Callable[[], dict[str, Row]],
    fetch: Callable[[], Awaitable[Sequence[Row]]],
    *,
    lock: asyncio.Lock,
    refetch: bool,
  ) -> Row:
    """One symbol's catalogue row: the cached one, else read alone and then cached.

    A whole catalogue is up to 1.9 MB, and parsing it holds up everything else on the
    event loop, so refreshing one market must not read it.

    Args:
      cached: The product's cached rows; called again after waiting, since reading the
        whole catalogue replaces them.
      fetch: Request the symbol's row.
      lock: The product's lock, shared with the read of its whole catalogue.
      refetch: Read the row again even when it is cached.

    Raises:
      KeyError: Bitget does not list the symbol.
    """

    async def listed() -> Sequence[Row]:
      """`fetch`, empty for an unlisted symbol: an answer, which `call` must not retry."""
      try:
        return await fetch()
      except ApiError as e:
        if e.args[0] not in UNLISTED_CODES:
          raise
        return []

    if symbol in cached() and not refetch:
      return cached()[symbol]
    async with lock:
      if symbol in cached() and not refetch:
        return cached()[symbol]
      for row in await self.call(listed):
        if row['symbol'] == symbol:  # `btcusdt` is answered with `BTCUSDT`.
          cached()[symbol] = row
          return row
      cached().pop(symbol, None)
      raise KeyError(symbol)

  def depth_subscription(
    self, category: ClassicProduct, symbol: str, *, depth: Depth
  ) -> Subscription[Book]:
    """Get (or open) the shared order book subscription for one symbol and channel."""
    key = f'{category}.{depth}.{symbol}'
    subscription = self.cache.depth.get(key)
    if subscription is None:

      @wrap_exceptions
      async def subscribe():
        stream = await self.client.uta_streams.orderbook(
          STREAM_TYPES[category], symbol=symbol, depth=depth, validate=self.validate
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

  async def market_uta(self) -> bool:
    """Whether the account is in UTA mode, for a read or order on this market.

    Raises:
      NotImplementedError: A USDC-margined perpetual on a Classic account.
    """
    uta = await self.is_uta()
    if not uta and self.product == 'USDC-FUTURES':
      raise NotImplementedError(
        'Bitget USDC futures accounts are implemented for Unified Trading Accounts only.'
      )
    return uta

  def random_client_order_id(self) -> str:
    """A fresh 32-character client order ID, Bitget's maximum."""
    return uuid4().hex

  async def fees(self, *, refetch: bool = False) -> Fees:
    """Read this account's symbol-specific rates, in its actual account mode.

    Each endpoint returns applicable rates, not the public contract's base tier; no
    optional fee-token discount is applied here. The answer is kept for the client:
    later calls reuse it, and concurrent ones share one request, until `refetch`
    asks again. A UTA reads its whole product line at once, since Bitget allows 3 fee
    reads a second per account, fewer than an engine's markets ask for when it starts.
    A symbol missing from it, listed since, has it read again, at most once a minute.

    Raises:
      MissingData: Bitget lists no UTA rate for the symbol.
    """
    ttl = timedelta(0) if refetch else FEES_TTL
    if await self.market_uta():

      async def fee_table(ttl: timedelta):
        rows = await self.cache.reads.read(
          ('fees', self.product),
          lambda: self.call(
            lambda: self.client.uta.account.all_fee_rates(
              self.product, validate=self.validate
            )
          ),
          ttl=ttl,
        )
        return {row['symbol']: row for row in rows}

      table = await fee_table(ttl)
      if self.symbol not in table:
        table = await fee_table(NEW_LISTING_TTL)
      if self.symbol not in table:
        raise MissingData(
          f'Bitget lists no {self.product} fee rate for {self.symbol}',
          market_id=self.symbol,
          field='makerFeeRate',
        )
      rates = table[self.symbol]
    else:
      rates = await self.cache.reads.read(
        ('fees', self.product, self.symbol),
        lambda: self.call(
          lambda: self.client.classic.common.trade_rate(
            self.symbol,
            business_type='spot' if self.product == 'SPOT' else 'mix',
            validate=self.validate,
          )
        ),
        ttl=ttl,
      )
    return Fees.symmetric(maker=rates['makerFeeRate'], taker=rates['takerFeeRate'])

  @property
  def product(self) -> Product:
    """The Bitget product line this market is addressed under."""
    raise NotImplementedError

  @SDK.method
  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    """Fetch the market order book: 150 levels a side when `levels` is omitted, and at
    most 1000. Bitget may hold fewer."""
    limit = 150 if levels is None else min(levels, 1000)
    book = await self.call(
      lambda: self.client.uta.market.orderbook(
        public_category(self.product),
        symbol=self.symbol,
        limit=limit,
        validate=self.validate,
      )
    )
    return parse_book(book['b'], book['a'], time=book['ts'])

  def subscribe_depth(
    self, *, depth: Depth, queue_size: int = 1, overflow: OverflowPolicy = 'latest'
  ):
    """Subscribe to this market's shared order book stream of one channel."""
    category = public_category(self.product)
    return self.depth_subscription(category, self.symbol, depth=depth).subscribe(
      queue_size=queue_size, overflow=overflow
    )

  def subscribe_classic_fills(
    self, *, queue_size: int = 1000, overflow: OverflowPolicy = 'fail'
  ):
    """Subscribe to this market's Classic-mode fill stream."""
    if self.product == MARGIN:
      raise NotImplementedError('Bitget spot margin is UTA-only: no Classic fills.')
    return self.classic_fill_subscription(self.product, self.symbol).subscribe(
      queue_size=queue_size, overflow=overflow
    )

  def subscribe_uta_fills(
    self, *, queue_size: int = 1000, overflow: OverflowPolicy = 'fail'
  ):
    """Subscribe to the account-wide UTA-mode fill stream."""
    return self.uta_fill_subscription().subscribe(
      queue_size=queue_size, overflow=overflow
    )
