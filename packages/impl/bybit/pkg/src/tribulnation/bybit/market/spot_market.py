"""Bybit's spot market (`category='spot'`)."""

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
  Fees,
  Settings,
  Trade,
)

from tribulnation.bybit.core import num
from .impl import (
  CANDLE_INTERVALS,
  Category,
  MarketMixin,
  candles,
  depth_stream,
  open_orders,
  parse_book,
  place_order,
  query_order,
  trades_history,
  trades_stream,
)


@dataclass(kw_only=True, frozen=True)
class SpotMarket(MarketMixin, Market):
  """One Bybit spot pair, e.g. `BTCUSDT`."""

  CANDLE_INTERVALS = CANDLE_INTERVALS
  CONFIRM_FIRST_POLL = timedelta(milliseconds=100)
  CONFIRM_MAX_POLL = timedelta(seconds=1)
  """A confirmation read can take two requests (live, then history); Bybit allows
  tens a second per account on each, so this stays far below the limit."""

  @property
  def category(self) -> Category:
    return 'spot'

  @property
  def market_id(self) -> str:
    return self.symbol

  @property
  def exchange_id(self) -> str:
    return 'spot'

  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    """Fetch the market order book."""
    book = await self.call_bybit(
      lambda: self.client.market.orderbook(
        'spot', symbol=self.symbol, limit=levels, validate=self.validate
      )
    )
    return parse_book(book['b'], book['a'])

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

  async def rules(self, *, refetch: bool = False) -> Rules:
    """Fetch the market rules.

    Args:
      refetch: Refetch the instrument catalogue instead of reading the cached one.
        Standard fees are unknown here; use fees() for account rates.
    """
    instruments = await self.spot_instruments(refetch=refetch)
    info = instruments[self.symbol]
    lot = info['lotSizeFilter']
    return Rules(
      fee_asset=info['quoteCoin'],
      tick_size=info['priceFilter']['tickSize'],
      step_size=lot['basePrecision'],
      fixed_min_qty=lot['minOrderQty'],
      min_value=lot['minOrderAmt'],
      max_qty=lot['maxOrderQty'],
      fees=None,
      api=info['status'] == 'Trading',
      details=info,
    )

  async def fees(self, *, refetch: bool = False) -> Fees:
    """Read the exact symbol's account rates; never select an unrelated row."""
    response = await self.call_bybit(
      lambda: self.client.account.fee_rate(
        'spot', symbol=self.symbol, validate=self.validate
      )
    )
    rows = [row for row in response['list'] if row['symbol'] == self.symbol]
    if len(rows) != 1:
      raise ValueError('Bybit account fee response must contain the requested symbol')
    return Fees.symmetric(maker=rows[0]['makerFeeRate'], taker=rows[0]['takerFeeRate'])

  def candles(
    self,
    interval: CandleInterval,
    start: datetime,
    end: datetime,
  ) -> PaginatedResponse[Candle]:
    """Fetch historical trade candles in Bybit's native page order."""
    self.check_candles(interval, start, end)
    return PaginatedResponse(candles(self, interval, start, end))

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

  async def position(self, *, ttl: timedelta | None = None) -> Position:
    """Fetch your base-asset balance in the market."""
    instruments = await self.spot_instruments()
    balance = await self.coin_balance(instruments[self.symbol]['baseCoin'])
    return Position(size=num(balance['walletBalance']) if balance else Decimal(0))

  async def collateral(self, *, ttl: timedelta | None = None) -> Collateral:
    """Fetch the quote-asset balance backing this market."""
    instruments = await self.spot_instruments()
    balance = await self.coin_balance(instruments[self.symbol]['quoteCoin'])
    if balance is None:
      return Collateral(equity=Decimal(0), free_collateral=Decimal(0))
    equity = num(balance['walletBalance'])
    locked = num(balance.get('locked'))
    return Collateral(equity=equity, free_collateral=equity - locked)

  async def available_notional(self, *, ttl: timedelta | None = None) -> Decimal:
    """Fetch the free quote-asset balance."""
    return (await self.collateral()).free_collateral

  def random_client_order_id(self) -> str:
    """Generate 128 random bits as 32 hex digits, within `orderLinkId`'s 36 characters."""
    return secrets.token_hex(16)

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    """Place an order in the market.

    `MARKET` is sent as an `IOC` limit order at `price`, rounded to the tick on the
    protective side (buys down, sells up): it never rests and never fills worse.
    Bybit refuses a limit price outside its price band around the last or mark price
    (`/v5/market/price-limit`), so a protective price set far from the touch raises
    the venue's `ApiError` and places nothing; it is never clamped into the band.
    `confirm` as in `Market.place_order`; Bybit's reply only acknowledges the order,
    so it is confirmed by polling `query_order`.
    """
    response = await place_order(self, order)
    return await self.confirm_order(order, response, settings=settings, timeout=confirm)

  async def query_order(self, id: str) -> OrderState | None:
    """Read one order by ID, open or finished; `None` while Bybit shows none."""
    return await query_order(self, id)

  async def cancel_order(self, id: str, *, settings: Settings = {}) -> Any:
    """Cancel an order in the market."""
    return await self.call_bybit(
      lambda: self.client.trade.cancel_order(
        category='spot', symbol=self.symbol, order_id=id, validate=self.validate
      )
    )
