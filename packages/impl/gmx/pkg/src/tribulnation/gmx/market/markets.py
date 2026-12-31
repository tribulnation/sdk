"""The perpetual Market object."""

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from typing_extensions import (
  Any,
  AsyncContextManager,
  AsyncIterable,
  Sequence,
  TypedDict,
)
from typed_gmx.api.markets.config import MarketConfig
from typed_gmx.api.markets.list import Market
from typed_gmx.api.markets.tickers import MarketTicker
from tribulnation.sdk.core import OverflowPolicy, PaginatedResponse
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

from ..core import MARKETS_TTL
from ..network import USD_DECIMALS, scaled
from . import account, cancels, depth, history, orders, states
from .common import Public

NO_FUNDING = 'GMX funding accrues every second, at a different rate on each side'
NO_REPLACE = 'GMX orders cannot be replaced here: only market orders are placed'

log = logging.getLogger(__name__)


class Details(TypedDict):
  """`Rules.details`: GMX's own rows, in its units."""

  market: Market
  config: MarketConfig
  """Has the two position fees: `positionFeeFactorForBalanceWasImproved` and
  `...NotImproved`."""
  ticker: MarketTicker | None
  """Has the funding and borrowing rates of each side, per hour. `None` when GMX left the
  market out."""


@dataclass(frozen=True, kw_only=True)
class GMXPerpMarket(Public, PerpMarket):
  """A perpetual whose pool has USDC as its short token, margined in it."""

  market_token: str
  """The address of the pool's market token, checksummed: GMX's own ID of the market. Its
  name is in `rules().details`."""
  ESTIMATE_FEEDS = ()

  @property
  def market_id(self) -> str:
    """The exchange and the market token's address, `arbitrum-usdc:0x…`."""
    return self.shared.market_id(self.market_token)

  @property
  def exchange_id(self) -> str:
    """The chain and collateral, `arbitrum-usdc`."""
    return self.shared.network.exchange_id

  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    """The prices an opening order would fill at now, by size: indicative, since GMX has
    no order book. `Book.market_buy_price` and `market_sell_price` give the fill price of
    a size, before fees.

    The order executes seconds later, at the oracle price of then. A close can get another
    price. A side ends where the room to open does, and counts liquidity that GMX may not
    give every account.

    Raises:
      NotSupported: On the testnet, which has no book.
    """
    return await depth.depth(self.shared, self.market_token, levels=levels)

  def depth_stream(
    self,
    *,
    levels: int | None = None,
    queue_size: int = 1,
    overflow: OverflowPolicy = 'latest',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Book]]:
    """The book of `depth`, about once a second; it can repeat. GMX closes the connection
    every 12 to 18 minutes, and the stream goes on over a new one: it only ends after a
    minute without any. GMX allows 64 markets at a time.

    Raises:
      NotSupported: On the testnet, which has no book.
    """
    return depth.depth_stream(
      self.shared,
      self.market_token,
      levels=levels,
      queue_size=queue_size,
      overflow=overflow,
    )

  async def rules(self, *, refetch: bool = False) -> Rules:
    """Tick, step, smallest position, and whether the market takes orders now (`api`): it
    is listed, not disabled, and its session is not closed. At most a minute old.

    The tick and the step are the smallest units of GMX's contracts. An order is sized in
    USD, so it fills close to its quantity. `fees` is `None`: an order pays one rate when
    it makes longs and shorts more even, and a higher one otherwise. `details` has both,
    and the funding and borrowing rates of each side."""
    ttl = None if refetch else MARKETS_TTL
    listing, tickers, closed = await asyncio.gather(
      self.shared.market(self.market_token, refetch=refetch),
      self.shared.tickers(ttl=ttl),
      self.shared.closed_markets(ttl=ttl),
    )
    details: Details = {
      'market': listing.market,
      'config': listing.config,
      'ticker': tickers.get(listing.address),
    }
    return Rules(
      fee_asset=self.shared.network.collateral,
      tick_size=Decimal(1).scaleb(listing.decimals - USD_DECIMALS),
      step_size=Decimal(1).scaleb(-listing.decimals),
      min_value=scaled(listing.market['minPositionSizeUsd'], USD_DECIMALS),
      api=listing.listed and listing.address not in closed,
      details=details,
    )

  async def index(self, *, settings: Settings = {}) -> Decimal:
    """The oracle price, which GMX also marks and liquidates positions at.

    Raises:
      MissingData: GMX has no price now.
    """
    pool, prices = await asyncio.gather(
      self.shared.pool(self.market_token), self.shared.prices()
    )
    price = prices.get(pool.index_token)
    if price is None:
      raise self.shared.missing(self.market_token, field='index')
    return pool.price((price['min'] + price['max']) // 2)

  async def remaining_position_limit(
    self, *, ttl: timedelta | None = POSITION_LIMIT_TTL
  ) -> RemainingPositionLimit:
    """What the pool's liquidity and the open-interest caps leave on each side, in USD:
    the same for every account.

    Raises:
      MissingData: GMX has no current figure.
    """
    listing, tickers = await asyncio.gather(
      self.shared.market(self.market_token), self.shared.tickers(ttl=ttl)
    )
    ticker = tickers.get(listing.address)
    if ticker is None:
      raise self.shared.missing(self.market_token, field='capacity')
    long, short = ticker['capacityLong'], ticker['capacityShort']
    if 'stale' in (long['marketDataStatus'], short['marketDataStatus']):
      raise self.shared.missing(self.market_token, field='capacity')
    return RemainingPositionLimit(
      long=scaled(long['availableLiquidity'], USD_DECIMALS),
      short=scaled(short['availableLiquidity'], USD_DECIMALS),
    )

  def candles(
    self, interval: CandleInterval, start: datetime, end: datetime
  ) -> PaginatedResponse[Candle]:
    """Not supported: GMX's candles are of the oracle price."""
    raise NotImplementedError('GMX candles are of the oracle price, not of trades')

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
    """Not supported: funding is charged when a position changes."""
    raise NotImplementedError(NO_FUNDING)

  async def query_order(self, id: str) -> OrderState | None:
    """An order by its id, GMX's order key, open or done; `None` when GMX has none. It can
    show as active for some seconds after it ended.

    One that reduces and was made elsewhere has the size it takes off the position while it
    is open, and what it filled after: 0 when it was cancelled."""
    return await states.query_order(self.shared, self.market_token, id=id)

  async def open_orders(self) -> Sequence[OrderState]:
    """The wallet's orders that wait or rest on the market, those placed elsewhere too. The
    price is the trigger of a limit or stop order."""
    return await states.open_orders(self.shared, self.market_token)

  def random_client_order_id(self) -> str:
    """A fresh client order id: 32 hexadecimal digits."""
    return orders.random_client_order_id()

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    """Send a market order: it closes the opposite position if there is one, without
    opening the other side, else opens at the leverage `set_leverage` set. It returns once
    the order is on the chain; the fill comes seconds later, and `confirm` waits for it.

    The same `client_order_id` with the same order looks for the first one, and never
    places a second, by either route. After `OrderRejected`, use a new one.

    `settings['gmx']['route']` is who puts it on the chain: GMX's API, or with `rpc` the
    wallet itself, through `rpc_url` and for ETH. A close by `rpc` asks nothing of the API.

    Raises:
      NotImplementedError: The order is not a `MARKET` one.
      ValueError: The order is malformed, or its client order id is another order's.
      LeverageNotSet: The order opens, and no leverage was set.
      OrderRejected: Nothing was sent, or GMX refused or cancelled the order: nothing
        filled.
      ApiError: An earlier order on the market is unresolved, a read failed, or GMX's
        prices are too old or too far off to size an open. Nothing was sent.
      AuthError, RateLimited: GMX refused a read or the order. Nothing was sent.
      NetworkError: Whether the order was placed is unknown, now or by an earlier call
        with its client order id; it may still fill.
    """
    return await orders.place_order(
      self.shared,
      self.market_token,
      order,
      settings=settings.get('gmx', {}),
      confirm=confirm,
    )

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
    """Cancel a limit or stop order, and wait until it is, which takes seconds. It costs a
    fee.

    Raises:
      OrderNotFound: The order is unknown or over, or executed before the cancel.
      BadRequest: It is a market order: GMX does not cancel one for 300 seconds, and
        executes or cancels it by itself.
      ApiError: The cancel was not sent, or GMX refused it, as it can for an order made
        seconds ago. The order may still be open: try again.
      NetworkError: GMX was not reached, or the order's end was not seen in 30 seconds: it
        may be cancelled, and may still execute.
    """
    route = orders.route_of(settings.get('gmx', {}))
    return await cancels.cancel_order(
      self.shared, self.market_token, id=id, route=route
    )

  async def cancel_open_orders(self, *, settings: Settings = {}) -> Any:
    """Cancel every limit and stop order on the market. When a cancel fails the others are
    still tried, and then its error is raised. A market order is left alone: it ends by
    itself."""
    route = orders.route_of(settings.get('gmx', {}))
    return await cancels.cancel_open_orders(self.shared, self.market_token, route=route)

  def trades_history(self, start: datetime, end: datetime) -> PaginatedResponse[Trade]:
    """The wallet's fills, liquidations included, newest first. The price includes the
    price impact. The fee is the position fee less a referral discount: borrowing and
    funding are in `details`, and what sending and executing the order cost is in none."""
    return PaginatedResponse(
      history.trades_history(self.shared, self.market_token, start=start, end=end)
    )

  def trades_stream(
    self,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Trade]]:
    """The wallet's new fills, seconds after each. GMX streams no account's trades, so its
    list is read every 2.5 seconds, once for all markets. A fill that GMX lists more than
    five minutes late is missed: `trades_history` has it."""
    return history.trades_stream(
      self.shared, self.market_token, queue_size=queue_size, overflow=overflow
    )

  async def fees(self, *, refetch: bool = False) -> Fees:
    """The market's higher position fee, on every fill: an order that makes longs and
    shorts more even pays less. Sending and executing an order costs a fixed amount more."""
    return await account.fees(self.shared, self.market_token, refetch=refetch)

  async def perp_position(self, *, ttl: timedelta | None = None) -> PerpPosition:
    """The wallet's position, at the average price of its fills. GMX's own entry price
    leaves the price impact out.

    Raises:
      NotImplementedError: A long and a short are open, or a position has another
        collateral than USDC.
    """
    return await account.perp_position(self.shared, self.market_token, ttl=ttl)

  async def perp_collateral(self, *, ttl: timedelta | None = None) -> PerpCollateral:
    """Not supported: each position has its own collateral."""
    raise NotImplementedError(
      'Each GMX position has its own collateral, liquidated on its own'
    )

  async def collateral_id(self) -> str:
    """The wallet's USDC, which pays for new orders: `<account_id>:arbitrum-usdc`. It
    resolves to `GMXPerpExchange.perp_collateral`."""
    return f'{self.account_id}:{self.exchange_id}'

  async def leverage(self, *, ttl: timedelta | None = None) -> Decimal:
    """The leverage `set_leverage` set: each order brings its collateral, and GMX has no
    setting to read.

    Raises:
      LeverageNotSet: None was set since this client started.
    """
    return account.leverage(self.shared, self.market_token)

  async def set_leverage(self, leverage: Decimal):
    """Set the leverage this client opens at, in memory: set it again after a restart.

    Raises:
      ValueError: The market does not take it.
    """
    await account.set_leverage(self.shared, self.market_token, leverage)
    log.info('%s: leverage set to %s', self.id, leverage)

  async def available_notional(self, *, ttl: timedelta | None = None) -> Decimal:
    """What the wallet's USDC can open at the leverage set, once `max_order_fee` is put
    aside for the order and for its close. `remaining_position_limit` has what the market
    can take.

    Raises:
      LeverageNotSet: No leverage was set.
    """
    return await account.available_notional(self.shared, self.market_token, ttl=ttl)
