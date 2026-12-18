from typing_extensions import (
  Any,
  AsyncContextManager,
  AsyncIterable,
  AsyncIterator,
  ClassVar,
  Literal,
  Sequence,
)
from abc import abstractmethod
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
import asyncio
import inspect
import logging

from tribulnation.sdk.core import (
  SDK,
  NotSupported,
  OrderNotFound,
  PaginatedResponse,
  OverflowPolicy,
)
from tribulnation.sdk.impl.accounts import VenueId
from .types import (
  Book,
  CancelAfter,
  Candle,
  CandleInterval,
  PerpCollateral,
  SpotBalances,
  SpotCollateralIds,
  Hold,
  FundingRate,
  NextFunding,
  FundingPayment,
  InterestPayment,
  Order,
  OrderResponse,
  OrderState,
  Position,
  PerpPosition,
  RemainingPositionLimit,
  Trade,
  Rules,
  SpotRules,
  Fees,
)
from .settings import Settings

log = logging.getLogger(__name__)

MarketKind = Literal['spot', 'margin', 'perp']
"""What a market or exchange trades (ADR 0073): `'spot'` its cash balances, `'margin'`
a spot pair on borrowed money (a `MarginMarket` that is not a perpetual), `'perp'` a
perpetual. Narrow the static type with `is_spot`/`is_margin`/`is_perp`."""
POSITION_LIMIT_TTL = timedelta(seconds=30)
"""`remaining_position_limit`'s default `ttl` (ADR 0069): position limits move slowly and
are polled for every market of an account, so its reads share by default."""


def open_trades_stream(
  market: 'Market',
  *,
  queue_size: int,
  overflow: OverflowPolicy,
  settings: Settings,
) -> AsyncContextManager[AsyncIterable[Trade]]:
  """Call `market.trades_stream`, passing `settings` only when there are any.

  Venue packages released before `trades_stream` took `settings` have no such
  parameter; leaving it out when empty keeps them working with this core until a caller
  actually asks for a venue option.
  """
  if not settings:
    return market.trades_stream(queue_size=queue_size, overflow=overflow)
  return market.trades_stream(
    queue_size=queue_size, overflow=overflow, settings=settings
  )


def check_confirm(market: 'Market', confirm: timedelta | None):
  """Raise `NotImplementedError` if `confirm` is set and `market` cannot confirm orders."""
  if confirm is not None and not market.confirms_orders():
    raise NotImplementedError(
      f'Order confirmation is not supported: {market.id} cannot read finished orders'
    )


async def place_on(
  market: 'Market', order: Order, *, settings: Settings, confirm: timedelta | None
) -> OrderResponse:
  """Call `market.place_order`, passing `confirm` only when set.

  Venues that cannot confirm orders have no `confirm` parameter; asking them to confirm
  raises `NotImplementedError` before anything is placed.
  """
  check_confirm(market, confirm)
  if confirm is None:
    return await market.place_order(order, settings=settings)
  else:
    confirming: Any = market.place_order
    return await confirming(order, settings=settings, confirm=confirm)


async def place_many_on(
  market: 'Market',
  orders: Sequence[Order],
  *,
  settings: Settings,
  confirm: timedelta | None,
) -> Sequence[OrderResponse | Exception]:
  """Call `market.place_orders`, passing `confirm` only when set, as `place_on` does."""
  check_confirm(market, confirm)
  if confirm is None:
    return await market.place_orders(orders, settings=settings)
  else:
    return await market.place_orders(orders, settings=settings, confirm=confirm)


