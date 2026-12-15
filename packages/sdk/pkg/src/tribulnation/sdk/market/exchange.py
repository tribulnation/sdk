from typing_extensions import (
  Any,
  AsyncIterable,
  AsyncGenerator,
  Collection,
  Literal,
  Mapping,
  Sequence,
  overload,
)
from abc import abstractmethod
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from decimal import Decimal

from tribulnation.sdk.core import SDK, PaginatedResponse, OverflowPolicy
from tribulnation.sdk.impl.accounts import VenueId
from .types import (
  Book,
  CandleInterval,
  Balance,
  SpotBalances,
  SpotCollateralIds,
  PerpCollateral,
  NextFunding,
  Order,
  OrderResponse,
  OrderState,
  Position,
  PerpPosition,
  RemainingPositionLimit,
  PerpStats,
  Ticker,
  Trade,
  ExchangeTrade,
  ExchangeFundingPayment,
  FundingPayment,
  InterestPayment,
  Rules,
  SpotRules,
  Fees,
  VolumeQuota,
)
from .settings import Settings
from .market import (
  POSITION_LIMIT_TTL,
  Market,
  MarketKind,
  SpotMarket,
  MarginMarket,
  PerpMarket,
  open_trades_stream,
  place_on,
)


def ticker_from_book(book: Book) -> Ticker:
  """Derive a `Ticker` from the top of an order book.

  Args:
    book: The order book to read the best bid/ask from.

  Returns:
    A `Ticker` with only the top-of-book fields populated.
  """
  bid = book.bids[0] if book.bids else None
  ask = book.asks[0] if book.asks else None
  return Ticker(
    bid=bid.price if bid is not None else None,
    ask=ask.price if ask is not None else None,
    bid_qty=bid.qty if bid is not None else None,
    ask_qty=ask.qty if ask is not None else None,
  )


