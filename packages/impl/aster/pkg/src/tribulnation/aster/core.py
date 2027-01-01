"""Aster client ownership, cached symbol metadata and the SDK request seam."""

from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from functools import cached_property
import asyncio
from typing_extensions import (
  AsyncContextManager,
  AsyncIterable,
  AsyncIterator,
  Awaitable,
  Callable,
  Hashable,
  Iterable,
  Literal,
  TypeVar,
)
from eth_utils.address import is_address, to_checksum_address
from typed_aster import Aster
from typed_aster.core.auth import Credentials, parse_wallet
from typed_aster.core.base import ChainClients, SurfaceClients
from typed_aster.core.urls import SurfaceUrls
from typed_aster.core.transport.bapi import BapiClient
from typed_aster.futures.account.schemas import FuturesAccount
from typed_aster.futures.market.exchange_info import FuturesSymbol
from typed_aster.schemas import AccountInfo
from typed_aster.futures.position.risk import PositionRisk
from typed_aster.spot.market.exchange_info import SpotSymbol
from tribulnation.sdk.core import (
  AuthError,
  ManagedResource,
  MissingData,
  OverflowPolicy,
  SDK,
  SharedReads,
  SkippingView,
  Subscription,
  exception_wrapper,
)
from tribulnation.sdk.market import Book, Trade

T = TypeVar('T')
U = TypeVar('U')
K = TypeVar('K', bound=Hashable)
Scope = Literal['spot', 'perp']
DepthSource = Literal['depth', 'fast', 'bbo']
"""Which Aster WebSocket feed backs `depth_stream`; see `market.settings.Settings`."""
wrap_exceptions = exception_wrapper()
POSITION_RISK = 'positionRisk'
"""`SharedReads` key of the all-symbol `positionRisk` answer."""
ALLOWANCE = 'remainingOpenableNotionalValue'
"""First part of the `SharedReads` key of a symbol's open-interest allowance, with the
symbol and leverage."""
NO_OPEN_INTEREST_CAP = Decimal(-1)
"""`remainingOpenableNotionalValue` when the symbol has no open-interest cap."""
ALLOWANCE_TTL = timedelta(minutes=15)
"""How long a symbol's open-interest allowance is reused, whatever the caller's `ttl`
(ADR 0069): a market-wide figure Aster answers one symbol per request (weight 50)."""
ALLOWANCE_SPACING = timedelta(seconds=30)
"""Least time between two allowance requests of one client, whatever the symbol: 30
symbols' allowances every `ALLOWANCE_TTL`, 2 requests a minute at most."""
ALLOWANCE_QUEUE = timedelta(minutes=2)
"""How long a symbol asking for a new allowance keeps its place in the queue for turns,
so one no longer polled (e.g. after a leverage change) stops holding up the others."""
MODE_TTL = timedelta(minutes=1)
"""How long the account's Multi-Assets mode is reused, whatever `ttl` a caller gives."""
AllowanceKey = tuple[str, str, int]
"""`SharedReads` key of a symbol's open-interest allowance: `ALLOWANCE`, symbol, leverage."""