class Market(SDK):
  """An abstract market interface: books, trades, orders, rules and fees.

  Account balances depend on what the market trades: see `SpotMarket` and
  `MarginMarket`. `delta()` and `hold()` answer the same two questions of either kind.

  Read staleness (ADR 0054): reads of changing account and snapshot data (balances,
  positions, collateral, leverage, available notional, tickers, perpetual stats and
  next funding) take `ttl: timedelta | None`, how old an answer the caller accepts.

  - `None` (the default) asks afresh: the answer comes from a request started after
    the call. Nothing stored is reused and no request already in flight is joined,
    since it may predate e.g. a fill the caller just saw.
  - A `timedelta`, `timedelta(0)` included, shares: an answer whose request started
    less than `ttl` ago is reused, else a request in flight is joined, else one starts.
    Where the venue answers many markets of one account with one account-wide request,
    a burst of readers sends one request; this is what keeps a gateway serving many
    tasks under the venue's rate limits.

  An answer is at most `ttl` plus its request's latency old. Venues without shared
  reads accept `ttl` and ignore it: every read asks the venue.

  `MarginMarket.remaining_position_limit` is the one read sharing by default: its `ttl`
  defaults to `POSITION_LIMIT_TTL` (ADR 0069).
  """

  @property
  def kind(self) -> MarketKind:
    """`'spot'`, `'margin'` or `'perp'`. It does not narrow the static type;
    `is_spot`/`is_margin`/`is_perp` do.

    Raises `NotImplementedError` on a market that is neither a `SpotMarket` nor a
    `MarginMarket` yet.
    """
    raise NotImplementedError(f'Market kind is not implemented: {self.id}')

  CANDLE_INTERVALS: ClassVar[frozenset[CandleInterval]] = frozenset()
  """Candle widths this market serves. Check it before calling `candles`; an interval
  outside it raises `ValueError` without a request being made."""

  @property
  def market_id(self) -> str:
    """Venue-native market ID, the last segment of `id`."""
    ...

  @property
  def exchange_id(self) -> str:
    """Exchange (product family) ID within the venue, e.g. `'spot'` or `'perp'`."""
    ...

  @property
  @abstractmethod
  def venue_id(self) -> VenueId:
    """The venue this object trades on, e.g. `'hyperliquid'` or `'dydx_testnet'`;
    never an account key."""

  @property
  @abstractmethod
  def account_id(self) -> str:
    """Key of the account this object was opened under: `'hl'` for
    `MarketSDK({'hl': accounts.Hyperliquid(...)})`. Objects built directly, outside a
    root SDK, default to their `venue_id`."""

  @property
  def id(self) -> str:
    """Full market ID, `<account_id>:<exchange_id>:<market_id>`, accepted by
    `TradingMarkets.market` on the root SDK that opened this market."""
    return f'{self.account_id}:{self.exchange_id}:{self.market_id}'

  @SDK.method
  @abstractmethod
  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    """Fetch the market order book.

    - `levels`: at most this many levels per side; venues serve fewer when they
      publish fewer, and a value above a venue's maximum is served at that maximum,
      never refused. `None` returns the full book.
    - `settings`: venue-specific options keyed by venue name; each venue reads only
      its own key and ignores the rest.
    """

  @SDK.method
  @abstractmethod
  def depth_stream(
    self,
    *,
    levels: int | None = None,
    queue_size: int = 1,
    overflow: OverflowPolicy = 'latest',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Book]]:
    """Subscribe to the market order book.

    Venues fan out a shared upstream to each subscriber through a bounded queue:

    - `levels`: at most this many levels per side; venues serve fewer when they
      publish fewer, and a value above a venue's maximum is served at that maximum,
      never refused. `None` streams the full book. It trims whatever the feed
      delivers and never selects the feed, beyond a venue subscribing at the
      smallest fixed depth that covers it.
    - `queue_size`: how many books to buffer for this subscriber.
    - `overflow`: what to do when the buffer is full. The default `'latest'`
      keeps only the newest book (a slow consumer skips stale books); pass
      `overflow='fail'` with a larger `queue_size` to capture every book
      instead (e.g. to record a full depth history). With the defaults, venues
      whose feed pushes full snapshots also drop stale frames before decoding
      them; `tribulnation.sdk.core.skipped(stream)` reads how many books this
      subscriber never saw (None where a venue does not count them).
    - `settings`: venue-specific options keyed by venue name, e.g.
      `{'hyperliquid': {'depth_source': 'bbo'}}` to choose a venue's depth feed.
      Each venue reads only its own key and ignores the rest. Different feeds are
      different streams and need not agree tick-for-tick.
    """

  @SDK.method
  @abstractmethod
  async def rules(self, *, refetch: bool = False) -> Rules:
    """Fetch market specifications and standard rates, without account-fee reads.

    - `refetch`: if `True`, fetch the rules even if they are already cached.
    """

  @SDK.method
  async def fees(self, *, refetch: bool = False) -> Fees:
    """Fetch combined account rates for maker/taker buys and sells.

    Includes applicable side and market adjustments, but excludes optional
    fee-payment discounts. Never falls back to standard or partial base rates.
    Unsupported implementations raise `NotImplementedError`. Authentication
    failures and missing account rates propagate instead of returning zero.
    """
    raise NotImplementedError(f'Account trading fees are not implemented: {self.id}')

  @SDK.method
  async def delta(self, *, ttl: timedelta | None = None) -> Decimal:
    """Fetch your exposure to the base asset, in base units.

    Signed: what you own or are long is positive. `SpotMarket` answers its total base
    balance, `MarginMarket` its position size.

    It is the account's exposure to the asset, which several markets can share: every
    spot pair of one base reads the same balance, and on a unified account every
    margin pair of one base reads the same pool holding. Sum deltas once per account
    and asset, not once per market.

    Markets of venues not yet migrated to `SpotMarket`/`MarginMarket` raise
    `NotImplementedError`. Not abstract, so venue packages released before it keep
    instantiating (ADR 0058).

    Args:
      ttl: How old a shared answer may be; `None` asks afresh. See `Market`.
    """
    raise NotImplementedError(f'Delta is not implemented: {self.id}')

  @SDK.method
  async def hold(
    self, *, qty: Decimal, price: Decimal, ttl: timedelta | None = None
  ) -> Hold:
    """What an order of signed `qty` at `price` holds while it rests.

    An amount of one collateral, in that collateral's units, on an ID resolved by
    `TradingMarkets.collateral`. Fees are not included. See `SpotMarket.hold` and
    `MarginMarket.hold` for what each kind holds.

    Markets of venues not yet migrated to `SpotMarket`/`MarginMarket` raise
    `NotImplementedError`, as with `delta`.

    Args:
      qty: Signed order size in base units: positive buys, negative sells.
      price: Order price, in quote units per base unit.
      ttl: How old the shared answers it reads may be; `None` asks afresh. See
        `Market`.
    """
    raise NotImplementedError(f'Order holds are not implemented: {self.id}')

  @SDK.method
  async def query_order(self, id: str) -> OrderState | None:
    """Fetch the state of the order with the given ID."""
    open_orders = await self.open_orders()
    for order in open_orders:
      if order.id == id:
        return order

  def check_interval(self, interval: CandleInterval):
    """Raise `ValueError` unless `interval` is one of `CANDLE_INTERVALS`."""
    if interval not in self.CANDLE_INTERVALS:
      served = ', '.join(sorted(self.CANDLE_INTERVALS)) or 'none'
      raise ValueError(
        f'{interval!r} candles are not served by this market [{self.id}]; '
        f'CANDLE_INTERVALS: {served}.'
      )

  def check_candles(self, interval: CandleInterval, start: datetime, end: datetime):
    """Validate an interval and its explicit, timezone-aware candle bounds."""
    self.check_interval(interval)
    if start.utcoffset() is None or end.utcoffset() is None:
      raise ValueError('Candle bounds must be timezone-aware')
    if end < start:
      raise ValueError('Candle end must not precede start')

  @SDK.method
  @abstractmethod
  def candles(
    self,
    interval: CandleInterval,
    start: datetime,
    end: datetime,
  ) -> PaginatedResponse[Candle]:
    """Fetch the market's historical trade candles.

    Each opening timestamp appears at most once. Ordering within and across pages
    follows the venue; page sizes are not fixed. Empty intervals are not filled in.

    Args:
      interval: Candle width. Must be one of `CANDLE_INTERVALS`, else `ValueError`.
      start: Inclusive lower bound on opening time, as a timezone-aware datetime.
      end: Exclusive upper bound on opening time, as a timezone-aware datetime.
        A returned candle can still be forming. Equal bounds produce no candles.
    """

  @SDK.method
  @abstractmethod
  async def open_orders(self) -> Sequence[OrderState]:
    """Fetch your currently open orders."""

  @SDK.method
  @abstractmethod
  def trades_history(self, start: datetime, end: datetime) -> PaginatedResponse[Trade]:
    """Fetch your trades history."""

  @SDK.method
  @abstractmethod
  def trades_stream(
    self,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Trade]]:
    """Subscribe to your real-time trades.

    Venues fan out a shared upstream to each subscriber through a bounded queue:

    - `queue_size`: how many trades to buffer for this subscriber.
    - `overflow`: what to do when the buffer is full. The default `'fail'` fails
      the subscriber with a `NetworkError` (so the caller can reconnect) rather
      than dropping trades silently; `'latest'` keeps only the newest instead.
    - `settings`: venue-specific options keyed by venue name, e.g.
      `{'dydx': {'trades_source': 'fastest'}}` to choose a venue's fill source.
      Each venue reads only its own key and ignores the rest.
    """

  def random_client_order_id(self) -> str | None:
    """Generate a fresh client order ID in the form this market's `place_order` sends.

    Returns `None` where the market ignores client order IDs, so the result can go
    into `Order['client_order_id']` unchecked.
    """
    return None

  CONFIRM_FIRST_POLL: ClassVar[timedelta] = timedelta(milliseconds=50)
  """How long `confirm_order` waits before its first read of the order."""
  CONFIRM_MAX_POLL: ClassVar[timedelta] = timedelta(milliseconds=500)
  """The longest wait between two reads; the wait doubles up to it. Venues with tight
  request limits raise it."""

  @SDK.method
  @abstractmethod
  async def place_order(
    self, order: Order, *, settings: Settings = {}
  ) -> OrderResponse:
    """Place an order in the market.

    ``order["qty"]`` is signed in base units: positive buys and negative sells.
    ``order["price"]`` is always required by the SDK order shape.

    Order type semantics:

    - ``"LIMIT"`` places a normal limit order at ``price``. It may rest on the
      book unless venue settings request a different time-in-force.
    - ``"POST_ONLY"`` places a maker-only limit order at ``price``. The venue
      should reject or cancel it rather than taking liquidity.
    - ``"MARKET"`` is immediate and price-protected: it never rests, and never
      fills worse than ``price``, the worst acceptable price (for buys, the most
      to pay; for sells, the least to accept). It may fill partly or not at all;
      what did not fill is cancelled. Venues send their own IOC limit at
      ``price``, or a native market order the venue bounds by a sent price, and
      refuse settings that would make it rest. Lighter's native market order
      bounds the average fill price: no worse than ``price`` on average, though
      one fill may be. To put ``price`` on the tick grid without loosening it,
      round a buy down (`trunc_price`) and a sell up (`ceil_price`).

    ``order["client_order_id"]`` is optional, and ``None`` means the same as
    leaving it out. Venues with native client order IDs send it unchanged, so a
    value breaking the venue's format or uniqueness rules raises the venue's
    error, and report it back on the order's fills as ``Trade.client_order_id``;
    ``random_client_order_id()`` generates a valid one. Venues without them ignore it:
    it identifies the order without changing how it executes.

    Venue-specific ``settings`` may refine time-in-force, reduce-only, expiry,
    or other execution flags. If a venue cannot support the requested semantics,
    it should raise an API/validation error rather than silently placing a
    materially different order.

    Markets that confirm orders (`confirms_orders`) add a keyword
    ``confirm: timedelta | None = None``. Set, the call waits up to that long after
    placement for the order to be final (no longer active on the venue) and returns
    ``filled_qty`` as its total unsigned fill. Not final in time, ``filled_qty`` is
    ``None``: the order was placed and its fill is unknown. With ``MARKET``, one call
    therefore places the order and answers its definitive fill, or ``None``. Meant
    for immediate orders (IOC or ``MARKET``); a resting order waits out ``confirm``.
    Venues implement it with `confirm_order`; every venue that trades confirms. The
    ID-addressed shortcuts take ``confirm`` for any market and raise
    `NotImplementedError` before placing where it cannot confirm.

    Raises:
      OrderRejected: The venue definitively refused the order: nothing rests and
        nothing filled, so it is safe to treat as dead (e.g. an IOC that could not
        match). Venues raise it only where their answer makes that certain.
      ApiError: Any other venue error. Unlike `OrderRejected`, it may be ambiguous
        (e.g. a 5xx): the order may have been placed.
      NetworkError: The venue could not be reached or the request timed out; the
        order may have been placed.
    """

  def placement_final(
    self, order: Order, response: OrderResponse, *, settings: Settings
  ) -> bool:
    """Whether `response`, with its `filled_qty` set, already proves `order` final.

    `confirm_order` then returns that fill without another request. Venues override
    it where an immediate order's placement response is issued after matching and
    reports the order done; it must be false where the order could still rest or
    fill. The default `False` confirms by polling.

    Args:
      order: The order as placed.
      response: Its placement response.
      settings: The settings it was placed with, e.g. its time-in-force.
    """
    return False

  def confirms_orders(self) -> bool:
    """Whether this market's `place_order` takes ``confirm``.

    It must take the parameter and override `query_order`: the default, a scan of
    `open_orders`, cannot see finished orders.
    """
    cls = type(self)
    return (
      cls.query_order is not Market.query_order
      and 'confirm' in inspect.signature(cls.place_order).parameters
    )

  async def final_fill(self, order: Order, response: OrderResponse) -> Decimal | None:
    """One read of a placed order: its total unsigned fill once final, else `None`.

    The default reads `query_order`; `None` (an order the venue does not know yet)
    and an active state are not final.
    """
    state = await self.query_order(response.id)
    if state is not None and not state.active:
      return abs(state.filled_qty)

  async def confirm_order(
    self,
    order: Order,
    response: OrderResponse,
    *,
    settings: Settings,
    timeout: timedelta | None,
  ) -> OrderResponse:
    """Wait up to `timeout` for a placed order to be final; what venues' `place_order` returns.

    `None` returns `response` as is. A response `placement_final` declares final
    answers at once. Otherwise `final_fill` is polled, first after
    `CONFIRM_FIRST_POLL`, the wait doubling up to `CONFIRM_MAX_POLL`; a failed read is
    retried. Each read gets at least `CONFIRM_MAX_POLL`, so the last may end that much
    past the deadline. Not final by the deadline, `filled_qty` is `None`.

    Args:
      order: The order as placed.
      response: The venue's placement response.
      settings: The settings the order was placed with.
      timeout: How long to wait, from the placement response.
    """
    if timeout is None or (
      response.filled_qty is not None
      and self.placement_final(order, response, settings=settings)
    ):
      return response
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout.total_seconds()
    delay = self.CONFIRM_FIRST_POLL.total_seconds()
    cap = self.CONFIRM_MAX_POLL.total_seconds()
    while True:
      await asyncio.sleep(max(0.0, min(delay, deadline - loop.time())))
      try:
        fill = await asyncio.wait_for(
          self.final_fill(order, response), max(deadline - loop.time(), cap)
        )
      except Exception as e:
        fill = None
        if loop.time() >= deadline:
          log.warning('Order %s: confirmation read failed: %r', response.id, e)
      if fill is not None or loop.time() >= deadline:
        return replace(response, filled_qty=fill)
      delay = min(delay * 2, cap)

  async def confirm_orders(
    self,
    orders: Sequence[Order],
    results: Sequence[OrderResponse | Exception],
    *,
    settings: Settings,
    timeout: timedelta | None,
  ) -> Sequence[OrderResponse | Exception]:
    """`confirm_order` each placed order of a bulk placement, concurrently.

    Args:
      orders: The orders as placed.
      results: One placement response or error per order, in order.
      settings: The settings the orders were placed with.
      timeout: How long to wait for each order; `None` returns `results` as is.
    """
    if timeout is None:
      return results

    async def one(
      order: Order, result: OrderResponse | Exception
    ) -> OrderResponse | Exception:
      if isinstance(result, Exception):
        return result
      else:
        return await self.confirm_order(
          order, result, settings=settings, timeout=timeout
        )

    return await asyncio.gather(
      *[one(order, result) for order, result in zip(orders, results, strict=True)]
    )

  @SDK.method
  async def place_orders(
    self,
    orders: Sequence[Order],
    *,
    settings: Settings = {},
    confirm: timedelta | None = None,
  ) -> Sequence[OrderResponse | Exception]:
    """Place several orders, each as `place_order` does: one result per order, the response or its error.

    The default places them in parallel; venues with a bulk placement may override it,
    confirming with `confirm_orders`. ``confirm`` on a market that cannot confirm
    raises `NotImplementedError` before anything is placed.
    """
    check_confirm(self, confirm)

    async def one(order: Order) -> OrderResponse | Exception:
      try:
        return await place_on(self, order, settings=settings, confirm=confirm)
      except Exception as e:
        return e

    return await asyncio.gather(*[one(order) for order in orders])

  @SDK.method
  @abstractmethod
  async def cancel_order(self, id: str, *, settings: Settings = {}) -> Any:
    """Cancel an order in the market.

    Raises:
      OrderNotFound: The venue says the order doesn't exist (filled, cancelled or
        never rested). Venues that can't tell return instead.
    """

  @SDK.method
  async def cancel_orders(self, ids: Sequence[str], *, settings: Settings = {}) -> Any:
    """Cancel multiple orders in the market."""
    return await asyncio.gather(
      *[self.cancel_order(id, settings=settings) for id in ids]
    )

  @SDK.method
  async def replace_order(
    self, id: str, order: Order, *, settings: Settings = {}
  ) -> OrderResponse:
    """Replace resting order `id` with `order`; returns the order now resting, whose ID may differ.

    ``order["qty"]`` is the size to rest from now on, regardless of what `id`
    filled. The default cancels `id`, then places `order`, so the order loses its
    queue priority; venues with a native modify or replace override it.

    Raises:
      OrderRejected: The venue refused `order`; `id` is gone.
      ApiError: Any other venue error; `id` may still rest, and `order` may rest.
      NetworkError: The venue could not be reached; either order may rest.
    """
    try:
      await self.cancel_order(id, settings=settings)
    except OrderNotFound:
      pass
    return await self.place_order(order, settings=settings)

  @SDK.method
  async def replace_orders(
    self, orders: Sequence[tuple[str, Order]], *, settings: Settings = {}
  ) -> Sequence[OrderResponse | Exception]:
    """Replace several resting orders, each as `replace_order` does: one result per `(id, order)`, the response or its error.

    The default replaces them in parallel; venues with a bulk modify override it.
    """

    async def one(id: str, order: Order) -> OrderResponse | Exception:
      try:
        return await self.replace_order(id, order, settings=settings)
      except Exception as e:
        return e

    return await asyncio.gather(*[one(id, order) for id, order in orders])

  @SDK.method
  async def cancel_open_orders(self, *, settings: Settings = {}) -> Any:
    """Cancel all open orders in the market."""
    open_orders = await self.open_orders()
    return await self.cancel_orders(
      [order.id for order in open_orders], settings=settings
    )

  @SDK.method
  async def cancel_all_after(self, after: timedelta) -> CancelAfter:
    """Set the venue's cancel-all timer (dead man's switch) to fire `after` from now; `timedelta(0)` disarms it.

    Unless called again before the deadline, the venue cancels the open orders the
    timer covers when it fires, so orders outlive a dead process by at most `after`.
    Each call replaces the deadline. Where the timer is account-wide (`scope ==
    'account'`), arming it through any market of the account sets the one timer, and it
    cancels every order of the account, other markets' included.

    Venues without a timer raise `NotSupported`; the default does. Not abstract, so
    venue packages released before it keep instantiating (ADR 0058).

    Args:
      after: Time from now to the deadline, within the venue's bounds
        (`CancelAfter.min_after`, `CancelAfter.max_after`); `timedelta(0)` disarms.

    Raises:
      NotSupported: The venue has no cancel-all timer for this market.
      BadRequest: `after` is negative or outside the venue's bounds.
    """
    raise NotSupported(f'Cancel-all timer is not supported: {self.id}')


