"""One Bit2Me Trading Spot market."""

from typing_extensions import Any, AsyncContextManager, AsyncIterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
import secrets

from tribulnation.sdk.core import OverflowPolicy, PaginatedResponse
from tribulnation.sdk.market import (
  Book,
  Candle,
  CandleInterval,
  Collateral,
  Market,
  Order,
  OrderResponse,
  OrderState,
  Position,
  Rules,
  Settings,
  Trade,
)

from .impl import (
  FINAL_STATUSES,
  MarketMixin,
  available_notional,
  cancel_order,
  collateral,
  depth,
  depth_stream,
  open_orders,
  place_order,
  position,
  query_order,
  rules,
  settled_fill,
  trades_history,
  trades_stream,
)
from .impl.candles import CANDLE_INTERVALS, candles


@dataclass(frozen=True, kw_only=True)
class SpotMarket(MarketMixin, Market):
  """Bit2Me implementation of `Market`, for one Trading Spot pair."""

  @property
  def exchange_id(self) -> str:
    return 'spot'

  @property
  def market_id(self) -> str:
    return self.symbol

  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    return await depth(self, levels=levels)

  def depth_stream(
    self,
    *,
    levels: int | None = None,
    queue_size: int = 1,
    overflow: OverflowPolicy = 'latest',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Book]]:
    return depth_stream(self, levels=levels, queue_size=queue_size, overflow=overflow)

  async def rules(self, *, refetch: bool = False) -> Rules:
    return await rules(self, refetch=refetch)

  def candles(
    self,
    interval: CandleInterval,
    start: datetime,
    end: datetime,
  ) -> PaginatedResponse[Candle]:
    """Fetch trade candles, continuing through empty time windows."""
    self.check_candles(interval, start, end)
    return PaginatedResponse(candles(self, interval, start, end))

  CANDLE_INTERVALS = CANDLE_INTERVALS

  async def open_orders(self) -> Sequence[OrderState]:
    return await open_orders(self)

  async def query_order(self, id: str) -> OrderState | None:
    return await query_order(self, id)

  def trades_history(self, start: datetime, end: datetime) -> PaginatedResponse[Trade]:
    return PaginatedResponse(trades_history(self, start, end))

  def trades_stream(
    self,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Trade]]:
    return trades_stream(self, queue_size=queue_size, overflow=overflow)

  async def position(self, *, ttl: timedelta | None = None) -> Position:
    return await position(self)

  async def collateral(self, *, ttl: timedelta | None = None) -> Collateral:
    return await collateral(self)

  async def available_notional(self, *, ttl: timedelta | None = None) -> Decimal:
    return await available_notional(self)

  def random_client_order_id(self) -> str:
    """Generate 128 random bits as 32 hex digits, sent as `clientOrderId`."""
    return secrets.token_hex(16)

  CONFIRM_MAX_POLL = timedelta(seconds=1)
  """Bit2Me's private endpoints rate-limit tightly (see `BALANCE_TTL`), so confirming
  reads the order at most once a second once the first quick reads miss."""

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    """Place a MARKET (IOC limit at `price`), LIMIT or POST_ONLY order.

    `confirm` as in `Market.place_order`: a reply already `filled` or `cancelled`
    answers at once, any other is confirmed by polling `query_order`.
    """
    response = await place_order(self, order, settings=settings)
    return await self.confirm_order(order, response, settings=settings, timeout=confirm)

  def placement_final(
    self, order: Order, response: OrderResponse, *, settings: Settings
  ) -> bool:
    """Whether the reply's status is `filled` or `cancelled`, which an order never
    leaves; an `open` reply, even for an IOC, is confirmed by polling."""
    return response.details.get('status') in FINAL_STATUSES

  async def final_fill(self, order: Order, response: OrderResponse) -> Decimal | None:
    """One read of the order: its fill only once `filled` or `cancelled` with the fill
    known (`filledAmount`, or the whole `amount` of a `filled` row), else `None`."""
    state = await self.query_order(response.id)
    return None if state is None else settled_fill(state.details)

  async def cancel_order(self, id: str, *, settings: Settings = {}) -> Any:
    return await cancel_order(self, id, settings=settings)
