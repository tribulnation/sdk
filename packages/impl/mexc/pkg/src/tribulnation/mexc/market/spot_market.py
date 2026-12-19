from typing_extensions import AsyncContextManager, AsyncIterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
import secrets

from tribulnation.sdk.core import PaginatedResponse, OverflowPolicy
from tribulnation.sdk.market._confirm import wait_final
from tribulnation.sdk.market import (
  Market,
  Book,
  Candle,
  CandleInterval,
  Collateral,
  Order,
  OrderResponse,
  OrderState,
  Position,
  Rules,
  Fees,
  Settings,
  Trade,
)

from tribulnation.mexc.core.exc import wrap_exceptions
from .impl import (
  CANDLE_INTERVALS,
  MarketMixin,
  candles,
  depth,
  depth_stream,
  rules,
  open_orders,
  query_order,
  trades_history,
  trades_stream,
  position,
  place_order,
  cancel_order,
)


@dataclass(frozen=True, kw_only=True)
class SpotMarket(MarketMixin, Market):
  CANDLE_INTERVALS = CANDLE_INTERVALS

  @property
  def exchange_id(self) -> str:
    return 'spot'

  @property
  def market_id(self) -> str:
    return self.instrument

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

  async def fees(self, *, refetch: bool = False) -> Fees:
    """Read ordinary spot rates only when conditional MX deduction is disabled."""
    status = await self.call_mexc(
      lambda: self.client.spot.http.account.mx_deduct_status(
        validate=self.shared.validate
      )
    )
    if status['data']['mxDeductEnable']:
      raise NotImplementedError(
        'MEXC spot fees with MX deduction enabled are unverified: tradeFee does '
        'not separate pre-deduction and discounted rates'
      )
    response = await self.call_mexc(
      lambda: self.client.spot.http.account.trade_fee(
        self.instrument, validate=self.shared.validate
      )
    )
    rates = response['data']
    return Fees.symmetric(
      maker=Decimal(str(rates['makerCommission'])),
      taker=Decimal(str(rates['takerCommission'])),
    )

  def candles(
    self,
    interval: CandleInterval,
    start: datetime,
    end: datetime,
  ) -> PaginatedResponse[Candle]:
    self.check_candles(interval, start, end)
    return PaginatedResponse(candles(self, interval, start, end))

  async def open_orders(self) -> Sequence[OrderState]:
    return await open_orders(self)

  async def query_order(self, id: str) -> OrderState | None:
    """The state of an order, resting or done; `None` if MEXC does not know it."""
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

  @wrap_exceptions
  async def available_notional(self, *, ttl: timedelta | None = None):
    r = await self.client.spot.http.account.info(recv_window=self.shared.recv_window)
    for b in r.get('balances', []):
      if b.get('asset') == self.info.get('quoteAsset'):
        return Decimal(b.get('free') or '0')
    return Decimal(0)

  @wrap_exceptions
  async def collateral(self, *, ttl: timedelta | None = None) -> Collateral:
    r = await self.client.spot.http.account.info(recv_window=self.shared.recv_window)
    for b in r.get('balances', []):
      if b.get('asset') == self.info.get('quoteAsset'):
        free = Decimal(b.get('free') or '0')
        locked = Decimal(b.get('locked') or '0')
        return Collateral(equity=free + locked, free_collateral=free)
    return Collateral(equity=Decimal(0), free_collateral=Decimal(0))

  def random_client_order_id(self) -> str:
    """Generate 128 random bits as 32 hex digits, sent as `newClientOrderId`."""
    return secrets.token_hex(16)

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    """Place an order; `MARKET` is an `IMMEDIATE_OR_CANCEL` limit at its price.

    MEXC refuses a price outside its `PERCENT_PRICE_BY_SIDE` band (``rules()``
    ``rel_min_price``/``rel_max_price`` times the current price, about 0.5% on BTCUSDT),
    so a `MARKET` price needs to stay within it.

    MEXC answers before matching, so ``confirm`` polls `query_order` until the order is
    done; see `impl.orders.place_order`.
    """
    response = await place_order(self, order, settings=settings)
    if confirm is None:
      return response

    async def read() -> Decimal | None:
      state = await self.query_order(response.id)
      return abs(state.filled_qty) if state is not None and not state.active else None

    return replace(response, filled_qty=await wait_final(response.id, read, confirm))

  async def cancel_order(self, id: str, *, settings: Settings = {}):
    return await cancel_order(self, id, settings=settings)