class Exchange(SDK):
  """An abstract multi-market exchange interface; see `SpotExchange` and
  `PerpExchange` for account balances."""

  @property
  def kind(self) -> MarketKind:
    """`'spot'`, `'margin'` or `'perp'`, like its markets' `kind`."""
    raise NotImplementedError(f'Exchange kind is not implemented: {self.id}')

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
  def exchange_id(self) -> str:
    """Exchange (product family) ID within the venue, e.g. `'spot'` or `'perp'`."""
    ...

  @property
  def id(self) -> str:
    """Full exchange ID, `<account_id>:<exchange_id>`, accepted by
    `TradingMarkets.exchange` on the root SDK that opened this exchange."""
    return f'{self.account_id}:{self.exchange_id}'

  @abstractmethod
  async def market(self, market_id: str, /) -> Market:
    """Fetch a market by ID."""

  @abstractmethod
  async def markets(self) -> Sequence[str]:
    """List available markets."""

  @SDK.method
  async def depth(
    self, market_id: str, /, *, levels: int | None = None, settings: Settings = {}
  ) -> Book:
    """Fetch the market order book."""
    market = await self.market(market_id)
    return await market.depth(levels=levels, settings=settings)

  @SDK.method
  @asynccontextmanager
  async def depth_stream(
    self,
    market_id: str,
    /,
    *,
    levels: int | None = None,
    queue_size: int = 1,
    overflow: OverflowPolicy = 'latest',
    settings: Settings = {},
  ) -> AsyncGenerator[AsyncIterable[Book]]:
    """Subscribe to the market order book.

    See `Market.depth_stream` for `queue_size`/`overflow` (e.g. `overflow='fail'`
    with a larger `queue_size` to capture every book).
    """
    market = await self.market(market_id)
    async with market.depth_stream(
      levels=levels, queue_size=queue_size, overflow=overflow, settings=settings
    ) as stream:
      yield stream

  @SDK.method
  @abstractmethod
  async def tickers(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, Ticker]:
    """Fetch a ticker snapshot for many markets at once.

    Native 24h volumes are returned in `base_volume_24h` and `quote_volume_24h`,
    in base and quote currency respectively. Each is `None` when unavailable;
    zero is a reported zero. Quote volume is not normalized to USD or estimated
    from the latest price. The venue defines the trailing 24h window.

    Args:
      markets: Market IDs to fetch. `None` fetches every market of the exchange.
      settings: Venue-specific ticker settings.
      ttl: How old a shared answer may be; `None` asks afresh. See `Market`.

    Returns:
      A mapping of market ID to its `Ticker`.
    """

  @SDK.method
  async def volume_quota(self, *, ttl: timedelta | None = None) -> VolumeQuota | None:
    """Fetch the account's volume quota: how many more rate-limited actions the venue
    lets it send, a budget its trading volume earns.

    The quota is the venue account's, so every exchange of one account answers the
    same. The default answers `None`: the venue (or this account's tier) has no
    volume quota.

    Args:
      ttl: How old an answer may be; `None` asks afresh. A venue may answer from the
        replies to the account's own order actions when they are younger than `ttl`.
        See `Market`.

    Returns:
      The quota, or `None` when the account has none.

    Raises:
      Error: The venue could not be read (e.g. `NetworkError`, `AuthError`); a failed
        read never answers `None`.
    """

  @SDK.method
  async def rules(self, market_id: str, /, *, refetch: bool = False) -> Rules:
    """Fetch the market rules.

    - `refetch`: if `True`, fetch the rules even if they are already cached.
    """
    market = await self.market(market_id)
    return await market.rules(refetch=refetch)

  @SDK.method
  async def fees(self, market_id: str, /, *, refetch: bool = False) -> Fees:
    """Fetch the selected market's account rates without a standard-rate fallback."""
    market = await self.market(market_id)
    return await market.fees(refetch=refetch)

  @SDK.method
  @PaginatedResponse.lift
  async def candles(
    self,
    market_id: str,
    /,
    interval: CandleInterval,
    start: datetime,
    end: datetime,
  ):
    """Fetch the market's historical trade candles.

    See `Market.candles` for the paging contract and `Market.CANDLE_INTERVALS`.
    """
    market = await self.market(market_id)
    async for page in market.candles(interval, start, end):
      yield page

  @SDK.method
  async def query_order(self, market_id: str, /, id: str) -> OrderState | None:
    """Fetch the state of the order with the given ID."""
    market = await self.market(market_id)
    return await market.query_order(id)

  @SDK.method
  async def open_orders(self, market_id: str, /) -> Sequence[OrderState]:
    """Fetch your currently open orders."""
    market = await self.market(market_id)
    return await market.open_orders()

  @overload
  def trades_history(
    self, market_id: None, /, start: datetime, end: datetime
  ) -> PaginatedResponse[ExchangeTrade]: ...

  @overload
  def trades_history(
    self, market_id: str, /, start: datetime, end: datetime
  ) -> PaginatedResponse[Trade]: ...

  @SDK.method
  @PaginatedResponse.lift
  async def trades_history(
    self, market_id: str | None, /, start: datetime, end: datetime
  ) -> AsyncIterable[Sequence[Trade]]:
    """Fetch personal fills for one market or the whole exchange.

    Args:
      market_id: Native market ID, or `None` for all markets in this exchange.
        Exchange-wide rows are `ExchangeTrade` records with a native `market_id`.
      start: Inclusive start of the history window.
      end: Inclusive end of the history window.

    Exchange-wide support is venue-specific and raises `NotImplementedError`
    when unavailable. It never falls back to scanning currently listed markets:
    that would omit delisted-market history. Pages retain venue ordering and
    retention limits; no global sorting or unlimited-history guarantee is made.
    """
    if market_id is None:
      raise NotImplementedError(
        f'Exchange-wide trades history is not supported [{self.id}].'
      )
    market = await self.market(market_id)
    async for page in market.trades_history(start, end):
      yield page

  @SDK.method
  @asynccontextmanager
  async def trades_stream(
    self,
    market_id: str,
    /,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
    settings: Settings = {},
  ) -> AsyncGenerator[AsyncIterable[Trade]]:
    """Subscribe to your real-time trades.

    See `Market.trades_stream` for `queue_size`/`overflow`/`settings`.
    """
    market = await self.market(market_id)
    async with open_trades_stream(
      market, queue_size=queue_size, overflow=overflow, settings=settings
    ) as stream:
      yield stream

  @SDK.method
  async def place_order(
    self,
    market_id: str,
    /,
    order: Order,
    *,
    settings: Settings = {},
    confirm: timedelta | None = None,
  ) -> OrderResponse:
    """Place an order in the market.

    See ``Market.place_order`` for SDK order type semantics, ``confirm`` and errors.

    Raises:
      OrderRejected: The venue definitively refused the order: nothing rests and
        nothing filled. Other errors may be ambiguous.
    """
    market = await self.market(market_id)
    return await place_on(market, order, settings=settings, confirm=confirm)

  @SDK.method
  async def cancel_order(
    self, market_id: str, /, id: str, *, settings: Settings = {}
  ) -> Any:
    """Cancel an order in the market."""
    market = await self.market(market_id)
    return await market.cancel_order(id, settings=settings)

  @SDK.method
  async def cancel_orders(
    self, market_id: str, /, ids: Sequence[str], *, settings: Settings = {}
  ) -> Any:
    """Cancel multiple orders in the market."""
    market = await self.market(market_id)
    return await market.cancel_orders(ids, settings=settings)

  @SDK.method
  async def replace_order(
    self, market_id: str, /, id: str, order: Order, *, settings: Settings = {}
  ) -> OrderResponse:
    """Replace a resting order; see ``Market.replace_order``."""
    market = await self.market(market_id)
    return await market.replace_order(id, order, settings=settings)

  @SDK.method
  async def replace_orders(
    self,
    market_id: str,
    /,
    orders: Sequence[tuple[str, Order]],
    *,
    settings: Settings = {},
  ) -> Sequence[OrderResponse | Exception]:
    """Replace several resting orders; see ``Market.replace_orders``."""
    market = await self.market(market_id)
    return await market.replace_orders(orders, settings=settings)

  @SDK.method
  async def cancel_open_orders(
    self, market_id: str, /, *, settings: Settings = {}
  ) -> Any:
    """Cancel all open orders in the market."""
    market = await self.market(market_id)
    return await market.cancel_open_orders(settings=settings)


