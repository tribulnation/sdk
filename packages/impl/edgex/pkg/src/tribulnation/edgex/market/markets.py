"""The perpetual Market object; market ids are contract names (`BTCUSDC`)."""

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from typing_extensions import Any, AsyncContextManager, AsyncIterable, Sequence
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
from tribulnation.sdk.util import wait_final, whole_leverage

from ..core import COLLATERAL
from . import account, books, history, orders, stats
from .common import Public

log = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class EdgexPerpMarket(Public, PerpMarket):
  """A perpetual contract, margined and settled in USDC."""

  name: str
  """The contract name, e.g. `BTCUSDC`."""
  CANDLE_INTERVALS = history.CANDLE_INTERVALS

  @property
  def market_id(self) -> str:
    """The contract name."""
    return self.name

  @property
  def exchange_id(self) -> str:
    """The perpetual exchange."""
    return 'perp'

  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    """The REST book, at most 200 levels per side, with no timestamp: edgeX sends none.

    Args:
      levels: Keep at most this many levels per side.
      settings: Unused: edgeX has no depth settings.

    Raises:
      MissingData: edgeX has no book for the contract.
    """
    return await books.depth(self.shared, self.name, levels=levels)

  def depth_stream(
    self,
    *,
    levels: int | None = None,
    queue_size: int = 1,
    overflow: OverflowPolicy = 'latest',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Book]]:
    """Maintain the book, at most 200 levels per side, from edgeX's snapshot and updates;
    a missed update fails the stream with `NetworkError`. Books have no timestamp, so
    one that edgeX silently stopped updating looks like a quiet one.

    Args:
      levels: Keep at most this many levels per side; up to 15 subscribe to edgeX's
        15-level book.
      queue_size: Books buffered for this subscriber.
      overflow: What to do when the buffer is full.
      settings: Unused: edgeX has no depth settings.
    """
    return books.depth_stream(
      self.shared, self.name, levels=levels, queue_size=queue_size, overflow=overflow
    )

  async def rules(self, *, refetch: bool = False) -> Rules:
    """Tick, step, order size bounds, standard fees, and how far a limit price may be
    from the oracle price: a buy at most `rel_max_price` times it, a sell at least
    `rel_min_price` times it. `api` is whether the contract trades and can be opened;
    it stays true for the contracts edgeX does not display. Position limits, leverage
    and edgeX's flags are in `details`."""
    c = await self.shared.contract(self.name, refetch=refetch)
    return Rules(
      fee_asset=COLLATERAL,
      tick_size=c['tickSize'],
      step_size=c['stepSize'],
      fixed_min_qty=c['minOrderSize'],
      max_qty=c['maxOrderSize'],
      rel_min_price=1 - c['minOrderSellPriceRatio'],
      rel_max_price=1 + c['maxOrderBuyPriceRatio'],
      fees=Fees.symmetric(
        maker=c['defaultMakerFeeRate'], taker=c['defaultTakerFeeRate']
      ),
      api=c['enableTrade'] and c['enableOpenPosition'],
      details={
        'contract_id': c['contractId'],
        'enable_trade': c['enableTrade'],
        'enable_display': c['enableDisplay'],
        'enable_open_position': c['enableOpenPosition'],
        'max_position_size': c['maxPositionSize'],
        'max_market_position_size': c.get('maxMarketPositionSize'),
        'default_leverage': c['defaultLeverage'],
        'max_leverage': c['displayMaxLeverage'],
        'risk_tiers': c['riskTierList'],
      },
    )

  def candles(
    self, interval: CandleInterval, start: datetime, end: datetime
  ) -> PaginatedResponse[Candle]:
    """Trade candles opening in `[start, end)`, newest first, with base and USDC volume.
    edgeX serves closed candles only."""
    self.check_candles(interval, start, end)
    return PaginatedResponse(
      history.candles(self.shared, self.name, interval, start, end)
    )

  async def index(self, *, settings: Settings = {}) -> Decimal:
    """The contract's index price, from its own request."""
    return await stats.index(self.shared, self.name)

  async def next_funding(self, *, ttl: timedelta | None = None) -> NextFunding:
    """edgeX's forecast of the next funding rate, positive when longs pay, and when it
    settles, from every contract's tickers in one request. No premium is reported."""
    return await stats.next_funding(self.shared, self.name, ttl=ttl)

  def funding_rates(
    self, start: datetime | None = None, end: datetime | None = None
  ) -> PaginatedResponse[FundingRate]:
    """Settled rates, newest first, with inclusive bounds; positive when longs pay."""
    return PaginatedResponse(history.funding_rates(self.shared, self.name, start, end))

  def random_client_order_id(self) -> str:
    """A random integer below `2^63`, in decimal, sent as the `clientOrderId`."""
    return orders.random_client_order_id()

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    """Sign and send one limit order at `price`.

    `LIMIT` rests for 22 days, since edgeX has no order without an expiry, `POST_ONLY`
    only adds liquidity, and `MARKET` is immediate-or-cancel. edgeX's own market order
    is never used: it may fill at any price.
    `settings={'edgex': {'reduce_only': True}}` only reduces the position.

    edgeX refuses a price too far from the oracle price, a `MARKET` one included, rather
    than bringing it within range: see `rules().rel_max_price` and `rel_min_price`.

    Acceptance is asynchronous, so `filled_qty` is `None` without `confirm`. A `POST_ONLY`
    order that would cross and a `MARKET` one that matches nothing are expected to be
    accepted, then end cancelled, without raising `OrderRejected`. `confirm` polls until
    the order is final and all it matched has settled.

    A lost answer is logged as a warning with the client order id. After one, after a
    refusal not known to be final, or after a cancelled `confirm` or batch, no later
    refusal of that id is `OrderRejected`. Within one call, a retry sends the identical request.
    **If you retry the call itself, `Context.retried()` included, pass a
    `client_order_id`**: without one each run makes a new id and can place a second
    order.

    Raises:
      AuthError: The client has no signer key.
      ValueError: The size is zero, the price is not positive, either is off-grid, or
        edgeX has no such setting.
      OrderRejected: edgeX refused the order for good: nothing rests.
      OpenInterestCapped: The contract is at its open-interest cap, where edgeX only
        accepts `reduce_only` orders.
    """
    contract = await self.shared.contract(self.name)
    response = await orders.place_order(
      self.shared, contract, order, settings.get('edgex', {})
    )
    try:
      return await wait_final(
        response,
        lambda: orders.settled_fill(self.shared, contract, response.id),
        confirm,
      )
    except asyncio.CancelledError:
      log.warning(
        '%s: cancelled confirming order %s, which is placed', self.id, response.id
      )
      if client_id := order.get('client_order_id'):
        self.shared.uncertain.add(client_id)
      raise

  async def place_orders(
    self,
    orders: Sequence[Order],
    *,
    settings: Settings = {},
    confirm: timedelta | None = None,
  ) -> Sequence[OrderResponse | Exception]:
    """Place several orders at once, each as `place_order` does. Cancelling the call
    loses every answer, so it leaves all their client ids uncertain."""
    try:
      return await super().place_orders(orders, settings=settings, confirm=confirm)
    except asyncio.CancelledError:
      ids = [id for order in orders if (id := order.get('client_order_id'))]
      self.shared.uncertain.update(ids)
      log.warning(
        '%s: cancelled placing %s orders, which may be placed; their client ids: %s',
        self.id,
        len(orders),
        ids,
      )
      raise

  async def query_order(self, id: str) -> OrderState | None:
    """Look an order up, open or closed. A new one may be unknown for a moment.
    `filled_qty` can still grow just after `active` turns false, while matched size
    settles: use `confirm` to wait for it.

    Raises:
      MissingData: edgeX did not send how much filled.
    """
    return await orders.query_order(
      self.shared, await self.shared.contract(self.name), id
    )

  async def open_orders(self) -> Sequence[OrderState]:
    """The active `LIMIT` orders; stops and take-profits are left out."""
    return await orders.open_orders(self.shared, await self.shared.contract(self.name))

  async def cancel_order(self, id: str, *, settings: Settings = {}) -> Any:
    """Cancel an order. The cancel may still be in progress when this returns, so a fill
    can follow it: for a moment, `replace_order` can have both orders fill.

    Raises:
      OrderNotFound: The order no longer rests.
      ApiError: The order was not cancelled, or edgeX did not say.
    """
    return await orders.cancel_orders(self.shared, [id])

  async def cancel_orders(self, ids: Sequence[str], *, settings: Settings = {}) -> Any:
    """Cancel orders in one request; see `cancel_order`.

    Raises:
      OrderNotFound: The orders that were not cancelled no longer rest.
      ApiError: Another order was not cancelled, or edgeX did not say.
    """
    return await orders.cancel_orders(self.shared, ids)

  async def replace_orders(
    self, orders: Sequence[tuple[str, Order]], *, settings: Settings = {}
  ) -> Sequence[OrderResponse | Exception]:
    """Replace several orders at once, each as `replace_order` does. Cancelling the call
    loses every answer, so it leaves all the new client ids uncertain."""
    try:
      return await super().replace_orders(orders, settings=settings)
    except asyncio.CancelledError:
      ids = [id for _, order in orders if (id := order.get('client_order_id'))]
      self.shared.uncertain.update(ids)
      log.warning(
        '%s: cancelled replacing %s orders, which may be placed; their client ids: %s',
        self.id,
        len(orders),
        ids,
      )
      raise

  async def cancel_open_orders(self, *, settings: Settings = {}) -> Any:
    """Cancel the orders `open_orders` lists, in one request.

    Raises:
      ApiError: An order that may still rest was not cancelled.
    """
    return await orders.cancel_open_orders(
      self.shared, await self.shared.contract(self.name)
    )

  def trades_history(self, start: datetime, end: datetime) -> PaginatedResponse[Trade]:
    """Personal fills, liquidations included, with inclusive bounds and fees in USDC.
    Fills that failed to settle are logged and left out."""
    return PaginatedResponse(history.trades_history(self.shared, self.name, start, end))

  def trades_stream(
    self,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Trade]]:
    """The account's new fills on the contract, each once. Entering waits until the
    stream is live, so no fill of an order placed after is missed.

    After a drop, which raises `NetworkError`, edgeX does not send what filled
    meanwhile: subscribe again, then read `trades_history` from the last fill. A fill
    can appear in both: match them by `Trade.id`.

    Args:
      queue_size: Fills buffered for this subscriber, every contract's included.
      overflow: What to do when the buffer is full.
      settings: Unused: edgeX has no trades settings.
    """
    return history.trades_stream(
      self.shared, self.name, queue_size=queue_size, overflow=overflow
    )

  def funding_payments(
    self, start: datetime, end: datetime
  ) -> PaginatedResponse[FundingPayment]:
    """Funding settled on the contract, with inclusive bounds, in USDC, negative when
    paid."""
    return PaginatedResponse(
      history.funding_payments(self.shared, self.name, start, end)
    )

  async def fees(self, *, refetch: bool = False) -> Fees:
    """The account's maker and taker rates on the contract.

    Raises:
      MissingData: edgeX reports no rate for the account.
      NotImplementedError: The account has a fee discount.
    """
    contract = await self.shared.contract(self.name)
    return account.fees(await self.shared.asset(ttl=None), contract)

  async def perp_position(self, *, ttl: timedelta | None = None) -> PerpPosition:
    """The signed position, its entry price and edgeX's liquidation price, from the one
    account read all markets share for `ttl`."""
    contract = await self.shared.contract(self.name)
    return account.perp_position(await self.shared.asset(ttl=ttl), contract)

  async def perp_collateral(self, *, ttl: timedelta | None = None) -> PerpCollateral:
    """The account's one cross pool, whatever the contract. What open orders hold lowers
    `free_collateral` but is not in `initial_margin`; `leverage` is 0 without equity.

    Raises:
      NotImplementedError: The contract, or any open position, is isolated.
    """
    contract = await self.shared.contract(self.name)
    return account.perp_collateral(await self.shared.asset(ttl=ttl), contract)

  async def collateral_id(self) -> str:
    """The account's one cross pool, `<account_id>:perp`, for every contract."""
    return f'{self.account_id}:{self.exchange_id}'

  async def leverage(self, *, ttl: timedelta | None = None) -> Decimal:
    """The leverage the account opens at: the contract's setting, else the account's,
    else the contract's default, within the contract's and the account's maximums."""
    contract = await self.shared.contract(self.name)
    return account.leverage(await self.shared.asset(ttl=ttl), contract)

  async def set_leverage(self, leverage: Decimal):
    """Set the account's leverage on the contract; its margin mode stays. Set it before
    trading: edgeX refuses it while orders are open.

    Raises:
      ValueError: `leverage` is not a positive whole number, or is above the contract's
        maximum.
    """
    value = whole_leverage(leverage)
    contract = await self.shared.contract(self.name)
    maximum = contract['riskTierList'][0]['maxLeverage']
    if value > maximum:
      raise ValueError(f'edgeX {self.name}: leverage {value} is above {maximum}')
    try:
      await self.shared.call(
        lambda: self.shared.client.account.update_leverage(
          contract_id=contract['contractId'], leverage=str(value)
        )
      )
    finally:  # a lost answer may have changed it
      self.shared.reads.forget(('asset',))
    log.info('%s: leverage set to %s', self.id, value)

  async def remaining_position_limit(
    self, *, ttl: timedelta | None = POSITION_LIMIT_TTL
  ) -> RemainingPositionLimit:
    """The room left under the risk tiers at the account's leverage and under the
    contract's maximum position, at the mark. edgeX also caps open interest, but does
    not publish the cap, so an order within this room can still be refused.

    Raises:
      MissingData: edgeX has no ticker for the contract.
    """
    contract = await self.shared.contract(self.name)
    asset = await self.shared.asset(ttl=ttl)
    ticker = await stats.rest_ticker(self.shared, contract, ttl=ttl, field='markPrice')
    return account.remaining_position_limit(asset, contract, mark=ticker['markPrice'])
