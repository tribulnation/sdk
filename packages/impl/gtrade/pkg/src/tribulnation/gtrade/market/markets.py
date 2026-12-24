"""The perpetual Market object: what it serves is in `account`, `history` and `orders`."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
import logging

from typing_extensions import Any, AsyncContextManager, AsyncIterable, Sequence
from tribulnation.sdk.core import MissingData, OverflowPolicy, PaginatedResponse
from tribulnation.sdk.market import (
  POSITION_LIMIT_TTL,
  Book,
  Candle,
  CandleInterval,
  Fees,
  FundingPayment,
  FundingRate,
  NextFunding,
  Order,
  OrderResponse,
  OrderState,
  PerpCollateral,
  PerpMarket,
  PerpPosition,
  RemainingPositionLimit,
  Rules,
  Settings,
  Trade,
)
from tribulnation.sdk.util import inactive_fill, wait_final

from ..core import COLLATERAL, EXCHANGE_ID
from . import account, depth, history, lookup, orders, prepare
from .common import Public, listed, market_id

log = logging.getLogger(__name__)

NO_CANDLES = 'gTrade candles are mark prices without volume, not trades'
NO_FUNDING = 'gTrade funding accrues continuously, at a different rate on each side'
NO_COLLATERAL = 'gTrade margins every trade on its own: there is no shared collateral'
NO_REPLACE = 'gTrade orders are market orders: there is nothing to replace'


@dataclass(frozen=True, kw_only=True)
class GTradePerpMarket(Public, PerpMarket):
  """A USD-quoted perpetual margined in USDC."""

  symbol: str
  """The venue's pair name (`BTC/USD`)."""

  @property
  def market_id(self) -> str:
    """The exchange and the pair, `arbitrum-usdc:BTC/USD`."""
    return market_id(self.symbol)

  @property
  def exchange_id(self) -> str:
    """The chain and collateral, `arbitrum-usdc`."""
    return EXCHANGE_ID

  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    """The prices a new trade would get now, by size: indicative, since gTrade has no
    order book. `Book.market_buy_price` and `market_sell_price` give the fill price of a
    size, before fees.

    A close can get a better or a worse price. The open interest the venue still takes
    is in `remaining_position_limit`, not here. Empty while the market takes no new
    positions.

    Raises:
      MissingData: The venue has no mark price now.
    """
    return await depth.depth(self.shared, self.symbol, levels=levels)

  def depth_stream(
    self,
    *,
    levels: int | None = None,
    queue_size: int = 1,
    overflow: OverflowPolicy = 'latest',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Book]]:
    """The book of `depth`, each time it changes: with every price, about twice a
    second. The open interest and volume behind it are up to 10 seconds old, and whether
    the session is open, up to a minute. The stream ends when they cannot be read."""
    return depth.depth_stream(
      self.shared, self.symbol, levels=levels, queue_size=queue_size, overflow=overflow
    )

  async def rules(self, *, refetch: bool = False) -> Rules:
    """Tick, step, smallest notional, standard fee rates, and whether the market takes
    new positions now (`api`): it is listed and its session is open.

    `min_value` is the smallest order at the lowest leverage: an opening order also
    needs `minCollateralUsd` of collateral. `fees` leaves out the fee floor (a position
    under `minPositionSizeUsd` pays as if it were that size) and half of `spreadRate`,
    which every fill pays."""
    row = await self.shared.market(self.symbol, refetch=refetch)
    fees = row['fees']
    return Rules(
      fee_asset=COLLATERAL,
      tick_size=Decimal(1).scaleb(-row['pricePrecision']),
      step_size=Decimal(1).scaleb(-row['sizePrecision']),
      min_value=row['minPositionUsd'],
      # One rate per role has no room for a close that costs another one.
      fees=Fees.symmetric(maker=fees['openFeeRate'], taker=fees['openFeeRate'])
      if fees['openFeeRate'] == fees['closeFeeRate']
      else None,
      api=listed(row) and row['isOpen'],
      details=row,
    )

  async def fees(self, *, refetch: bool = False) -> Fees:
    """The trader's rates: the market's, times the trader's fee tier where it applies."""
    return await account.fees(self.shared, self.symbol, refetch=refetch)

  def candles(
    self, interval: CandleInterval, start: datetime, end: datetime
  ) -> PaginatedResponse[Candle]:
    """Not supported: gTrade's candles are of the mark price."""
    raise NotImplementedError(NO_CANDLES)

  async def query_order(self, id: str) -> OrderState | None:
    """Look an order up by id, open or done."""
    return await lookup.query_order(self.shared, self.symbol, id)

  async def open_orders(self) -> Sequence[OrderState]:
    """The trader's pending and resting orders on the market."""
    return await lookup.open_orders(self.shared, self.symbol)

  def random_client_order_id(self) -> str:
    """A fresh client order id: 32 hexadecimal digits."""
    return prepare.random_client_order_id()

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    """Send a market order: it closes the opposite position if there is one, else opens
    at the leverage `set_leverage` set.

    Raises:
      NotImplementedError: The order is not a `MARKET` one.
      LeverageNotSet: The order opens, and no leverage was set.
      OrderRejected: The venue or the node refused the order; nothing was sent.
      NetworkError: Whether the order was placed is unknown; it may still fill.
    """
    response = await orders.place_order(
      self.shared, self.symbol, order, settings=settings.get('gtrade', {})
    )
    # Unlike its id, an order's hash is never another one's.
    hash = response.details['transaction']
    return await wait_final(response, lambda: inactive_fill(self, hash), confirm)

  async def replace_order(
    self, id: str, order: Order, *, settings: Settings = {}
  ) -> OrderResponse:
    """Not supported: only market orders are placed."""
    raise NotImplementedError(NO_REPLACE)

  async def replace_orders(
    self, orders: Sequence[tuple[str, Order]], *, settings: Settings = {}
  ) -> Sequence[OrderResponse | Exception]:
    """Not supported: only market orders are placed."""
    raise NotImplementedError(NO_REPLACE)

  async def cancel_order(self, id: str, *, settings: Settings = {}) -> Any:
    """Cancel a resting order by id.

    Raises:
      OrderNotFound: The order is unknown or done.
    """
    return await orders.cancel_order(self.shared, id)

  async def cancel_open_orders(self, *, settings: Settings = {}) -> Any:
    """Cancel every resting order on the market. When a cancel fails the others are still
    tried, and then its error is raised.

    A market order is left alone: the venue cancels none that is pending, and does not
    list one that timed out. `cancel_order` gets that one's collateral back."""
    return await orders.cancel_open_orders(self.shared, self.symbol)

  def trades_history(self, start: datetime, end: datetime) -> PaginatedResponse[Trade]:
    """The trader's USDC fills, with their fees."""
    return PaginatedResponse(
      history.trades_history(self.shared, self.symbol, start, end)
    )

  def trades_stream(
    self,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Trade]]:
    """The trader's new USDC fills, with their fees."""
    return history.trades_stream(
      self.shared, self.symbol, queue_size=queue_size, overflow=overflow
    )

  async def perp_position(self, *, ttl: timedelta | None = None) -> PerpPosition:
    """The trader's open trades on the market, added up."""
    return await account.perp_position(self.shared, self.symbol, ttl=ttl)

  async def perp_collateral(self, *, ttl: timedelta | None = None) -> PerpCollateral:
    """Not supported: each trade is its own bucket, several can be open here, and the
    venue does not say what a trade's maintenance margin is."""
    raise NotImplementedError(NO_COLLATERAL)

  async def collateral_id(self) -> str:
    """The wallet's USDC, which funds new trades: `<account_id>:arbitrum-usdc`. It
    resolves to `GTradePerpExchange.perp_collateral`."""
    return f'{self.account_id}:{self.exchange_id}'

  async def leverage(self, *, ttl: timedelta | None = None) -> Decimal:
    """The leverage `set_leverage` set: each order carries one, and the venue has no
    setting to read.

    Raises:
      LeverageNotSet: None was set since this client started.
    """
    return account.leverage(self.shared, self.symbol)

  async def set_leverage(self, leverage: Decimal):
    """Set the leverage this client opens at, in memory: set it again after a restart.

    Raises:
      ValueError: The market does not take it, or it has more than three decimals.
    """
    await account.set_leverage(self.shared, self.symbol, leverage)
    log.info('%s: leverage set to %s', self.id, leverage)

  async def available_notional(self, *, ttl: timedelta | None = None) -> Decimal:
    """What the wallet's USDC can open: the balance the venue may spend, times the
    leverage.

    Raises:
      LeverageNotSet: No leverage was set.
    """
    return await account.available_notional(self.shared, self.symbol, ttl=ttl)

  async def remaining_position_limit(
    self, *, ttl: timedelta | None = POSITION_LIMIT_TTL
  ) -> RemainingPositionLimit:
    """What the venue's open-interest caps leave on each side."""
    return await account.remaining_position_limit(self.shared, self.symbol, ttl=ttl)

  async def index(self, *, settings: Settings = {}) -> Decimal:
    """The index price, which liquidations use.

    Raises:
      MissingData: The venue has no index price now.
    """
    price = (await self.shared.prices(ttl=None)).get(self.symbol)
    if price is None or price['index'] is None:
      raise MissingData(
        f'gTrade has no index price for {self.market_id}',
        market_id=self.market_id,
        field='index',
      )
    return price['index']

  async def next_funding(self, *, ttl: timedelta | None = None) -> NextFunding:
    """Not supported: funding has no settlements."""
    raise NotImplementedError(NO_FUNDING)

  def funding_rates(
    self, start: datetime | None = None, end: datetime | None = None
  ) -> PaginatedResponse[FundingRate]:
    """Not supported: funding has no settlements."""
    raise NotImplementedError(NO_FUNDING)

  def funding_payments(
    self, start: datetime, end: datetime
  ) -> PaginatedResponse[FundingPayment]:
    """Not supported: funding is charged with the rest of the P&L when a trade closes."""
    raise NotImplementedError(NO_FUNDING)