class SpotExchange(Exchange):
  """An abstract spot exchange: its markets trade assets held in one spot wallet."""

  @property
  def kind(self) -> Literal['spot']:
    """Always `'spot'`."""
    return 'spot'

  @SDK.method
  @abstractmethod
  async def market(self, market_id: str, /) -> SpotMarket:
    """Fetch a spot market by ID."""

  @SDK.method
  @abstractmethod
  async def balance(self, asset: str, /, *, ttl: timedelta | None = None) -> Balance:
    """Fetch your balance of one asset, zero when you hold none.

    Args:
      asset: Venue-native asset ID, as `SpotRules.base`/`quote` name it.
      ttl: How old a shared answer may be; `None` asks afresh. See `Market`.
    """

  @SDK.method
  async def rules(self, market_id: str, /, *, refetch: bool = False) -> SpotRules:
    """Fetch the market rules, with the pair's asset IDs."""
    market = await self.market(market_id)
    return await market.rules(refetch=refetch)

  @SDK.method
  async def balances(
    self, market_id: str, /, *, ttl: timedelta | None = None
  ) -> SpotBalances:
    """Fetch your base and quote balances on a market.

    Args:
      ttl: How old a shared answer may be; `None` asks afresh. See `Market`.
    """
    market = await self.market(market_id)
    return await market.balances(ttl=ttl)

  @SDK.method
  async def collateral_ids(self, market_id: str, /) -> SpotCollateralIds:
    """The collateral IDs a market's orders reserve on; see `SpotMarket.collateral_ids`."""
    market = await self.market(market_id)
    return await market.collateral_ids()


