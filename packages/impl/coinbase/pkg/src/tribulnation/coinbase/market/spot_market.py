"""One Coinbase Advanced Trade spot market."""

from typing_extensions import AsyncContextManager, AsyncIterable, Any, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
import uuid

from tribulnation.sdk.core import OverflowPolicy, PaginatedResponse
from tribulnation.sdk.market._confirm import wait_final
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
  Fees,
  Settings,
  Trade,
)

from . import impl


@dataclass(frozen=True, kw_only=True)
class SpotMarket(impl.MarketMixin, Market):
  """A spot pair on Coinbase Advanced Trade, e.g. `BTC-USD`."""

  CANDLE_INTERVALS = impl.CANDLE_INTERVALS

  @property
  def exchange_id(self) -> str:
    return impl.SPOT_EXCHANGE_ID

  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    return await impl.depth(self, levels=levels)

  def depth_stream(
    self,
    *,
    levels: int | None = None,
    queue_size: int = 1,
    overflow: OverflowPolicy = 'latest',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Book]]:
    return impl.depth_stream(
      self, levels=levels, queue_size=queue_size, overflow=overflow
    )

  async def rules(self, *, refetch: bool = False) -> Rules:
    return await impl.rules(self, refetch=refetch)

  async def fees(self, *, refetch: bool = False) -> Fees:
    """Unsupported until product-specific stablepair pricing is resolved."""
    return await impl.fees(self)

  def candles(
    self,
    interval: CandleInterval,
    start: datetime,
    end: datetime,
  ) -> PaginatedResponse[Candle]:
    self.check_candles(interval, start, end)
    return PaginatedResponse(impl.candles(self, interval, start, end))

  async def open_orders(self) -> Sequence[OrderState]:
    return await impl.open_orders(self)

  async def query_order(self, id: str) -> OrderState | None:
    """Read one order of this product by id, finished ones too."""
    return await impl.query_order(self, id)

  def trades_history(self, start: datetime, end: datetime) -> PaginatedResponse[Trade]:
    return PaginatedResponse(impl.trades_history(self, start, end))

  def trades_stream(
    self,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Trade]]:
    return impl.trades_stream(self, queue_size=queue_size, overflow=overflow)

  async def position(self, *, ttl: timedelta | None = None) -> Position:
    return await impl.position(self)

  async def collateral(self, *, ttl: timedelta | None = None) -> Collateral:
    return await impl.collateral(self)

  async def available_notional(self, *, ttl: timedelta | None = None) -> Decimal:
    return (await impl.collateral(self)).free_collateral

  def random_client_order_id(self) -> str:
    """Generate a random UUID, the form Coinbase's own examples use."""
    return str(uuid.uuid4())

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    """Place a `LIMIT` (GTC), `POST_ONLY` or `MARKET` (limit IOC at the price) order.

    `confirm` as in `Market.place_order`: Coinbase answers creation with the order id
    only, so the fill is read back with `query_order` until the order is done.
    """
    response = await impl.place_order(self, order, settings=settings)
    if confirm is None:
      return response

    async def read() -> Decimal | None:
      state = await self.query_order(response.id)
      return abs(state.filled_qty) if state is not None and not state.active else None

    return replace(response, filled_qty=await wait_final(response.id, read, confirm))

  async def cancel_order(self, id: str, *, settings: Settings = {}) -> Any:
    return await impl.cancel_order(self, id, settings=settings)