class SpotMarket(Market):
  """An abstract spot market: it trades its base asset against its quote asset."""

  @property
  def kind(self) -> Literal['spot']:
    """Always `'spot'`."""
    return 'spot'

  @SDK.method
  @abstractmethod
  async def rules(self, *, refetch: bool = False) -> SpotRules:
    """Fetch market specifications and standard rates, with the pair's asset IDs.

    - `refetch`: if `True`, fetch the rules even if they are already cached.
    """

  @SDK.method
  @abstractmethod
  async def balances(self, *, ttl: timedelta | None = None) -> SpotBalances:
    """Fetch your base and quote balances.

    Each `Balance.free` excludes what open orders hold: the base a sell can spend
    and the quote a buy can spend.

    Args:
      ttl: How old a shared answer may be; `None` asks afresh. See `Market`.
    """

  @SDK.method
  async def collateral_ids(self) -> SpotCollateralIds:
    """The collateral IDs this market's orders reserve on: a buy on `quote`, a sell
    on `base`.

    Each is `<account_id>:<exchange_id>:<asset>`, with the asset IDs of `rules()`,
    and resolves through `TradingMarkets.collateral`. On unified accounts a margin
    market's `collateral_id()` can equal one of them: they are the same money.
    """
    rules = await self.rules()
    prefix = f'{self.account_id}:{self.exchange_id}'
    return SpotCollateralIds(
      base=f'{prefix}:{rules.base}', quote=f'{prefix}:{rules.quote}'
    )

  @SDK.method
  async def delta(self, *, ttl: timedelta | None = None) -> Decimal:
    """Fetch your exposure to the base asset, in base units.

    The total base balance, `balances().base.total`: what open orders hold included,
    since a resting sell still owns its base until it fills.

    Args:
      ttl: How old a shared answer may be; `None` asks afresh. See `Market`.
    """
    return (await self.balances(ttl=ttl)).base.total

  @SDK.method
  async def hold(
    self, *, qty: Decimal, price: Decimal, ttl: timedelta | None = None
  ) -> Hold:
    """What an order of signed `qty` at `price` holds while it rests.

    A buy holds `qty * price` of the quote collateral, a sell `|qty|` of the base
    collateral, on the IDs of `collateral_ids()`. Fees are not included.

    Args:
      qty: Signed order size in base units: positive buys, negative sells.
      price: Order price, in quote units per base unit.
      ttl: Accepted for symmetry with `MarginMarket.hold`; a spot hold reads no
        account state.
    """
    ids = await self.collateral_ids()
    if qty > 0:
      return Hold(collateral_id=ids.quote, amount=qty * price)
    else:
      return Hold(collateral_id=ids.base, amount=abs(qty))


