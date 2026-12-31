"""Perpetual and spot Market objects; market ids are the venue's numeric `market_id`."""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
import asyncio

from typing_extensions import (
  Any,
  AsyncContextManager,
  AsyncIterable,
  ClassVar,
  Sequence,
)
from typed_lighter.tx.cancel_all_orders import (
  AbortScheduledCancelAll,
  ScheduleCancelAll,
)
from tribulnation.sdk.core import (
  ApiError,
  NotSupported,
  OverflowPolicy,
  PaginatedResponse,
)
from tribulnation.sdk.util import inactive_fill, wait_final
from tribulnation.sdk.market import (
  POSITION_LIMIT_TTL,
  Book,
  CancelAfter,
  Candle,
  CandleInterval,
  Collateral,
  Fees,
  FundingPayment,
  FundingRate,
  Market,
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
  SpotBalances,
  SpotMarket,
  SpotRules,
  Trade,
)

from ..core import FEE_TICK, USDC, percent
from .account import UNIFIED
from . import account, books, history, orders, resting, stats
from .common import Fee, Public

log = logging.getLogger(__name__)

MIN_SCHEDULE = timedelta(seconds=301)
"""Least `after` for a scheduled cancel-all: Lighter wants the time at least 5 minutes
ahead, plus 1 s for the request's latency."""


@dataclass(frozen=True, kw_only=True)
class MarketBase(Public, Market):
  """What perp and spot markets share: identity, books, orders, fills and fees."""

  market_index: int
  """The venue's market id."""
  CANDLE_INTERVALS = history.CANDLE_INTERVALS

  @property
  def market_id(self) -> str:
    """The venue's market id, as a decimal string."""
    return str(self.market_index)

  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    """The book from the top 250 resting orders per side, summed per price.

    REST has no top-of-book endpoint: with `lighter.depth_source = 'bbo'` the same
    snapshot is trimmed to 1 level per side, matching the stream's shape.

    Args:
      levels: Keep at most this many levels per side.
      settings: Venue settings; `lighter.depth_source` selects the shape.
    """
    source = books.depth_source(settings)
    return await books.depth(
      self.shared, self.market_index, levels=levels, source=source
    )

  def depth_stream(
    self,
    *,
    levels: int | None = None,
    queue_size: int = 1,
    overflow: OverflowPolicy = 'latest',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Book]]:
    """Stream books from the `lighter.depth_source` channel.

    Unset, it is `'bbo'` at `levels=1` and `'order_book'` otherwise. `'order_book'`
    maintains the full book from the snapshot and 50 ms deltas; `'bbo'` reads the
    `ticker` best bid/offer, pushed on every book nonce. Consumers of one market and
    source share a single upstream subscription.

    Args:
      levels: Keep at most this many levels per side.
      queue_size: Books buffered for this subscriber.
      overflow: What to do when the buffer is full.
      settings: Venue settings; `lighter.depth_source` selects the channel.

    Raises:
      ValueError: The source is unknown.
    """
    return books.depth_stream(
      self.shared,
      self.market_index,
      levels=levels,
      queue_size=queue_size,
      overflow=overflow,
      source=books.depth_source(settings, levels=levels),
    )

  async def fees(self, *, refetch: bool = False) -> Fees:
    """The account's current fee ticks (`account/limits`), the same for buys and sells
    and for perp and spot fills."""
    account_index = self.shared.private_index
    limits = await self.shared.call(
      lambda: self.shared.client.api.account.limits(account_index)
    )
    return Fees.symmetric(
      maker=limits['current_maker_fee_tick'] * FEE_TICK,
      taker=limits['current_taker_fee_tick'] * FEE_TICK,
    )

  def candles(
    self, interval: CandleInterval, start: datetime, end: datetime
  ) -> PaginatedResponse[Candle]:
    """Trade candles opening in `[start, end)`; zero volumes are omitted by the venue."""
    self.check_candles(interval, start, end)
    return PaginatedResponse(
      history.candles(self.shared, self.market_index, interval, start, end)
    )

  async def query_order(self, id: str) -> OrderState | None:
    """Look the order up by client index (active, or inactive within 24h)."""
    return await orders.query_order(self.shared, self.market_index, id)

  async def open_orders(self) -> Sequence[OrderState]:
    """The market's active orders."""
    return await orders.open_orders(self.shared, self.market_index)

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    """Place a limit, post-only or market order; the id is its client order index.

    The reply is the API server's acceptance, before execution, so `confirm` polls
    `query_order`. An IOC or `MARKET` order that matched nothing is cancelled, not
    refused, and confirms with a fill of `0`. Lighter indexes a finished order seconds
    after it leaves the active set, so confirming can take seconds.
    """
    response = await orders.place_order(
      self.shared, self.market_index, order, settings=settings
    )
    return await wait_final(response, lambda: inactive_fill(self, response.id), confirm)

  async def cancel_order(self, id: str, *, settings: Settings = {}) -> Any:
    """Cancel by client order index."""
    return await orders.cancel_order(self.shared, self.market_index, id)