class MarginExchange(Exchange):
  """An abstract exchange of margin markets (ADR 0073): kind `'margin'` for spot pairs
  traded on borrowed money, and the base of `PerpExchange`."""

  @property
  def kind(self) -> Literal['margin', 'perp']:
    """`'margin'`; `PerpExchange` answers `'perp'`."""
    return 'margin'

  @SDK.method
  @abstractmethod
  async def market(self, market_id: str, /) -> MarginMarket:
    """Fetch a margin market by ID."""

  @SDK.method
  @PaginatedResponse.lift
  async def interest_payments(
    self, market_id: str | None, /, start: datetime, end: datetime
  ) -> AsyncIterable[Sequence[InterestPayment]]:
    """Fetch borrow interest charged for one market or the whole exchange.

    Args:
      market_id: Native market ID, or `None` for every borrowed asset of the
        exchange's pool, quote and collateral debt included.
      start: Inclusive start of the history window.
      end: Inclusive end of the history window.

    See `MarginMarket.interest_payments`. Exchange-wide support is venue-specific;
    unsupported calls raise `NotImplementedError`.
    """
    if market_id is None:
      raise NotImplementedError(
        f'Exchange-wide interest payments are not supported [{self.id}].'
      )
    market = await self.market(market_id)
    async for page in market.interest_payments(start, end):
      yield page

  @SDK.method
  async def leverage(
    self, market_id: str, /, *, ttl: timedelta | None = None
  ) -> Decimal:
    """Fetch the leverage this account can open at on the selected market.

    See `MarginMarket.leverage`.

    Args:
      ttl: How old a shared answer may be; `None` asks afresh. See `Market`.
    """
    market = await self.market(market_id)
    return await market.leverage(ttl=ttl)

  @SDK.method
  async def set_leverage(self, market_id: str, /, leverage: Decimal):
    """Set the account's leverage on a market.

    See `MarginMarket.set_leverage`.
    """
    market = await self.market(market_id)
    await market.set_leverage(leverage)

  @SDK.method
  async def position(
    self, market_id: str, /, *, ttl: timedelta | None = None
  ) -> Position:
    """Fetch your open position in the market.

    Args:
      ttl: How old a shared answer may be; `None` asks afresh. See `Market`.
    """
    market = await self.market(market_id)
    return await market.position(ttl=ttl)

  @SDK.method
  async def collateral_id(self, market_id: str, /) -> str:
    """The collateral ID funding new orders on a market; see `MarginMarket.collateral_id`."""
    market = await self.market(market_id)
    return await market.collateral_id()

  @SDK.method
  async def available_notional(
    self, market_id: str, /, *, ttl: timedelta | None = None
  ) -> Decimal:
    """Fetch the maximum notional position you can open right now: the free
    collateral times the account's `leverage()` on the market.

    Args:
      ttl: How old a shared answer may be; `None` asks afresh. See `Market`.
    """
    market = await self.market(market_id)
    return await market.available_notional(ttl=ttl)

  @SDK.method
  async def remaining_position_limit(
    self, market_id: str, /, *, ttl: timedelta | None = POSITION_LIMIT_TTL
  ) -> RemainingPositionLimit:
    """Fetch how much more position the venue lets the account open on a market, per
    direction; see `MarginMarket.remaining_position_limit`.

    Args:
      ttl: How old a shared answer may be, `POSITION_LIMIT_TTL` unless given; `None`
        asks afresh. See `Market`.
    """
    market = await self.market(market_id)
    return await market.remaining_position_limit(ttl=ttl)

  @SDK.method
  async def collateral(
    self, market_id: str | None = None, /, *, ttl: timedelta | None = None
  ) -> PerpCollateral:
    """Fetch collateral.

    - `market_id=None`: this exchange's pool, which collateral ID `<account_id>:<exchange_id>` names.
    - `market_id='<id>'`: the market's mode-aware bucket.

    The default answers a market's bucket; the pool is venue-specific and raises
    `NotImplementedError` unless the exchange overrides it. `PerpExchange` defers to
    `perp_collateral`.

    Args:
      ttl: How old a shared answer may be; `None` asks afresh. See `Market`.
    """
    if market_id is not None:
      market = await self.market(market_id)
      return await market.collateral(ttl=ttl)
    raise NotImplementedError(
      f'Collateral is not supported by this exchange [{self.id}].'
    )