class MarginMarket(Market):
  """An abstract market traded on margin: positions backed by a collateral pool.

  A spot pair traded on borrowed money (kind `'margin'`, ADR 0073) is one; perpetuals
  (`PerpMarket`, kind `'perp'`) are too, and options can be later.
  """

  @property
  def kind(self) -> Literal['margin', 'perp']:
    """`'margin'`; `PerpMarket` answers `'perp'`."""
    return 'margin'

  @SDK.method
  @abstractmethod
  async def position(self, *, ttl: timedelta | None = None) -> Position:
    """Fetch your open position in the market.

    Args:
      ttl: How old a shared answer may be; `None` asks afresh. See `Market`.
    """

  @SDK.method
  @abstractmethod
  async def collateral(self, *, ttl: timedelta | None = None) -> PerpCollateral:
    """Fetch the margin bucket backing this market, mode-aware: the cross pool, or
    an isolated position's own bucket.

    This is about liquidation distance. What funds new orders is `collateral_id()`.

    Args:
      ttl: How old a shared answer may be; `None` asks afresh. See `Market`.
    """

  @SDK.method
  async def collateral_id(self) -> str:
    """The collateral ID of the money that funds new orders on this market.

    A margin pool is `<account_id>:<exchange_id>`. On a unified account it is the
    collateral token's spot ID, `<account_id>:<spot exchange>:<asset>`, the same ID
    the spot markets quoted in it return. Isolated positions still return the pool
    new margin is drawn from. Resolve it with `TradingMarkets.collateral`. Cached after
    the first call where it needs a request.

    Unsupported implementations raise `NotImplementedError`: a default pool would be
    wrong on a unified venue.
    """
    raise NotImplementedError(f'Collateral ID is not implemented: {self.id}')

  @SDK.method
  async def leverage(self, *, ttl: timedelta | None = None) -> Decimal:
    """Fetch the leverage this account can open at on this market.

    The multiple of free collateral the account can open as notional here: opening
    `n` of notional needs `n / leverage` of collateral. It is account-specific (for
    example a per-market leverage setting, or the venue's default for a market the
    account never configured), which is why it is neither part of the public
    `rules()` nor of `collateral()`. A `ttl` reuses an answer read for this market,
    or one the venue's account-wide read shares with `position()` and `collateral()`.

    Margin-only: spot markets trade on their cash balance, so the SDK defines no
    spot leverage. Unsupported implementations raise `NotImplementedError`.

    Args:
      ttl: How old a shared answer may be; `None` asks afresh. See `Market`.
    """
    raise NotImplementedError(f'Account leverage is not implemented: {self.id}')

  @SDK.method
  async def set_leverage(self, leverage: Decimal) -> None:
    """Set the account's leverage on this market, the value `leverage()` then reads.

    The explicit way to configure a market before trading it where the venue reports
    no leverage until one is set (`leverage()` raises `LeverageNotSet`). It keeps the
    market's margin mode: cross where the SDK trades cross, and isolated only where
    the venue allows nothing else. It changes an account setting, so callers decide
    when; the SDK never calls it on its own.

    Calling it once, e.g. when a strategy starts, is meant to be enough, but what
    keeps the value depends on the venue:

    1. Where the venue keeps the setting per market (e.g. Hyperliquid, Bitget,
       Lighter), orders leave it alone; Aster lowers it only when the venue lowers
       the market's maximum below it. A change made elsewhere (another client, the
       venue's UI) stands; the SDK does not re-apply the value.
    2. Where every order carries a leverage (e.g. EVEDEX, KuCoin perpetuals), the
       market signs later orders with the value set, so its own orders never put the
       market back at the venue's default. On EVEDEX the client holds that value,
       so set it again after the client restarts; KuCoin replaces it with any later
       `leverage()` read of the venue's setting.

    Margin-only, like `leverage()`. Unsupported implementations, and venues whose
    leverage is not a per-market setting, raise `NotImplementedError`.

    Args:
      leverage: The multiple to set. Venues that take whole multiples only refuse
        fractions; others take the venue's own step.

    Raises:
      ValueError: `leverage` is not positive, or not a value the venue can set,
        before anything is sent.
    """
    raise NotImplementedError(f'Setting leverage is not implemented: {self.id}')

  @SDK.method
  async def available_notional(self, *, ttl: timedelta | None = None) -> Decimal:
    """Fetch the maximum notional position you can open right now.

    The default is `collateral().free_collateral * leverage()`: the free part of the
    bucket backing this market (mode-aware) times the account's leverage on it. It
    raises `NotImplementedError` where either is unsupported. Venues override it
    when they publish a more precise figure, e.g. where an isolated position is
    funded from the cross pool rather than from its own bucket.

    This is opening capacity, deliberately separate from `collateral()`, which is
    about liquidation distance.

    Args:
      ttl: How old a shared answer may be; `None` asks afresh. See `Market`.
    """
    leverage = await self.leverage(ttl=ttl)
    return (await self.collateral(ttl=ttl)).free_collateral * leverage

  @SDK.method
  async def remaining_position_limit(
    self, *, ttl: timedelta | None = POSITION_LIMIT_TTL
  ) -> RemainingPositionLimit:
    """Fetch how much more position the venue lets this account open here, per direction.

    Per direction, the notional in quote units at the venue's mark by which the
    position may still grow under the venue's position limits, which free collateral
    does not lift: a static maximum position, leverage-dependent tiers (a leverage
    bracket's notional cap, a margin tier limit) or the market's open-interest cap.
    An order growing the position past them is refused with `PositionLimitExceeded`
    (`OpenInterestCapped` for the market-wide cap). Size openings at the smaller of
    this and `available_notional()`. The answer holds at the current leverage, and
    is racy near an open-interest cap, which other accounts fill too.

    The default reports no limits (`None` both ways): unknown, treated as unlimited.
    Venues override it where they publish limits.

    Unlike the other reads, it shares by default (ADR 0069): callers poll it for every
    market of an account, and venues answer all of them from account-wide reads shared
    for `ttl`, so a round over many markets costs a few requests, not a few per market.

    Args:
      ttl: How old a shared answer may be, `POSITION_LIMIT_TTL` unless given; `None`
        asks afresh. See `Market`.
    """
    return RemainingPositionLimit()

  @SDK.method
  def interest_payments(
    self, start: datetime, end: datetime
  ) -> PaginatedResponse[InterestPayment]:
    """Fetch the borrow interest charged on this market's position: its carry, as
    `PerpMarket.funding_payments` is a perpetual's.

    Interest on the base asset this market borrows to go short. Amounts are in the
    borrowed asset's units, negative when paid. Rows are per borrowed asset, not per
    market: where several markets borrow one asset from a shared pool, the venue
    charges the asset once, and implementations report each charge on one of those
    markets only, so a sum over markets counts it once. Debt in the quote or
    collateral asset is pool-wide on unified accounts, so it is not this market's:
    `MarginExchange.interest_payments(None, ...)` lists it.

    Venues that add interest to the debt already include it in `position()`. Add
    these rows to fill-based (cost-basis) P&L, never on top of a mark-to-market of
    `position()`, which would count the interest twice.

    Unsupported implementations raise `NotImplementedError`.

    Args:
      start: Start of the window (inclusive).
      end: End of the window (inclusive).
    """
    raise NotImplementedError(f'Interest payments are not implemented: {self.id}')

  @SDK.method
  async def delta(self, *, ttl: timedelta | None = None) -> Decimal:
    """Fetch your exposure to the base asset, in base units: `position().size`.

    Args:
      ttl: How old a shared answer may be; `None` asks afresh. See `Market`.
    """
    return (await self.position(ttl=ttl)).size

  @SDK.method
  async def hold(
    self, *, qty: Decimal, price: Decimal, ttl: timedelta | None = None
  ) -> Hold:
    """What an order of signed `qty` at `price` holds while it rests.

    Only the opening part holds collateral: whatever of `|qty|` exceeds what the
    order closes of `position().size`. It holds `opening * price / leverage()` of
    `collateral_id()`. A closing order holds nothing, and reads no leverage. Fees
    are not included.

    Args:
      qty: Signed order size in base units: positive buys, negative sells.
      price: Order price, in quote units per base unit.
      ttl: How old shared position and leverage answers may be; `None` asks
        afresh. See `Market`.
    """
    collateral_id = await self.collateral_id()
    size = (await self.position(ttl=ttl)).size
    closing = abs(size) if size * qty < 0 else Decimal(0)
    opening = max(abs(qty) - closing, Decimal(0))
    if opening > 0:
      leverage = await self.leverage(ttl=ttl)
      return Hold(collateral_id=collateral_id, amount=opening * price / leverage)
    else:
      return Hold(collateral_id=collateral_id, amount=Decimal(0))


