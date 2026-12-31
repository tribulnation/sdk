"""The perpetual Market object; market ids are the venue's market names (`BTC-USD`)."""

import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass
import asyncio
from datetime import datetime, timedelta
from decimal import Decimal

from typing_extensions import (
  Any,
  AsyncContextManager,
  AsyncIterable,
  ClassVar,
  Sequence,
)
from tribulnation.sdk.core import NotSupported, OverflowPolicy, PaginatedResponse
from tribulnation.sdk.util import inactive_fill, wait_final
from tribulnation.sdk.market import (
  POSITION_LIMIT_TTL,
  Book,
  Candle,
  CandleInterval,
  Collateral,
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

from ..core import FUNDING_INTERVAL
from . import account, books, history, orders
from .common import Public

log = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class ExtendedPerpMarket(Public, PerpMarket):
  """A perpetual market, margined and settled in the sub-account's collateral (`USD`)."""

  name: str
  """The venue's market name, e.g. `BTC-USD`."""
  CANDLE_INTERVALS = history.CANDLE_INTERVALS
  COMPOSES_MARGIN: ClassVar[bool] = True
  MARGIN_TURNS_AROUND: ClassVar[bool] = True

  @property
  def market_id(self) -> str:
    """The venue's market name."""
    return self.name

  @property
  def exchange_id(self) -> str:
    """The perpetual exchange."""
    return 'perp'

  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    """The whole aggregated REST book, with no timestamp.

    On an RFQ market it is indicative, not executable: it is derived from the market
    makers' quotes, and an order may fill at a worse price, up to its own `price`.

    Args:
      levels: Keep at most this many levels per side.
      settings: Unused: Extended has no depth settings.

    Raises:
      MissingData: The venue has no book for the market (an inactive market).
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
    """Maintain the full book (indicative on an RFQ market) from the venue's snapshot,
    100 ms deltas and minute snapshots; a `seq` gap fails the stream. `levels=1`
    reads the best bid and ask instead, sent up to every 10 ms. Consumers of one market
    and feed share a single upstream subscription, each a connection of its own.

    Args:
      levels: Keep at most this many levels per side.
      queue_size: Books buffered for this subscriber.
      overflow: What to do when the buffer is full.
      settings: Unused: Extended has no depth settings.
    """
    return books.depth_stream(
      self.shared, self.name, levels=levels, queue_size=queue_size, overflow=overflow
    )

  @asynccontextmanager
  async def estimated_depth_stream(self):
    """As `Market.estimated_depth_stream`, except on RFQ markets.

    Raises:
      NotImplementedError: An RFQ market, whose book is indicative.
    """
    if (await self.shared.perp(self.name))['isRfq']:
      raise NotImplementedError(f'Depth is indicative, not estimated: {self.id}')
    async with super().estimated_depth_stream() as depths:
      yield depths

  async def rules(self, *, refetch: bool = False) -> Rules:
    """Tick, step and minimum size from `tradingConfig`, and the side-specific price
    band against the mark price: a buy may not exceed mark x (1 + `limitPriceCap`), a
    sell may not go below mark x (1 - `limitPriceFloor`). No standard fee schedule is
    published (`fees` is `None`). `api` is whether the market is `ACTIVE` and within its
    trading hours; the rules are cached, so `refetch` to follow a market that closes or
    reopens.
    Value caps, leverage cap and trading hours stay in `details`."""
    m = await self.shared.perp(self.name, refetch=refetch)
    config = m['tradingConfig']
    return Rules(
      fee_asset=m['collateralAssetName'],
      tick_size=config['minPriceChange'],
      step_size=config['minOrderSizeChange'],
      fixed_min_qty=config['minOrderSize'],
      rel_min_price=1 - config['limitPriceFloor'],
      rel_max_price=1 + config['limitPriceCap'],
      fees=None,
      api=m['status'] == 'ACTIVE' and not m.get('isOffHours', False),
      details={
        'status': m['status'],
        'is_rfq': m['isRfq'],
        'trading_hours': m.get('tradingHours'),
        'max_market_order_value': config['maxMarketOrderValue'],
        'max_limit_order_value': config['maxLimitOrderValue'],
        'max_position_value': config['maxPositionValue'],
        'max_leverage': config['maxLeverage'],
        'max_num_orders': config['maxNumOrders'],
      },
    )

  async def fees(self, *, refetch: bool = False) -> Fees:
    """The sub-account's maker and taker rates on the market, the same for buys and
    sells. The venue charges an RFQ market's orders the taker rate, even resting."""
    rows = await self.shared.call(lambda: self.shared.client.account.fees([self.name]))
    for row in rows:
      if row['market'] == self.name:
        return Fees.symmetric(maker=row['makerFeeRate'], taker=row['takerFeeRate'])
    raise ValueError(f'Extended returned no fee rates for {self.name}')

  def candles(
    self, interval: CandleInterval, start: datetime, end: datetime
  ) -> PaginatedResponse[Candle]:
    """Trade candles opening in `[start, end)`, newest first; volume in the base asset,
    no quote volume or trade count."""
    self.check_candles(interval, start, end)
    return PaginatedResponse(
      history.candles(self.shared, self.name, interval, start, end)
    )

  async def query_order(self, id: str) -> OrderState | None:
    """Look an order up by Extended id, open or closed."""
    return await orders.query_order(self.shared, self.name, id)

  async def open_orders(self) -> Sequence[OrderState]:
    """The market's open `LIMIT` orders; conditional, TP/SL and TWAP orders are left
    out."""
    return await orders.open_orders(self.shared, self.name)

  def random_client_order_id(self) -> str:
    """32 random hex digits, sent as the order's `externalId`."""
    return orders.random_client_order_id()

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    """Sign and send an order; RFQ markets go through the RFQ endpoint.

    See `orders.place_order` for the mapping.
    `settings={'extended': {'time_in_force': 'IOC'}}` sends a LIMIT order
    immediate-or-cancel. `confirm` as in `Market.place_order`: acceptance carries no
    execution, so the order is polled with `query_order` until it is no longer active
    (`FILLED`, `CANCELLED`, `REJECTED` or `EXPIRED`). An order the matching engine
    refuses after acceptance confirms with its fill, `0` when nothing matched, rather
    than raising `OrderRejected`. Allow `confirm` at least 3 s: an RFQ `MARKET` order
    takes up to 1.1 s to be final, and polling adds to it.

    Raises:
      AuthError: The client cannot sign (no Stark private key).
      ValueError: Zero size, non-positive or off-grid price or size, `POST_ONLY` on an
        RFQ market, or `time_in_force` set on a MARKET or POST_ONLY order.
      OrderRejected: The venue refused the order with an error code: nothing rests.
    """
    row = await self.shared.perp(self.name)
    response = await orders.place_order(
      self.shared, row, order, settings.get('extended', {})
    )
    return await wait_final(response, lambda: inactive_fill(self, response.id), confirm)

  async def cancel_order(self, id: str, *, settings: Settings = {}) -> Any:
    """Cancel by Extended id; cancellation is asynchronous."""
    return await orders.cancel_order(self.shared, id)

  async def cancel_orders(self, ids: Sequence[str], *, settings: Settings = {}) -> Any:
    """Cancel by Extended ids, in one mass-cancel request."""
    return await orders.cancel_orders(self.shared, ids)

  async def cancel_open_orders(self, *, settings: Settings = {}) -> Any:
    """Cancel the orders `open_orders` lists, in one mass-cancel request."""
    return await orders.cancel_open_orders(self.shared, self.name)

  def trades_history(self, start: datetime, end: datetime) -> PaginatedResponse[Trade]:
    """Personal fills, newest first, with fees in the collateral asset."""
    return PaginatedResponse(history.trades_history(self.shared, self.name, start, end))

  def trades_stream(
    self,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Trade]]:
    """The account's new fills on this market, from the private account stream."""
    return history.trades_stream(
      self.shared, self.name, queue_size=queue_size, overflow=overflow
    )

  async def perp_position(self, *, ttl: timedelta | None = None) -> PerpPosition:
    """The signed position and entry price, from the read of every position."""
    return account.perp_position(await self.shared.positions(ttl=ttl), self.name)

  async def perp_collateral(self, *, ttl: timedelta | None = None) -> PerpCollateral:
    """The sub-account's one cross bucket, whatever the market."""
    return account.bucket(await self.shared.balance(ttl=ttl))

  async def collateral_id(self) -> str:
    """The sub-account's one cross pool, `<account_id>:perp`, for every market.

    The account is unified: spot holdings back perpetual margin, and spot buy orders
    reserve the same collateral (typed-extended `Balance`: `equity` adds `spotEquity`,
    the haircut `equityContribution` of each spot balance, and
    `collateralReservedForSpotOrders` is held out of `availableForTrade`). But what new
    orders spend is the pool's `availableForTrade`, not the `USD` row of
    `/user/spot/balances`, which leaves out unrealised PnL, spot equity and margin.
    So the ID names the pool, which `TradingMarkets.collateral` resolves to
    `perp_collateral()`, rather than a `spot:USD` balance; this adapter serves no spot
    exchange to resolve one either. A spot exchange added later must give its `USD`
    quote this same ID (ADR 0051).
    """
    return f'{self.account_id}:{self.exchange_id}'

  async def remaining_position_limit(
    self, *, ttl: timedelta | None = POSITION_LIMIT_TTL
  ) -> RemainingPositionLimit:
    """The margin schedule's position-value cap at the account's leverage (bounded by
    `maxPositionValue`) less the position held in each direction, and the room left
    under the market's `openInterestLimit` for both directions (`account`).

    Resting and triggered orders, which Extended counts against the cap too, are not
    subtracted. Reads every market's live statistics, every position and every
    leverage setting, each in one request shared by all markets for `ttl` (ADR 0069).

    Raises:
      ValueError: The venue reports no leverage for the market.
    """
    market, rows, leverage = await asyncio.gather(
      self.shared.live_market(self.name, ttl=ttl),
      self.shared.positions(ttl=ttl),
      self.shared.market_leverage(self.name, ttl=ttl),
    )
    return account.remaining_position_limit(market, rows, leverage=leverage)

  async def margin_funding(self, *, ttl: timedelta | None) -> Collateral:
    """The sub-account's one cross pool, for `margin()`.

    The venue checks a market order at its own price: the best ask plus 0.5% to buy, the
    best bid less 0.5% to sell (the mark plus or less 0.5% on an RFQ market). Size one with
    that price.

    Raises:
      NotSupported: The market does not take every order now, or the sub-account only takes
        reduce-only ones.
    """
    market, balance = await asyncio.gather(
      self.shared.live_market(self.name, ttl=ttl), self.shared.balance(ttl=ttl)
    )
    if (reason := account.refusal(market, balance)) is not None:
      raise NotSupported(f'A margin snapshot of {self.id} is not supported: {reason}')
    return account.bucket(balance)

  async def margin_limits(self, *, ttl: timedelta | None) -> RemainingPositionLimit:
    """`remaining_position_limit()` less what open orders may add to the position, and no
    more than one order may be worth, for `margin()`.

    Raises:
      NotSupported: The position is worth more than one order may be.
    """
    market, rows, orders, limits = await asyncio.gather(
      self.shared.live_market(self.name, ttl=ttl),
      self.shared.positions(ttl=ttl),
      self.shared.open_orders(ttl=ttl),
      self.remaining_position_limit(ttl=ttl),
    )
    room = account.order_room(market, rows, orders, limits)
    if room is None:
      raise NotSupported(
        f'A margin snapshot of {self.id} is not supported: one order cannot close the '
        'position'
      )
    return room

  async def margin_mark(self, *, ttl: timedelta | None) -> Decimal:
    """The mark price, from the read of every market that the limits use."""
    market = await self.shared.live_market(self.name, ttl=ttl)
    return market['marketStats']['markPrice']

  async def leverage(self, *, ttl: timedelta | None = None) -> Decimal:
    """The sub-account's leverage setting on the market (the venue default until
    changed), from the read of every market's, shared for the caller's `ttl`."""
    return await self.shared.market_leverage(self.name, ttl=ttl)

  async def set_leverage(self, leverage: Decimal):
    """Set the sub-account's leverage on the market (`PATCH /user/leverage`).

    Extended margins every perpetual in the sub-account's one cross pool, so there is
    no margin mode to keep. The value is sent exactly as given: the venue takes a
    decimal, so a fractional leverage is not refused here. The venue refuses a leverage
    whose maximum position value the open position and orders exceed, or whose extra
    margin the available balance does not cover. The shared leverage read is dropped,
    so the next `leverage()` asks the venue.

    Raises:
      ValueError: `leverage` is not a positive finite number.
    """
    if not (leverage.is_finite() and leverage > 0):
      raise ValueError(f'Leverage must be positive, got {leverage}')
    name = self.name
    await self.shared.call(
      lambda: self.shared.client.account.update_leverage(name, leverage=leverage)
    )
    self.shared.reads.forget(('leverage',))
    # What a held position leaves free depends on it.
    self.shared.reads.forget(('balance',))
    log.info('%s: leverage set to %s', self.id, leverage)

  async def index(self, *, settings: Settings = {}) -> Decimal:
    """The market's index price, fresh from `info.markets`."""
    return (await self.shared.fresh(self.name))['marketStats']['indexPrice']

  async def next_funding(self, *, ttl: timedelta | None = None) -> NextFunding:
    """The venue's one-minute estimate of the next hourly rate (a fraction, positive
    when longs pay) and its payment time. No premium is reported."""
    stats = (await self.shared.fresh(self.name))['marketStats']
    return NextFunding(
      rate=stats['fundingRate'],
      time=stats['nextFundingRate'],
      interval=FUNDING_INTERVAL,
    )

  def funding_rates(
    self, start: datetime | None = None, end: datetime | None = None
  ) -> PaginatedResponse[FundingRate]:
    """Applied hourly rates, newest first, with inclusive bounds."""
    return PaginatedResponse(history.funding_rates(self.shared, self.name, start, end))

  def funding_payments(
    self, start: datetime, end: datetime
  ) -> PaginatedResponse[FundingPayment]:
    """The sub-account's hourly funding payments on the market, with inclusive bounds,
    positive when received, in the collateral asset (`USD`).

    Raises:
      ValueError: A bound is not timezone-aware.
    """
    return PaginatedResponse(
      history.funding_payments(self.shared, self.name, start, end)
    )
