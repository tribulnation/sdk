"""Bitget's spot market."""

from typing_extensions import (
  Any,
  AsyncContextManager,
  AsyncIterable,
  ClassVar,
  Literal,
  Sequence,
)
from dataclasses import dataclass
from datetime import datetime, timedelta

from tribulnation.sdk.core import OverflowPolicy, PaginatedResponse
from tribulnation.sdk.market import (
  Book,
  Candle,
  CandleInterval,
  Order,
  OrderResponse,
  OrderState,
  Settings,
  SpotBalances,
  SpotMarket as _SpotMarket,
  SpotRules,
  Trade,
)
from tribulnation.sdk.util import inactive_fill, wait_final

from .impl import (
  CANDLE_INTERVALS,
  MarketMixin,
  check_spot_margin,
  coin_balance,
  depth_stream,
  open_orders,
  parse_spot_rules,
  spot_balances,
  spot_candles,
  trades_history,
  trades_stream,
)
from .impl import trading


@dataclass(kw_only=True, frozen=True)
class SpotMarket(MarketMixin, _SpotMarket):
  """One Bitget spot pair, e.g. `BTCUSDT`.

  Trading needs a Unified Trading Account (UTA) and spends only what the pool owns
  (see `impl.trading`).
  """

  CANDLE_INTERVALS = CANDLE_INTERVALS
  COMPOSES_MARGIN: ClassVar[bool] = True
  ESTIMATE_FEEDS = ({'levels': 1}, {'levels': 50}, {})

  @property
  def product(self) -> Literal['SPOT']:
    return 'SPOT'

  @property
  def market_id(self) -> str:
    return self.symbol

  @property
  def exchange_id(self) -> str:
    return 'spot'

  def depth_stream(
    self,
    *,
    levels: int | None = None,
    queue_size: int = 1,
    overflow: OverflowPolicy = 'latest',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Book]]:
    """Subscribe to the market order book: 200 levels a side when `levels` is omitted,
    and at most 1000."""
    return depth_stream(self, levels=levels, queue_size=queue_size, overflow=overflow)

  async def rules(self, *, refetch: bool = False) -> SpotRules:
    """Fetch the market rules from the public symbol catalogue.

    Args:
      refetch: Read this market's row again instead of using the cached one.
    """
    return parse_spot_rules(await self.spot_symbol(self.symbol, refetch=refetch))

  def candles(
    self,
    interval: CandleInterval,
    start: datetime,
    end: datetime,
  ) -> PaginatedResponse[Candle]:
    """Fetch candles with opening timestamps in `[start, end)`, in native order."""
    self.check_candles(interval, start, end)
    return PaginatedResponse(spot_candles(self, interval, start, end))

  async def open_orders(self) -> Sequence[OrderState]:
    """Fetch your currently open orders."""
    return await open_orders(self)

  def trades_history(self, start: datetime, end: datetime) -> PaginatedResponse[Trade]:
    """Fetch your trades history."""
    return PaginatedResponse(trades_history(self, start, end))

  def trades_stream(
    self,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Trade]]:
    """Subscribe to your real-time trades."""
    return trades_stream(self, queue_size=queue_size, overflow=overflow)

  async def balances(self, *, ttl: timedelta | None = None) -> SpotBalances:
    """Fetch the pair's base and quote balances; see `impl.account.spot_balances`."""
    rules = await self.rules()
    balances = await spot_balances(self, ttl=ttl)
    return SpotBalances(
      base=coin_balance(balances, rules.base), quote=coin_balance(balances, rules.quote)
    )

  async def margin_balances(self, *, ttl: timedelta | None) -> SpotBalances:
    """The balances that spot orders spend, for `margin()`; see
    `impl.account.check_spot_margin` for the accounts it refuses."""
    rules = await self.rules()
    await check_spot_margin(self, (rules.base, rules.quote), ttl=ttl)
    return await self.balances(ttl=ttl)

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    """Place an order; see `impl.trading.place_order`."""
    response = await trading.place_order(self, order, settings=settings)
    if response.filled_qty is not None:
      return response
    else:
      return await wait_final(
        response, lambda: inactive_fill(self, response.id), confirm
      )

  async def cancel_order(self, id: str, *, settings: Settings = {}) -> Any:
    """Cancel an order; see `impl.trading.cancel_order`."""
    return await trading.cancel_order(self, id)

  async def cancel_open_orders(self, *, settings: Settings = {}) -> Any:
    """Cancel every open spot order on the pair in one request."""
    return await trading.cancel_open_orders(self)

  async def replace_order(
    self, id: str, order: Order, *, settings: Settings = {}
  ) -> OrderResponse:
    """Replace a resting order; see `impl.trading.replace_order`."""
    return await trading.replace_order(self, id, order, settings=settings)

  async def query_order(self, id: str) -> OrderState | None:
    """The state of an order, resting or done; see `impl.trading.query_order`."""
    return await trading.query_order(self, id)