@wrap_exceptions
def new_client(
  *,
  user: str | None,
  signer: str | None,
  public: bool,
  mainnet: bool,
  validate: bool,
  rest_url: str | None = None,
  ws_url: str | None = None,
  user_stream_url: str | None = None,
) -> Aster:
  """Build transports signed by the trading agent only.

  `Aster.new` also reads the main wallet's key from the environment; the SDK never
  needs it, so credentials are built here from the arguments alone.

  Args:
    user: Main wallet address (the Aster account).
    signer: Private key of the trading agent registered for `user`.
    public: Build a credential-free client.
    mainnet: Use mainnet when true, testnet when false.
    validate: Validate responses.
    rest_url: Futures REST base URL, version prefix included; overrides `mainnet`'s.
    ws_url: Futures combined market stream URL; overrides `mainnet`'s.
    user_stream_url: Futures user-data stream base URL (the listenKey is appended);
      overrides `mainnet`'s.
  """
  credentials = None
  if not public:
    if not user or not signer:
      raise AuthError('Aster requires `user` and `signer`, or `public=True`')
    if not is_address(user):
      raise AuthError('Aster `user` must be an EVM wallet address')
    credentials = Credentials(
      user=to_checksum_address(user), agent=parse_wallet(signer)
    )

  futures_urls: SurfaceUrls = {}
  if rest_url is not None:
    futures_urls['rest'] = rest_url
  if ws_url is not None:
    futures_urls['streams'] = ws_url
  if user_stream_url is not None:
    futures_urls['user_stream'] = user_stream_url

  def surface(name: Literal['futures', 'spot', 'prediction'], signed: bool):
    """Build one surface's transports for the selected network."""
    return SurfaceClients.build(
      name,
      credentials=credentials if signed else None,
      mainnet=mainnet,
      validate=validate,
      urls=futures_urls if name == 'futures' else None,
    )

  return Aster(
    futures_clients=surface('futures', True),
    spot_clients=surface('spot', True),
    prediction_clients=surface('prediction', False),
    chain_clients=ChainClients.build(credentials=None, validate=validate),
    bapi_client=BapiClient(validate=validate),
  )


@dataclass
class Turns:
  """Turns at least `every` seconds apart, for requests one client may send only so often."""

  every: float
  """Least loop-time seconds between two turns."""
  next: float = float('-inf')
  """Loop time from which the next turn may be taken."""

  def take(self, now: float) -> bool:
    """Whether a turn is free at loop time `now`, taking it if so."""
    if now >= self.next:
      self.next = now + self.every
      return True
    else:
      return False


