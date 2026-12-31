from typing_extensions import AsyncContextManager, AsyncIterable, ClassVar, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
import secrets

from tribulnation.sdk.core import PaginatedResponse, OverflowPolicy
from tribulnation.sdk.util import inactive_fill, wait_final
from tribulnation.sdk.market import (
  CancelAfter,
  Candle,
  CandleInterval,
  SpotMarket as _SpotMarket,
  Book,
  Order,
  OrderResponse,
  OrderState,
  SpotBalances,
  SpotRules,
  Fees,
  Settings,
  Trade,
)

from tribulnation.hyperliquid.core import wrap_exceptions
from .impl.candles import CANDLE_INTERVALS, candles
from .impl.fees import personal_spot_fees

from .impl import (
  FAST,
  SpotMarketMixin,
  depth,
  depth_stream,
  spot_rules,
  open_orders,
  query_order,
  trades_history,
  trades_stream,
  spot_margin_balances,
  spot_market_balances,
  place_order,
  placement_final,
  cancel_all_after,
  cancel_order,
  replace_order,
  replace_orders,
)


@dataclass(frozen=True, kw_only=True)
class SpotMarket(SpotMarketMixin, _SpotMarket):
  COMPOSES_MARGIN: ClassVar[bool] = True

  @property
  def exchange_id(self) -> str:
    return 'spot'

  @property
  def market_id(self) -> str:
    return f'{self.base_name}/{self.quote_name}:{self.asset_idx}'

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

  async def rules(self, *, refetch: bool = False) -> SpotRules:
    return await spot_rules(self, refetch=refetch)

  async def fees(self, *, refetch: bool = False) -> Fees:
    """The account's spot rates for USDC- and USDE-quoted pairs; others are declined."""
    return await personal_spot_fees(self, refetch=refetch)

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

  async def balances(self, *, ttl: timedelta | None = None) -> SpotBalances:
    """Base and quote token balances; `free` is `total - hold`."""
    return await spot_market_balances(self, ttl=ttl)

  async def margin_balances(self, *, ttl: timedelta | None) -> SpotBalances:
    """`balances()`, for the accounts `margin()` accepts; see `spot_margin_balances`."""
    return await spot_margin_balances(self, ttl=ttl)

  def trades_history(self, start: datetime, end: datetime) -> PaginatedResponse[Trade]:
    return PaginatedResponse(trades_history(self, start, end))

  @wrap_exceptions
  async def query_order(self, id: str) -> OrderState | None:
    return await query_order(self, id)

  def random_client_order_id(self) -> str:
    """Generate a `cloid`: `0x` and 128 random bits as 32 hex digits."""
    return f'0x{secrets.token_hex(16)}'

  @wrap_exceptions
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

  @wrap_exceptions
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