class PerpMarket(MarginMarket):
  """An abstract perpetual market interface."""

  @property
  def kind(self) -> Literal['perp']:
    """Always `'perp'`."""
    return 'perp'

  @SDK.method
  @abstractmethod
  async def index(self, *, settings: Settings = {}) -> Decimal:
    """Fetch the market index price."""

  @SDK.method
  @abstractmethod
  async def next_funding(self, *, ttl: timedelta | None = None) -> NextFunding:
    """Fetch the next funding rate and time.

    Args:
      ttl: How old a shared answer may be; `None` asks afresh. See `Market`.
    """

  @SDK.method
  @abstractmethod
  def funding_rates(
    self, start: datetime | None = None, end: datetime | None = None
  ) -> PaginatedResponse[FundingRate]:
    """Fetch the market's historical funding rates.

    Args:
      start: Start of the window (inclusive). `None` fetches from the earliest available.
      end: End of the window (inclusive). `None` means everything since `start`.
    """

  @SDK.method
  @abstractmethod
  def funding_payments(
    self, start: datetime, end: datetime
  ) -> PaginatedResponse[FundingPayment]:
    """Fetch your funding payments history."""

  @SDK.method
  async def position(self, *, ttl: timedelta | None = None) -> Position:
    """Fetch your open position in the market.

    Args:
      ttl: How old a shared answer may be; `None` asks afresh. See `Market`.
    """
    return await self.perp_position(ttl=ttl)

  @SDK.method
  @abstractmethod
  async def perp_position(self, *, ttl: timedelta | None = None) -> PerpPosition:
    """Fetch your open position in the perpetual market, with the venue's estimated
    liquidation price where it reports one.

    Args:
      ttl: How old a shared answer may be; `None` asks afresh. See `Market`.
    """

  @SDK.method
  async def collateral(self, *, ttl: timedelta | None = None) -> PerpCollateral:
    """Fetch the margin bucket backing this market (defers to `perp_collateral`).

    Args:
      ttl: How old a shared answer may be; `None` asks afresh. See `Market`.
    """
    return await self.perp_collateral(ttl=ttl)

  @SDK.method
  @abstractmethod
  async def perp_collateral(self, *, ttl: timedelta | None = None) -> PerpCollateral:
    """Fetch the perpetual collateral bucket backing this market.

    Args:
      ttl: How old a shared answer may be; `None` asks afresh. See `Market`.
    """