@dataclass(frozen=True, kw_only=True)
class Shared(SDK):
  """Own one client, its symbol metadata and the account's shared streams."""

  client: Aster
  mainnet: bool
  account_id: str | None = None
  """Root SDK account key; `None` when built directly, reporting `venue_id` instead."""
  spot: dict[str, SpotSymbol] = field(default_factory=dict[str, SpotSymbol])
  perp: dict[str, FuturesSymbol] = field(default_factory=dict[str, FuturesSymbol])
  margin_assets: dict[str, str] = field(default_factory=dict[str, str])
  """Margin asset of every contract, those closed for trading included."""
  lock: asyncio.Lock = field(default_factory=asyncio.Lock)
  books: dict[tuple[Scope, str, DepthSource, int], Subscription[Book]] = field(
    default_factory=dict[tuple[Scope, str, DepthSource, int], Subscription[Book]]
  )
  """One shared upstream per exchange, symbol, depth source and levels per side."""
  trades: dict[Scope, Subscription[tuple[str, Trade]]] = field(
    default_factory=dict[Scope, Subscription[tuple[str, Trade]]]
  )
  leverage_checks: dict[str, tuple[float, bool]] = field(
    default_factory=dict[str, tuple[float, bool]]
  )
  """Per perpetual symbol, the loop time its leverage was last checked after a `-2027`
  refusal, and whether that check lowered it to the maximum (`False` also when it failed)."""
  leverage_locks: dict[str, asyncio.Lock] = field(
    default_factory=dict[str, asyncio.Lock]
  )
  """One lock per perpetual symbol, so concurrent refusals lower its leverage once."""
  reads: SharedReads = field(default_factory=SharedReads)
  """Account-wide reads shared between symbols and concurrent callers."""
  allowance_turns: Turns = field(
    default_factory=lambda: Turns(every=ALLOWANCE_SPACING.total_seconds())
  )
  """Paces the open-interest allowance requests of all symbols together."""
  allowance_queue: dict[AllowanceKey, float] = field(
    default_factory=dict[AllowanceKey, float]
  )
  """Allowances asking for a new read, with the loop time each last asked."""
  allowance_failures: dict[AllowanceKey, float] = field(
    default_factory=dict[AllowanceKey, float]
  )
  """Allowances whose last read failed, with the loop time that attempt started, so a
  failing allowance waits its turn like one answered then (`allowance_due`)."""
  invalid_leverages: set[tuple[str, int]] = field(default_factory=set[tuple[str, int]])
  """Perpetual symbols and leverages Aster refused an allowance for as invalid (`-4028`,
  above the symbol's maximum), so they are not asked again."""
  max_leverage_failures: dict[str, float] = field(default_factory=dict[str, float])
  """Per perpetual symbol, the loop time its maximum leverage, wanted for an allowance
  after a `-4028`, last failed to be read."""

  @property
  def venue_id(self) -> Literal['aster', 'aster_testnet']:
    """The network-specific venue ID."""
    return 'aster' if self.mainnet else 'aster_testnet'

  @cached_property
  def client_resource(self) -> ManagedResource[object]:
    """Own the client with the venue's entry and cleanup policies."""
    return ManagedResource(
      resource=self.client, wrap_enter=wrap_exceptions, wrap_exit=wrap_exceptions
    )

  def resources(self) -> Iterable[AsyncContextManager[object]]:
    """The client root owns every transport."""
    yield self.client_resource

  @SDK.method
  @wrap_exceptions
  async def call(self, fn: Callable[[], Awaitable[T]]) -> T:
    """Translate and retry one request or one paginator page."""
    return await fn()

  async def spot_symbols(self, *, refetch: bool = False) -> dict[str, SpotSymbol]:
    """Cache the spot symbols currently open for trading."""
    async with self.lock:
      if refetch or not self.spot:
        info = await self.call(self.client.spot.market.exchange_info)
        self.spot.clear()
        self.spot.update(
          (r['symbol'], r) for r in info['symbols'] if r['status'] == 'TRADING'
        )
    return self.spot

  async def perp_symbols(self, *, refetch: bool = False) -> dict[str, FuturesSymbol]:
    """Cache the perpetual contracts currently open for trading."""
    async with self.lock:
      if refetch or not self.perp:
        info = await self.call(self.client.futures.market.exchange_info)
        self.margin_assets.update(
          (r['symbol'], r['marginAsset']) for r in info['symbols']
        )
        self.perp.clear()
        self.perp.update(
          (r['symbol'], r)
          for r in info['symbols']
          if r['status'] == 'TRADING' and r['contractType'] == 'PERPETUAL'
        )
    return self.perp

  async def margin_asset(self, symbol: str) -> str:
    """The asset a contract's margin is in, such as `USDT` or `USD1`.

    Raises:
      MissingData: Aster does not list the contract.
    """
    if symbol not in self.margin_assets:
      await self.perp_symbols(refetch=True)
    if symbol not in self.margin_assets:
      raise MissingData(
        'Aster does not list the contract', market_id=symbol, field='marginAsset'
      )
    return self.margin_assets[symbol]

  async def contract_assets(self) -> set[str]:
    """Every asset that some contract's margin is in."""
    await self.perp_symbols()
    return set(self.margin_assets.values())

  async def multi_assets(self) -> bool:
    """Whether all margin assets back every contract together (Multi-Assets mode), rather
    than each contract its own margin asset alone."""
    mode = await self.reads.read(
      ('multi_assets',),
      lambda: self.call(self.client.futures.account.multi_assets_margin),
      ttl=MODE_TTL,
    )
    return mode['multiAssetsMargin']

  async def spot_account_info(self) -> AccountInfo:
    """Read the spot account's balances.

    Raises:
      NotImplementedError: On testnet, whose account information omits funded
        balances.
    """
    if not self.mainnet:
      raise NotImplementedError(
        'Aster testnet spot balances are not supported: account information omits them'
      )
    return await self.call(self.client.spot.account.info)

  async def futures_account(self, *, ttl: timedelta | None) -> FuturesAccount:
    """Read the join-margin futures account, which every symbol's collateral reads share.

    Its totals value every margin asset in USDT; the plain `account.info` totals count
    USDT alone, which misstates Multi-Assets accounts margined in other assets.

    Positions, leverage and collateral of every symbol come from this and `positionRisk`,
    so callers passing a `ttl` share them (ADR 0054): a burst of reads sends one request
    rather than one per symbol and caller, which Aster answered 429 on 2026-10-26 before
    banning the IP.

    Args:
      ttl: How old a shared answer may be; `None` asks afresh (see `SharedReads`).
    """
    return await self.reads.read(
      ('futures_account',),
      lambda: self.call(self.client.futures.account.info_with_join_margin),
      ttl=ttl,
    )

  async def position_risk(
    self, symbol: str, *, ttl: timedelta | None
  ) -> list[PositionRisk]:
    """A perpetual symbol's `positionRisk` rows, from one all-symbol request shared like `futures_account`.

    The all-symbol answer lists flat symbols too; one missing the symbol (e.g. a
    listing newer than it) is answered by a request for that symbol alone.

    Args:
      symbol: The perpetual symbol.
      ttl: How old a shared answer may be; `None` asks afresh (see `SharedReads`).
    """
    rows = await self.reads.read(
      POSITION_RISK,
      lambda: self.call(self.client.futures.position.risk),
      ttl=ttl,
    )
    if mine := [r for r in rows if r['symbol'] == symbol]:
      return mine
    else:
      return await self.call(lambda: self.client.futures.position.risk(symbol))

  async def open_interest_allowance(
    self, symbol: str, *, leverage: int
  ) -> Decimal | None:
    """The notional anyone may still open on `symbol` at `leverage`; `None` if uncapped or not read yet.

    Aster's `remainingOpenableNotionalValue` is public, market-wide and answered one
    symbol per request, so it is shared through `reads` for `ALLOWANCE_TTL` whatever
    the caller's `ttl`, and requests of all symbols together are spaced by
    `ALLOWANCE_SPACING`. A free turn goes to the oldest answer asked for (one never read
    first, `allowance_due`), so no symbol starves however many are polled. A symbol
    whose answer is older and that finds no turn keeps it until its turn comes; one
    never read answers `None` meanwhile (ADR 0069). A failed read raises, and its key
    is aged from that attempt, so it gets no earlier turn than one answered then.
    """
    key: AllowanceKey = (ALLOWANCE, symbol, leverage)
    now = asyncio.get_running_loop().time()
    known = self.reads.answers.get(key)
    current = known is not None and now - known[0] < ALLOWANCE_TTL.total_seconds()
    if not current:
      self.allowance_queue[key] = now
    if (
      current
      or key in self.reads.inflight
      or (self.allowance_due(key, now=now) and self.allowance_turns.take(now))
    ):
      self.allowance_queue.pop(key, None)
      try:
        return await self.reads.read(
          key, lambda: self.read_allowance(symbol, leverage=leverage), ttl=ALLOWANCE_TTL
        )
      except Exception:
        self.allowance_failures[key] = now
        raise
    elif known is not None:
      return known[1]

  def allowance_due(self, key: AllowanceKey, *, now: float) -> bool:
    """Whether `key`'s answer is the oldest of the allowances that asked within
    `ALLOWANCE_QUEUE` (never tried counts as oldest), dropping those that stopped asking."""
    for k, asked in list(self.allowance_queue.items()):
      if now - asked >= ALLOWANCE_QUEUE.total_seconds():
        del self.allowance_queue[k]

    def started(k: AllowanceKey) -> float:
      """When `k`'s last request started, answered or failed; never tried is the oldest."""
      answer = self.reads.answers.get(k)
      answered = float('-inf') if answer is None else answer[0]
      return max(answered, self.allowance_failures.get(k, float('-inf')))

    return started(key) <= min(map(started, self.allowance_queue), default=started(key))

  async def read_allowance(self, symbol: str, *, leverage: int) -> Decimal | None:
    """One `remainingOpenableNotionalValue` request; `None` when uncapped (`-1`)."""
    answer = await self.call(
      lambda: self.client.futures.market.remaining_openable_notional_value(
        symbol, leverage=leverage
      )
    )
    cap = answer['remainingOpenableNotionalValue']
    return None if cap == NO_OPEN_INTEREST_CAP else cap

  def stale_limits(self, symbol: str):
    """After a position-limit refusal on `symbol`: the next reads ask for the positions
    again, and its allowance (still answered meanwhile) at its next turn."""
    self.reads.forget(POSITION_RISK)
    for key, (_, value) in list(self.reads.answers.items()):
      if isinstance(key, tuple) and key[:2] == (ALLOWANCE, symbol):
        self.reads.answers[key] = (float('-inf'), value)
    for key in [k for k in self.allowance_failures if k[1] == symbol]:
      del self.allowance_failures[key]

  @asynccontextmanager
  async def stream(
    self,
    subscriptions: dict[K, Subscription[T]],
    key: K,
    connect: Callable[[], Awaitable[Subscription.Context[T]]],
    *,
    select: Callable[[T], U | None],
    queue_size: int,
    overflow: OverflowPolicy,
    connect_latest: Callable[[], Awaitable[Subscription.Context[T]]] | None = None,
  ) -> AsyncIterator[AsyncIterable[U]]:
    """Subscribe to one shared upstream, mapping or dropping items per subscriber.

    The upstream opens with its first subscriber and closes with its last. It opens
    with `connect_latest`, when given, while every subscriber keeps only the newest
    item (see `Subscription`). The yielded stream reports this subscriber's `skipped`.
    """
    if key not in subscriptions:
      subscriptions[key] = Subscription(connect, connect_latest)
    async with subscriptions[key].subscribe(
      queue_size=queue_size, overflow=overflow
    ) as upstream:

      async def selected() -> AsyncIterator[U]:
        """Yield this subscriber's view of each shared item."""
        async for item in upstream:
          if (value := select(item)) is not None:
            yield value

      yield SkippingView(selected(), upstream)