@dataclass(frozen=True, kw_only=True)
class LighterPerpMarket(MarketBase, PerpMarket):
  """A perpetual market, settled in USDC."""

  COMPOSES_MARGIN: ClassVar[bool] = True
  MARGIN_TURNS_AROUND: ClassVar[bool] = True

  @property
  def exchange_id(self) -> str:
    """The perpetual exchange."""
    return 'perp'

  async def rules(self, *, refetch: bool = False) -> Rules:
    """Signing scales, order floors and the standard account's rates (zero)."""
    d = await self.shared.perp(self.market_index, refetch=refetch)
    maker = percent(d['maker_fee']) if d['is_maker_fee_enabled'] else Decimal(0)
    taker = percent(d['taker_fee']) if d['is_taker_fee_enabled'] else Decimal(0)
    return Rules(
      fee_asset=str(USDC),
      tick_size=Decimal(1).scaleb(-d['supported_price_decimals']),
      step_size=Decimal(1).scaleb(-d['supported_size_decimals']),
      fixed_min_qty=d['min_base_amount'],
      min_value=d['min_quote_amount'],
      fees=Fees.symmetric(maker=maker, taker=taker),
      api=d['status'] == 'active',
      details=d,
    )

  def trades_history(self, start: datetime, end: datetime) -> PaginatedResponse[Trade]:
    """Personal fills, with fees in USDC."""
    return PaginatedResponse(
      history.trades_history(
        self.shared, 'perp', self.market_index, start, end, fee=history.perp_fee
      )
    )

  def trades_stream(
    self,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Trade]]:
    """The account's new fills on this market."""
    return history.trades_stream(
      self.shared,
      self.market_index,
      fee=history.perp_fee,
      queue_size=queue_size,
      overflow=overflow,
    )

  async def cancel_open_orders(self, *, settings: Settings = {}) -> Any:
    """The venue's cancel-all, scoped to this market."""
    self.shared.require_api_key()
    market_index = self.market_index
    response = await self.shared.call(
      lambda: self.shared.client.tx.cancel_all_orders(
        {'mode': 'immediate', 'market_index': market_index}
      )
    )
    self.shared.batcher.quota.record(response)
    return response

  async def cancel_all_after(self, after: timedelta) -> CancelAfter:
    """Schedule the account's cancel-all (`ScheduledCancelAll`) `after` from now; `timedelta(0)` aborts it.

    Account-wide: when it fires, every open order of the account is cancelled, not only
    this market's. Lighter takes a time at least 5 minutes ahead (so `after` is at
    least `MIN_SCHEDULE`). Sent through the client's nonce manager, like the
    market's other transactions.

    Raises:
      BadRequest: `after` is below `MIN_SCHEDULE` (and not zero).
    """
    timer = CancelAfter.checked(after, scope='account', min_after=MIN_SCHEDULE)
    self.shared.require_api_key()
    cancel: ScheduleCancelAll | AbortScheduledCancelAll = (
      {'mode': 'abort'}
      if timer.deadline is None
      else {'mode': 'scheduled', 'cancel_at': timer.deadline}
    )
    response = await self.shared.call(
      lambda: self.shared.client.tx.cancel_all_orders(cancel)
    )
    self.shared.batcher.quota.record(response)
    return timer

  async def perp_position(self, *, ttl: timedelta | None = None) -> PerpPosition:
    """The signed position and average entry."""
    return account.perp_position(await self.shared.account(ttl=ttl), self.market_index)

  async def perp_collateral(self, *, ttl: timedelta | None = None) -> PerpCollateral:
    """This market's isolated bucket when its position is isolated, else cross."""
    acct, detail = await asyncio.gather(
      self.shared.account(ttl=ttl), self.shared.perp(self.market_index)
    )
    return account.market_bucket(acct, self.market_index, detail)

  async def leverage(self, *, ttl: timedelta | None = None) -> Decimal:
    """`1 / initial margin fraction`: the account's configured fraction for this
    market, else the market default (from the cached market details), read from the
    `/account` answer that positions and collateral share."""
    acct, detail = await asyncio.gather(
      self.shared.account(ttl=ttl), self.shared.perp(self.market_index)
    )
    return account.perp_leverage(acct, self.market_index, detail)

  async def set_leverage(self, leverage: Decimal):
    """Set the account's leverage here (`L2UpdateLeverage`), keeping the margin mode, or
    isolated on a market Lighter allows only isolated margin on.

    The venue takes an initial margin fraction in 1/10000 (`10_000 / leverage`), so
    only leverages dividing 10 000 are accepted (`3` is refused rather than rounded).
    The mode is isolated on an isolated-only market (`market_config.market_margin_mode`),
    else read fresh from `/account`: the position's, else cross. The transaction
    goes through the client's nonce manager like cancel-all, outside the order batcher
    (ADR 0057), and the shared `/account` answer is dropped so the next `leverage()`
    reads the new setting (also on a failure, whose outcome may be unknown). Acceptance is not execution: the sequencer may still reject
    it (for example, an open position's margin not covering the new fraction).

    Raises:
      ValueError: `leverage` is not a positive whole number, does not divide 10 000, or
        is above the market's maximum.
      AuthError: The client has no API key.
    """
    fraction = account.leverage_fraction(leverage)
    self.shared.require_api_key()
    market_index = self.market_index
    detail = await self.shared.perp(market_index)
    account.check_fraction(fraction, detail)
    acct = await self.shared.account(ttl=None)
    mode = account.margin_mode(acct, market_index, detail)
    try:
      response = await self.shared.call(
        lambda: self.shared.client.tx.update_leverage(
          market_index=market_index, initial_margin_fraction=fraction, margin_mode=mode
        )
      )
    finally:
      self.shared.reads.forget(('account', await self.shared.account_index()))
    self.shared.batcher.quota.record(response)
    log.info('%s: leverage set to %s', self.id, leverage)

  async def collateral_id(self) -> str:
    """USDC's spot ID `<account_id>:spot:3` on a unified account, where perps margin the
    spot USDC balance; the perpetual pool `<account_id>:perp` on a classic one.

    Isolated positions are funded from cross collateral, so they return the same ID.
    The account's mode is that of its last read, and is only asked for before the first.
    """
    index = await self.shared.account_index()
    if (mode := self.shared.trading_modes.get(index)) is None:
      mode = (await self.shared.account(ttl=None))['account_trading_mode']
      self.shared.trading_modes[index] = mode
    if mode == UNIFIED:
      return f'{self.account_id}:spot:{USDC}'
    else:
      return f'{self.account_id}:perp'

  async def available_notional(self, *, ttl: timedelta | None = None) -> Decimal:
    """Free cross collateral times `leverage()`. Kept over the mode-aware default:
    isolated positions are funded from cross collateral, not their own bucket. Both
    come from one `/account` answer."""
    acct, detail = await asyncio.gather(
      self.shared.account(ttl=ttl), self.shared.perp(self.market_index)
    )
    leverage = account.perp_leverage(acct, self.market_index, detail)
    return account.cross_free(acct) * leverage

  async def index(self, *, settings: Settings = {}) -> Decimal:
    """The market's index price, fresh from `orderBookDetails`."""
    market_index = self.market_index
    details = await self.shared.call(
      lambda: self.shared.client.api.markets.order_book_details(market_index)
    )
    rows = details['order_book_details'] or []
    if not rows:
      raise ApiError(f'Lighter returned no details for market {market_index}')
    return rows[0]['index_price']

  async def next_funding(self, *, ttl: timedelta | None = None) -> NextFunding:
    """The predicted rate of the next hourly settlement."""
    return await stats.next_funding(self.shared, self.market_index, ttl=ttl)

  async def remaining_position_limit(
    self, *, ttl: timedelta | None = POSITION_LIMIT_TTL
  ) -> RemainingPositionLimit:
    """The room left under the market's open-interest cap, both directions
    (`stats.open_interest_room`); `None` both ways on an uncapped market."""
    return await stats.remaining_position_limit(self.shared, self.market_index, ttl=ttl)

  async def margin_orders(self, *, ttl: timedelta | None):
    """Read the account's open orders, whose margin it does not report. Without an API key
    or an auth token they cannot be read, and `resting.margin_room` refuses an account with any."""
    if self.shared.client.account_index is not None:
      await self.shared.resting_orders(ttl=ttl)

  async def margin_funding(self, *, ttl: timedelta | None) -> Collateral:
    """The cross pool, for `margin()`, with what the open orders leave of it as free.

    Raises:
      NotSupported: The market does not take every order or is isolated, other assets than
        USDC back the account, it is below its initial margin, its leverage is above the
        market's maximum, or its open orders cannot be counted (`resting.margin_room`).
    """
    cached = await self.shared.perp(self.market_index)
    acct, _ = await asyncio.gather(
      self.shared.account(ttl=ttl), self.shared.refresh_details()
    )
    detail = await self.shared.perp(self.market_index)
    reason = account.perp_refusal(
      acct,
      self.market_index,
      detail,
      # `leverage()` may have read the details from before the refresh.
      leverage=max(
        account.perp_leverage(acct, self.market_index, d) for d in (cached, detail)
      ),
    )
    if reason is not None:
      raise NotSupported(f'A margin snapshot of {self.id} is not supported: {reason}')
    pool = account.cross_bucket(acct)
    room = await resting.margin_room(self.shared, self.market_index, acct, ttl=ttl)
    pool.free_collateral = room.free
    return pool

  async def margin_limits(self, *, ttl: timedelta | None) -> RemainingPositionLimit:
    """`remaining_position_limit()`, no more than one order may be worth, and no more than
    the open orders on that side leave margin for, for `margin()`.

    Raises:
      NotSupported: The position is worth more than one order may be, or the open orders
        cannot be counted (`resting.margin_room`).
    """
    acct, row, _ = await asyncio.gather(
      self.shared.account(ttl=ttl),
      stats.perp_row(self.shared, self.market_index, ttl=ttl),
      self.shared.refresh_details(),
    )
    detail = await self.shared.perp(self.market_index)
    room = await resting.margin_room(self.shared, self.market_index, acct, ttl=ttl)
    limits = room.limits(
      stats.open_interest_room(row),
      leverage=account.perp_leverage(acct, self.market_index, detail),
    )
    return account.order_room(acct, self.market_index, detail, limits)

  async def margin_mark(self, *, ttl: timedelta | None) -> Decimal:
    """The mark price, from the snapshot that the limits use."""
    return (await stats.perp_row(self.shared, self.market_index, ttl=ttl))['mark_price']

  def funding_rates(
    self, start: datetime | None = None, end: datetime | None = None
  ) -> PaginatedResponse[FundingRate]:
    """Hourly settlements, signed by the paying side (longs paying is positive)."""
    return PaginatedResponse(
      history.funding_rates(self.shared, self.market_index, start, end)
    )

  def funding_payments(
    self, start: datetime, end: datetime
  ) -> PaginatedResponse[FundingPayment]:
    """Personal funding payments, received-positive."""
    return PaginatedResponse(
      history.funding_payments(self.shared, self.market_index, start, end)
    )