class PerpExchange(MarginExchange):
  """An abstract perpetual exchange interface."""

  @property
  def kind(self) -> Literal['perp']:
    """Always `'perp'`."""
    return 'perp'

  @SDK.method
  @abstractmethod
  async def market(self, market_id: str, /) -> PerpMarket:
    """Fetch a perpetual market by ID."""

  @SDK.method
  async def index(self, market_id: str, /, *, settings: Settings = {}):
    """Fetch the market index price."""
    market = await self.market(market_id)
    return await market.index(settings=settings)

  @SDK.method
  async def next_funding(
    self, market_id: str, /, *, ttl: timedelta | None = None
  ) -> NextFunding:
    """Fetch the next funding rate and time.

    Args:
      ttl: How old a shared answer may be; `None` asks afresh. See `Market`.
    """
    market = await self.market(market_id)
    return await market.next_funding(ttl=ttl)

  @SDK.method
  @abstractmethod
  async def perp_stats(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, PerpStats]:
    """Fetch a pricing and funding snapshot for many markets at once.

    Args:
      markets: Market IDs to fetch. `None` fetches every market of the exchange.
      settings: Venue settings, forwarded to each market's `index()`.
      ttl: How old a shared answer may be; `None` asks afresh. See `Market`.

    Returns:
      A mapping of market ID to its `PerpStats`.
    """

  @SDK.method
  @PaginatedResponse.lift
  async def funding_rates(
    self, market_id: str, /, start: datetime | None = None, end: datetime | None = None
  ):
    """Fetch the market's historical funding rates.

    Args:
      market_id: Market to fetch rates for.
      start: Start of the window (inclusive). `None` fetches from the earliest available.
      end: End of the window (inclusive). `None` means everything since `start`.
    """
    market = await self.market(market_id)
    async for page in market.funding_rates(start, end):
      yield page

  @overload
  def funding_payments(
    self, market_id: None, /, start: datetime, end: datetime
  ) -> PaginatedResponse[ExchangeFundingPayment]: ...

  @overload
  def funding_payments(
    self, market_id: str, /, start: datetime, end: datetime
  ) -> PaginatedResponse[FundingPayment]: ...

  @SDK.method
  @PaginatedResponse.lift
  async def funding_payments(
    self, market_id: str | None, /, start: datetime, end: datetime
  ) -> AsyncIterable[Sequence[FundingPayment]]:
    """Fetch personal funding payments for one market or the whole exchange.

    Args:
      market_id: Native market ID, or `None` for all markets in this exchange.
        Exchange-wide rows are `ExchangeFundingPayment` records with `market_id`.
      start: Inclusive start of the history window.
      end: Inclusive end of the history window.

    Exchange-wide support is venue-specific; unsupported calls raise
    `NotImplementedError`. Pagination and retention follow the native endpoint,
    as for `Exchange.trades_history`.
    """
    if market_id is None:
      raise NotImplementedError(
        f'Exchange-wide funding payments are not supported [{self.id}].'
      )
    market = await self.market(market_id)
    async for page in market.funding_payments(start, end):
      yield page

  @SDK.method
  async def perp_position(
    self, market_id: str, /, *, ttl: timedelta | None = None
  ) -> PerpPosition:
    """Fetch your open position in the perpetual market.

    Args:
      ttl: How old a shared answer may be; `None` asks afresh. See `Market`.
    """
    market = await self.market(market_id)
    return await market.perp_position(ttl=ttl)

  @SDK.method
  async def collateral(
    self, market_id: str | None = None, /, *, ttl: timedelta | None = None
  ) -> PerpCollateral:
    """Fetch collateral (defers to `perp_collateral`).

    - `market_id=None`: this exchange's pool, which collateral ID `<account_id>:<exchange_id>` names.
    - `market_id='<id>'`: the market's mode-aware bucket.

    Args:
      ttl: How old a shared answer may be; `None` asks afresh. See `Market`.
    """
    return await self.perp_collateral(market_id, ttl=ttl)

  @SDK.method
  async def perp_collateral(
    self, market_id: str | None = None, /, *, ttl: timedelta | None = None
  ) -> PerpCollateral:
    """Fetch perpetual collateral.

    - `market_id=None`: this exchange's collateral bucket (the whole pool).
    - `market_id='<id>'`: delegates to the market's mode-aware perp_collateral.

    Args:
      ttl: How old a shared answer may be; `None` asks afresh. See `Market`.
    """
    if market_id is not None:
      market = await self.market(market_id)
      return await market.perp_collateral(ttl=ttl)
    raise NotImplementedError(
      f'Collateral is not supported by this exchange [{self.id}].'
    )
