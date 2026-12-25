"""Bitget's spot market."""

from typing_extensions import (
  Any,
  AsyncContextManager,
  AsyncIterable,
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
  coin_balance,
  depth_stream,
  open_orders,
  parse_book,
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

  @property
  def product(self) -> Literal['SPOT']:
    return 'SPOT'

  @property
  def market_id(self) -> str:
    return self.symbol

  @property
  def exchange_id(self) -> str:
    return 'spot'

  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    """Fetch the market order book (150 levels a side when `levels` is omitted)."""
    book = await self.call(
      lambda: self.client.classic.spot.orderbook(
        self.symbol, limit=levels, validate=self.validate
      )
    )
    return parse_book(book['bids'], book['asks'])

  def depth_stream(
    self,
    *,
    levels: int | None = None,
    queue_size: int = 1,
    overflow: OverflowPolicy = 'latest',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Book]]:
    """Subscribe to the market order book."""
    return depth_stream(self, levels=levels, queue_size=queue_size, overflow=overflow)

  async def rules(self, *, refetch: bool = False) -> SpotRules:
    """Fetch the market rules from the public symbol catalogue.

    Args:
      refetch: Refetch the catalogue instead of reading the cached one.
    """
    symbols = await self.spot_symbols(refetch=refetch)
    return parse_spot_rules(symbols[self.symbol])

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
