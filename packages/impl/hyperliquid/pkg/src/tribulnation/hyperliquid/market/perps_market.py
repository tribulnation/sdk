import logging
from typing_extensions import AsyncContextManager, AsyncIterable, ClassVar, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
import secrets

from tribulnation.sdk.core import PaginatedResponse, OverflowPolicy
from tribulnation.sdk.util import inactive_fill, wait_final
from tribulnation.sdk.market import (
  CancelAfter,
  POSITION_LIMIT_TTL,
  Candle,
  CandleInterval,
  Collateral,
  PerpMarket as _PerpMarket,
  Book,
  Order,
  OrderResponse,
  OrderState,
  PerpCollateral,
  PerpPosition,
  RemainingPositionLimit,
  Rules,
  Fees,
  Settings,
  Trade,
  FundingRate,
  NextFunding,
  FundingPayment,
)

from tribulnation.hyperliquid.core import wrap_exceptions
from .impl.candles import CANDLE_INTERVALS, candles
from .impl.fees import personal_perp_fees

from .impl import (
  FAST,
  PerpMarketMixin,
  depth,
  depth_stream,
  perps_rules,
  index,
  next_funding,
  funding_rates,
  funding_payments,
  perps_position,
  perp_market_collateral,
  perp_leverage,
  perp_margin_funding,
  perp_margin_mark,
  perp_margin_ratio,
  set_perp_leverage,
  perp_available_notional,
  perp_remaining_position_limit,
  open_orders,
  place_order,
  placement_final,
  cancel_all_after,
  cancel_order,
  replace_order,
  replace_orders,
  query_order,
  trades_history,
  trades_stream,
)

log = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class PerpMarket(PerpMarketMixin, _PerpMarket):
  COMPOSES_MARGIN: ClassVar[bool] = True

  @property
  def exchange_id(self) -> str:
    return self.dex_name or ''

  @property
  def market_id(self) -> str:
    return self.asset_name

  @wrap_exceptions
  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    """Fetch the REST book, shaped by `hyperliquid.depth_source` (see `Settings`)."""
    return await depth(self, levels=levels, settings=settings)

  def depth_stream(
    self,
    *,
    levels: int | None = None,
    queue_size: int = 1,
    overflow: OverflowPolicy = 'latest',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Book]]:
    """Stream the feed selected by `hyperliquid.depth_source` (see `Settings`)."""
    return depth_stream(
      self,
      levels=levels,
      queue_size=queue_size,
      overflow=overflow,
      settings=settings,
    )

  @wrap_exceptions
  async def rules(self, *, refetch: bool = False) -> Rules:
    return await perps_rules(self, refetch=refetch)

  @PaginatedResponse.lift
  def trades_history(
    self, start: datetime, end: datetime
  ) -> AsyncIterable[Sequence[Trade]]:
    return trades_history(self, start, end)

  async def fees(self, *, refetch: bool = False) -> Fees:
    """The account's rates for USDC-collateral perpetuals, HIP-3 included."""
    return await personal_perp_fees(self, refetch=refetch)

  def candles(
    self,
    interval: CandleInterval,
    start: datetime,
    end: datetime,
  ) -> PaginatedResponse[Candle]:
    """Fetch trade candles in the requested half-open range."""
    self.check_candles(interval, start, end)
    return PaginatedResponse(candles(self, interval, start, end))

  CANDLE_INTERVALS = CANDLE_INTERVALS
  ESTIMATE_FEEDS = ({'levels': 1}, {'settings': FAST}, {})

  async def open_orders(self) -> Sequence[OrderState]:
    return await open_orders(self)

  def trades_stream(
    self,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Trade]]:
    return trades_stream(self, queue_size=queue_size, overflow=overflow)

  async def perp_position(self, *, ttl: timedelta | None = None) -> PerpPosition:
    return await perps_position(self, ttl=ttl)

  async def perp_collateral(self, *, ttl: timedelta | None = None) -> PerpCollateral:
    return await perp_market_collateral(self, ttl=ttl)

  async def collateral_id(self) -> str:
    """The dex collateral token's spot ID, `<account_id>:spot:<token index>`.

    Accounts are unified (see `perp_collateral`): perp margin is the spot balance of
    `perp_meta[dex]['collateralToken']`, so spot markets quoted in it share the ID.
    Isolated positions draw new margin from the same balance. Read from the cached
    market metadata, without a request.
    """
    return f'{self.account_id}:spot:{self.collateral_meta["index"]}'

  async def leverage(self, *, ttl: timedelta | None = None) -> Decimal:
    """The account's `activeAssetData` leverage setting, capped at `maxLeverage`."""
    return await perp_leverage(self, ttl=ttl)

  async def set_leverage(self, leverage: Decimal):
    """Set the account's leverage here, keeping the margin mode; see `set_perp_leverage`."""
    await set_perp_leverage(self, leverage)
    log.info('%s: leverage set to %s', self.id, leverage)

  async def available_notional(self, *, ttl: timedelta | None = None) -> Decimal:
    """Free unified collateral times `leverage()`, for cross and isolated alike."""
    return await perp_available_notional(self, ttl=ttl)

  async def remaining_position_limit(
    self, *, ttl: timedelta | None = POSITION_LIMIT_TTL
  ) -> RemainingPositionLimit:
    """Nothing at the coin's open-interest cap, else the margin tier limit's room (`perp_remaining_position_limit`)."""
    return await perp_remaining_position_limit(self, ttl=ttl)

  async def margin_funding(self, *, ttl: timedelta | None) -> Collateral:
    """The unified pool, for the accounts `margin()` accepts; see `perp_margin_funding`."""
    return await perp_margin_funding(self, ttl=ttl)

  async def margin_maintenance_ratio(self, *, ttl: timedelta | None) -> Decimal:
    """That of the pool over every dex that shares it; see `perp_margin_ratio`."""
    return await perp_margin_ratio(self, ttl=ttl)

  async def margin_mark(self, *, ttl: timedelta | None) -> Decimal:
    """The mark price of `activeAssetData`, which `leverage()` reads too."""
    return await perp_margin_mark(self, ttl=ttl)

  def random_client_order_id(self) -> str:
    """Generate a `cloid`: `0x` and 128 random bits as 32 hex digits."""
    return f'0x{secrets.token_hex(16)}'

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    """Send one order in an `order` action; `confirm` as in `Market.place_order`."""
    response = await place_order(self, order, settings=settings)
    if placement_final(response):
      return response
    else:
      return await wait_final(
        response, lambda: inactive_fill(self, response.id), confirm
      )

  async def query_order(self, id: str) -> OrderState | None:
    return await query_order(self, id)

  async def cancel_order(self, id: str, *, settings: Settings = {}):
    return await cancel_order(self, id, settings=settings)

  async def cancel_all_after(self, after: timedelta) -> CancelAfter:
    """The account's `scheduleCancel`; see `impl.orders.cancel_all_after`."""
    return await cancel_all_after(self, after)

  async def replace_order(
    self, id: str, order: Order, *, settings: Settings = {}
  ) -> OrderResponse:
    return await replace_order(self, id, order, settings=settings)

  async def replace_orders(
    self, orders: Sequence[tuple[str, Order]], *, settings: Settings = {}
  ) -> Sequence[OrderResponse | Exception]:
    return await replace_orders(self, orders, settings=settings)

  async def index(self, *, settings: Settings = {}) -> Decimal:
    return await index(self, settings=settings)

  async def next_funding(self, *, ttl: timedelta | None = None) -> NextFunding:
    return await next_funding(self)

  def funding_rates(
    self, start: datetime | None = None, end: datetime | None = None
  ) -> PaginatedResponse[FundingRate]:
    return PaginatedResponse(funding_rates(self, start, end))

  def funding_payments(
    self, start: datetime, end: datetime
  ) -> PaginatedResponse[FundingPayment]:
    return PaginatedResponse(funding_payments(self, start, end))
