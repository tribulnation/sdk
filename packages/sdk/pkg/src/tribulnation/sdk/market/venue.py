from typing_extensions import (
  Any,
  AsyncIterable,
  AsyncGenerator,
  Sequence,
  TypedDict,
  Collection,
  Mapping,
  NotRequired,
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
  Collateral,
  PerpCollateral,
  SpotBalances,
  SpotCollateralIds,
  NextFunding,
  InterestPayment,
  Order,
  OrderResponse,
  OrderState,
  Position,
  PerpPosition,
  RemainingPositionLimit,
  Trade,
  Rules,
  Fees,
  Ticker,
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
from .exchange import Exchange, SpotExchange, MarginExchange, PerpExchange
from .kinds import is_spot, is_margin, is_perp


class ExchangeDescription(TypedDict):
  """One SDK exchange/product family, identified within its owning venue."""

  id: str
  """Opaque stable ID, including the empty string; never a display label."""
  type: MarketKind
  """What its markets trade, their `kind`: `'spot'`, `'margin'` (spot pairs on borrowed
  money) or `'perp'`. Consumers handle kinds they do not know by skipping them."""
  name: str
  """Nonempty human-readable name within the venue; not an identity or guarantee."""
  url: NotRequired[str]
  """Optional official HTTPS landing page; omitted when no reliable URL is known."""


class TradingVenue(SDK):
  """An abstract multi-exchange venue interface."""

  ExchangeDescription = ExchangeDescription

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
    """The account key, `account_id`: the first segment of every ID under this venue."""
    return self.account_id

  @SDK.method
  @abstractmethod
  async def exchange(self, exchange_id: str, /) -> Exchange:
    """Fetch an exchange by ID."""

  @SDK.method
  @abstractmethod
  async def exchanges(self) -> Sequence[ExchangeDescription]:
    """List available exchanges."""

  async def market(self, exchange_market_id: str, /) -> Market:
    """Fetch a market by ID.

    - `exchange_market_id`: `<exchange_id>:<market_id>`
    """
    exchange_id, market_id = exchange_market_id.split(':', 1)
    exchange = await self.exchange(exchange_id)
    return await exchange.market(market_id)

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
  async def tickers(
    self,
    exchange: str,
    *,
    markets: Collection[str] | None = None,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, Ticker]:
    """Fetch a ticker snapshot for many markets at once.

    Args:
      markets: Market IDs to fetch. `None` fetches every market of the exchange.
      settings: Venue-specific ticker settings.
      ttl: How old a shared answer may be; `None` asks afresh. See `Market`.

    Returns:
      A mapping of market ID to its `Ticker`.
    """
    sdk = await self.exchange(exchange)
    return await sdk.tickers(markets=markets, settings=settings, ttl=ttl)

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

  @SDK.method
  @PaginatedResponse.lift
  async def trades_history(self, market_id: str, /, start: datetime, end: datetime):
    """Fetch your trades history."""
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

  @SDK.method
  async def spot_exchange(self, exchange_id: str, /) -> SpotExchange:
    """Fetch a spot exchange by ID.

    Raises:
      ValueError: The exchange is not a spot exchange.
    """
    exchange = await self.exchange(exchange_id)
    if not is_spot(exchange):
      raise ValueError(f'{self.id}:{exchange_id} is not a spot exchange')
    return exchange

  @SDK.method
  async def spot_market(self, exchange_market_id: str, /) -> SpotMarket:
    """Fetch a spot market by ID.

    - `exchange_market_id`: `<exchange_id>:<market_id>`
    """
    exchange_id, market_id = exchange_market_id.split(':', 1)
    exchange = await self.spot_exchange(exchange_id)
    return await exchange.market(market_id)

  @SDK.method
  async def balances(
    self, market_id: str, /, *, ttl: timedelta | None = None
  ) -> SpotBalances:
    """Fetch your base and quote balances on a spot market.

    Args:
      ttl: How old a shared answer may be; `None` asks afresh. See `Market`.
    """
    market = await self.spot_market(market_id)
    return await market.balances(ttl=ttl)

  @SDK.method
  async def collateral_ids(self, market_id: str, /) -> SpotCollateralIds:
    """The collateral IDs a spot market's orders reserve on."""
    market = await self.spot_market(market_id)
    return await market.collateral_ids()

  @SDK.method
  async def collateral(self, id: str, /, *, ttl: timedelta | None = None) -> Collateral:
    """Resolve a collateral ID, without its account key.

    - `<exchange_id>` (`perp`): a margin or perpetual exchange's pool.
    - `<exchange_id>:<asset>` (`spot:USDC`): one spot asset's balance, with
      `equity = total` and `free_collateral = free`.

    Args:
      ttl: How old a shared answer may be; `None` asks afresh. See `Market`.
    """
    exchange_id, sep, asset = id.partition(':')
    if sep:
      spot = await self.spot_exchange(exchange_id)
      balance = await spot.balance(asset, ttl=ttl)
      return Collateral(equity=balance.total, free_collateral=balance.free)
    else:
      margin = await self.margin_exchange(exchange_id)
      return await margin.collateral(ttl=ttl)

  @SDK.method
  async def margin_exchange(self, exchange_id: str, /) -> MarginExchange:
    """Fetch a margin exchange by ID: kind `'margin'`, or a perpetual exchange, which
    trades on margin too.

    Raises:
      ValueError: The exchange does not trade on margin.
    """
    exchange = await self.exchange(exchange_id)
    if not is_margin(exchange):
      raise ValueError(f'{self.id}:{exchange_id} is not a margin or perpetual exchange')
    return exchange

  @SDK.method
  async def margin_market(self, exchange_market_id: str, /) -> MarginMarket:
    """Fetch a margin (or perpetual) market by ID.

    - `exchange_market_id`: `<exchange_id>:<market_id>`
    """
    exchange_id, market_id = exchange_market_id.split(':', 1)
    exchange = await self.margin_exchange(exchange_id)
    return await exchange.market(market_id)

  @SDK.method
  @PaginatedResponse.lift
  async def interest_payments(
    self, market_id: str, /, start: datetime, end: datetime
  ) -> AsyncIterable[Sequence[InterestPayment]]:
    """Fetch the borrow interest charged on a margin market's position; see
    `MarginMarket.interest_payments`."""
    market = await self.margin_market(market_id)
    async for page in market.interest_payments(start, end):
      yield page

  @SDK.method
  async def perp_exchange(self, exchange_id: str, /) -> PerpExchange:
    """Fetch a perpetual exchange by ID.

    Raises:
      ValueError: The exchange is not a perpetual exchange.
    """
    exchange = await self.exchange(exchange_id)
    if not is_perp(exchange):
      raise ValueError(f'{self.id}:{exchange_id} is not a perpetual exchange')
    return exchange

  @SDK.method
  async def perp_market(self, exchange_market_id: str, /) -> PerpMarket:
    """Fetch a market by ID.

    - `exchange_market_id`: `<exchange_id>:<market_id>`
    """
    exchange_id, market_id = exchange_market_id.split(':', 1)
    exchange = await self.perp_exchange(exchange_id)
    return await exchange.market(market_id)

  @SDK.method
  async def index(self, market_id: str, /):
    """Fetch the market index price."""
    market = await self.perp_market(market_id)
    return await market.index()

  @SDK.method
  async def next_funding(
    self, market_id: str, /, *, ttl: timedelta | None = None
  ) -> NextFunding:
    """Fetch the next funding rate and time.

    Args:
      ttl: How old a shared answer may be; `None` asks afresh. See `Market`.
    """
    market = await self.perp_market(market_id)
    return await market.next_funding(ttl=ttl)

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
    market = await self.perp_market(market_id)
    async for page in market.funding_rates(start, end):
      yield page

  @SDK.method
  @PaginatedResponse.lift
  async def funding_payments(self, market_id: str, /, start: datetime, end: datetime):
    """Fetch your funding payments history."""
    market = await self.perp_market(market_id)
    async for page in market.funding_payments(start, end):
      yield page

  @SDK.method
  async def position(
    self, market_id: str, /, *, ttl: timedelta | None = None
  ) -> Position:
    """Fetch your open position in a margin or perpetual market.

    Args:
      ttl: How old a shared answer may be; `None` asks afresh. See `Market`.
    """
    market = await self.margin_market(market_id)
    return await market.position(ttl=ttl)

  @SDK.method
  async def collateral_id(self, market_id: str, /) -> str:
    """The collateral ID funding new orders on a margin or perpetual market."""
    market = await self.margin_market(market_id)
    return await market.collateral_id()

  @SDK.method
  async def available_notional(
    self, market_id: str, /, *, ttl: timedelta | None = None
  ) -> Decimal:
    """Fetch the maximum notional position you can open right now on a margin or
    perpetual market: the free collateral times the account's `leverage()` on it.

    Args:
      ttl: How old a shared answer may be; `None` asks afresh. See `Market`.
    """
    market = await self.margin_market(market_id)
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
    market = await self.margin_market(market_id)
    return await market.remaining_position_limit(ttl=ttl)

  @SDK.method
  async def perp_position(
    self, market_id: str, /, *, ttl: timedelta | None = None
  ) -> PerpPosition:
    """Fetch your open position in the perpetual market.

    Args:
      ttl: How old a shared answer may be; `None` asks afresh. See `Market`.
    """
    market = await self.perp_market(market_id)
    return await market.perp_position(ttl=ttl)

  @SDK.method
  async def leverage(
    self, market_id: str, /, *, ttl: timedelta | None = None
  ) -> Decimal:
    """Fetch the leverage this account can open at on the selected market.

    - `market_id`: `<exchange_id>:<market_id>`.

    See `MarginMarket.leverage`.

    Args:
      ttl: How old a shared answer may be; `None` asks afresh. See `Market`.
    """
    market = await self.margin_market(market_id)
    return await market.leverage(ttl=ttl)

  @SDK.method
  async def set_leverage(self, market_id: str, /, leverage: Decimal):
    """Set the account's leverage on a margin or perpetual market.

    - `market_id`: `<exchange_id>:<market_id>`.

    See `MarginMarket.set_leverage`.
    """
    market = await self.margin_market(market_id)
    await market.set_leverage(leverage)

  @SDK.method
  async def perp_collateral(
    self, id: str, /, *, ttl: timedelta | None = None
  ) -> PerpCollateral:
    """Fetch perpetual collateral.

    - 1-segment (`perp`): exchange-level bucket.
    - 2-segment (`perp:BTC-USD`): market-level (mode-aware).

    Args:
      ttl: How old a shared answer may be; `None` asks afresh. See `Market`.
    """
    if ':' in id:
      exchange_id, market_id = id.split(':', 1)
      exchange = await self.perp_exchange(exchange_id)
      return await exchange.perp_collateral(market_id, ttl=ttl)
    exchange = await self.perp_exchange(id)
    return await exchange.perp_collateral(ttl=ttl)