@dataclass(frozen=True, kw_only=True)
class LighterSpotMarket(MarketBase, SpotMarket):
  """A spot market; fees are charged in the asset each fill delivers."""

  COMPOSES_MARGIN: ClassVar[bool] = True
  base_asset: int
  """The base asset id."""
  quote_asset: int
  """The quote asset id."""

  @property
  def exchange_id(self) -> str:
    """The spot exchange."""
    return 'spot'

  @property
  def fee(self) -> Fee:
    """Spot fees: in the base asset on buys, the quote asset on sells."""
    return history.spot_fee(lambda _: self.base_asset, lambda _: self.quote_asset)

  async def rules(self, *, refetch: bool = False) -> SpotRules:
    """Signing scales, order floors, the standard account's rates (zero) and the
    pair's asset ids. The fee asset depends on the fill (ADR 0028)."""
    d = await self.shared.spot(self.market_index, refetch=refetch)
    maker = percent(d['maker_fee']) if d['is_maker_fee_enabled'] else Decimal(0)
    taker = percent(d['taker_fee']) if d['is_taker_fee_enabled'] else Decimal(0)
    return SpotRules(
      base=str(self.base_asset),
      quote=str(self.quote_asset),
      fee_asset=None,
      tick_size=Decimal(1).scaleb(-d['supported_price_decimals']),
      step_size=Decimal(1).scaleb(-d['supported_size_decimals']),
      fixed_min_qty=d['min_base_amount'],
      min_value=d['min_quote_amount'],
      fees=Fees.symmetric(maker=maker, taker=taker),
      api=d['status'] == 'active',
      details=d,
    )

  def trades_history(self, start: datetime, end: datetime) -> PaginatedResponse[Trade]:
    """Personal fills, with fees in the received asset."""
    return PaginatedResponse(
      history.trades_history(
        self.shared, 'spot', self.market_index, start, end, fee=self.fee
      )
    )

  def trades_stream(
    self,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Trade]]:
    """The account's new fills on this market."""
    return history.trades_stream(
      self.shared,
      self.market_index,
      fee=self.fee,
      queue_size=queue_size,
      overflow=overflow,
    )

  async def balances(self, *, ttl: timedelta | None = None) -> SpotBalances:
    """The base and quote balances, from one account read; classic accounts raise
    `NotImplementedError`."""
    acct = await self.shared.account(ttl=ttl)
    return SpotBalances(
      base=account.spot_balance(acct, self.base_asset),
      quote=account.spot_balance(acct, self.quote_asset),
    )

  async def margin_balances(self, *, ttl: timedelta | None) -> SpotBalances:
    """What the account can surely spend of the pair's assets, for `margin()`. A buy is worth
    at most the market's `order_quote_limit`.

    Raises:
      NotSupported: The market is inactive, the account is classic or has open orders, or an
        asset of the pair other than USDC also counts for perpetuals.
    """
    acct, _ = await asyncio.gather(
      self.shared.account(ttl=ttl), self.shared.refresh_details()
    )
    detail = await self.shared.spot(self.market_index)
    reason = account.spot_refusal(acct, detail, self.base_asset, self.quote_asset)
    if reason is not None:
      raise NotSupported(f'A margin snapshot of {self.id} is not supported: {reason}')
    quote = account.spendable(acct, self.quote_asset)
    quote.free = min(quote.free, detail['order_quote_limit'])
    return SpotBalances(base=account.spendable(acct, self.base_asset), quote=quote)