@dataclass(frozen=True, kw_only=True)
class Public(SDK):
  """Share one resource owner across venue, exchange, market and report objects."""

  shared: Shared

  @classmethod
  def new(
    cls,
    *,
    user: str | None = None,
    signer: str | None = None,
    public: bool = False,
    mainnet: bool = True,
    validate: bool = True,
    account_id: str | None = None,
    rest_url: str | None = None,
    ws_url: str | None = None,
    user_stream_url: str | None = None,
  ):
    """Create a surface over a new client.

    Args:
      user: Main wallet address (the Aster account).
      signer: Private key of the trading agent (API wallet) registered for `user`.
      public: Build a credential-free client for market data.
      mainnet: Use mainnet when true, testnet when false.
      validate: Validate responses against the typed client's schemas.
      account_id: Root SDK account key, the first segment of every market ID;
        defaults to the venue ID.
      rest_url: Futures REST base URL, version prefix included (e.g.
        `https://fapi.asterdex.com/fapi/v3`); overrides `mainnet`'s.
      ws_url: Futures combined market stream URL (e.g.
        `wss://fstream.asterdex.com/stream`); overrides `mainnet`'s.
      user_stream_url: Futures user-data stream base URL, the listenKey appended (e.g.
        `wss://fstream.asterdex.com/ws`); overrides `mainnet`'s.
    """
    client = new_client(
      user=user,
      signer=signer,
      public=public,
      mainnet=mainnet,
      validate=validate,
      rest_url=rest_url,
      ws_url=ws_url,
      user_stream_url=user_stream_url,
    )
    return cls(shared=Shared(client=client, mainnet=mainnet, account_id=account_id))

  @property
  def client(self) -> Aster:
    """The shared typed client."""
    return self.shared.client

  @property
  def venue_id(self) -> Literal['aster', 'aster_testnet']:
    """The network-specific venue ID."""
    return self.shared.venue_id

  @property
  def account_id(self) -> str:
    """Root SDK account key this object was opened under, else `venue_id`."""
    return self.shared.account_id or self.shared.venue_id

  def resources(self) -> Iterable[AsyncContextManager[object]]:
    """Enter the shared owner through the SDK lifecycle."""
    yield self.shared
