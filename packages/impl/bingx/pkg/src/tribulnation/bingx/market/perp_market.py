"""The USDT-M perpetual Market object; market ids are BingX's symbols."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from functools import partial
import logging

from typing_extensions import Any, AsyncContextManager, AsyncIterable, Sequence
from typed_bingx.swap.market.schemas import SwapMarkPrice
from tribulnation.sdk.core import (
  NotSupported,
  OverflowPolicy,
  PaginatedResponse,
)
from tribulnation.sdk.market import (
  Book,
  CancelAfter,
  Candle,
  CandleInterval,
  Fees,
  FundingPayment,
  FundingRate,
  NextFunding,
  Order,
  OrderState,
  PerpCollateral,
  PerpMarket,
  PerpPosition,
  Rules,
  Settings,
  Trade,
)
from tribulnation.sdk.util import whole_leverage

from . import books, history, perp_trading, trading
from .collateral import (
  isolated_collateral,
  isolated_row,
  parse_position,
  pool_collateral,
  position_row,
)
from .common import Coin, parse_funding
from .markets import NativeMarket

log = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class BingXPerpMarket(NativeMarket, PerpMarket):
  """A USDT-M perpetual. Its orders need an account in one-way mode."""

  settlement: Coin
  """What BingX says the contract settles in."""
  REPLACES_PER_SECOND = perp_trading.REPLACES_PER_SECOND

  @property
  def exchange_id(self) -> str:
    """The perpetual exchange, whichever pool backs the market."""
    return 'perp'

  @property
  def coin(self) -> str:
    """The coin of its margin, profit and fees: `VST` on demo trading."""
    return self.shared.margin_coin(self.settlement)

  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    """The REST book, at most 1000 levels per side.

    Raises:
      ValueError: `levels` is below 1.
    """
    return await books.perp_depth(self.shared, self.symbol, levels=levels)

  def depth_stream(
    self,
    *,
    levels: int | None = None,
    queue_size: int = 1,
    overflow: OverflowPolicy = 'latest',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Book]]:
    """The book as it changes, at most 100 levels per side, whole in every message.
    Consumers of one market and depth share a single upstream.

    Raises:
      ValueError: `levels` is below 1.
    """
    return books.perp_depth_stream(
      self.shared, self.symbol, levels=levels, queue_size=queue_size, overflow=overflow
    )

  async def rules(self, *, refetch: bool = False) -> Rules:
    """Steps, minimums and standard fees. `api` is false while its market is closed, or
    when BingX lets the API open no position. It is as of the last fetch: pass `refetch`
    for the current one."""
    row = (await self.shared.contracts(refetch=refetch))[self.symbol]
    return Rules(
      fee_asset=self.coin,
      tick_size=Decimal(1).scaleb(-row['pricePrecision']),
      step_size=Decimal(1).scaleb(-row['quantityPrecision']),
      fixed_min_qty=row['tradeMinQuantity'],
      min_value=row['tradeMinUSDT'],
      fees=Fees.symmetric(maker=row['makerFeeRate'], taker=row['takerFeeRate']),
      api=row['status'] == 1 and row['apiStateOpen'],
      details=row,
    )

  async def fees(self, *, refetch: bool = False) -> Fees:
    """The account's maker and taker rates on the contract."""
    found = await self.shared.call(
      lambda: self.shared.client.swap.account.commission_rate(self.symbol)
    )
    rates = found['commission']
    return Fees.symmetric(
      maker=rates['makerCommissionRate'], taker=rates['takerCommissionRate']
    )

  async def premium(self, *, ttl: timedelta | None) -> SwapMarkPrice:
    """BingX's index, mark and funding of the contract.

    Raises:
      BadRequest: Its market is closed.
    """
    return (await self.shared.premiums(self.symbol, ttl=ttl))[self.symbol]

  async def index(self, *, settings: Settings = {}) -> Decimal:
    """The index price. Raises `BadRequest` while its market is closed."""
    return (await self.premium(ttl=None))['indexPrice']

  async def next_funding(self, *, ttl: timedelta | None = None) -> NextFunding:
    """The estimated next rate, its time and the contract's own interval. Raises
    `BadRequest` while its market is closed."""
    return parse_funding(await self.premium(ttl=ttl))

  def funding_rates(
    self, start: datetime | None = None, end: datetime | None = None
  ) -> PaginatedResponse[FundingRate]:
    """The settled rates, newest first, up to 1000 per page."""
    return PaginatedResponse(
      history.funding_rates(self.shared, self.symbol, start, end)
    )

  def candles(
    self, interval: CandleInterval, start: datetime, end: datetime
  ) -> PaginatedResponse[Candle]:
    """Trade candles opening in `[start, end)`, oldest first, up to 1000 per page, without
    quote volume. How far back they go depends on the interval; BingX leaves older ones
    out without an error."""
    self.check_candles(interval, start, end)
    read = partial(history.perp_candles, self.shared, self.symbol, interval)
    return PaginatedResponse(history.candles(read, interval, start, end))

  async def perp_position(self, *, ttl: timedelta | None = None) -> PerpPosition:
    """The open position, in either position mode, from one read of every contract.

    Raises:
      NotImplementedError: Several are open: a long and a short in hedge mode, or separate
        isolated ones.
    """
    rows = await self.shared.swap_positions(ttl=ttl)
    return parse_position(position_row(rows, self.symbol))

  async def perp_collateral(self, *, ttl: timedelta | None = None) -> PerpCollateral:
    """An isolated position's own margin, else the pool of the settlement coin: for a
    cross position and for a flat market, whatever its margin mode.

    Raises:
      NotImplementedError: The pool of an account in multi-assets mode, or several
        isolated positions on the contract.
    """
    rows = await self.shared.swap_positions(ttl=ttl)
    isolated = isolated_row(rows, self.symbol)
    if isolated is not None:
      return isolated_collateral(isolated)
    else:
      balances = await self.shared.swap_balances(ttl=ttl)
      return pool_collateral(self.coin, balances, rows)

  async def collateral_id(self) -> str:
    """The pool that pays every new margin, isolated or cross: `<account_id>:perp.USDT`
    or `<account_id>:perp.USDC`. In multi-assets mode and on demo trading there is one,
    `<account_id>:perp`."""
    if self.shared.demo or await self.shared.multi_assets():
      return f'{self.account_id}:perp'
    else:
      return f'{self.account_id}:perp.{self.settlement}'

  async def available_notional(self, *, ttl: timedelta | None = None) -> Decimal:
    """The free margin of the settlement coin's pool times `leverage()`, which also sizes
    isolated positions: their margin comes from it. Fees are not taken off.

    Raises:
      NotImplementedError: The account is in multi-assets mode.
    """
    balances = await self.shared.swap_balances(ttl=ttl)
    rows = await self.shared.swap_positions(ttl=ttl)
    free = pool_collateral(self.coin, balances, rows).free_collateral
    return max(free, Decimal(0)) * await self.leverage(ttl=ttl)

  async def leverage(self, *, ttl: timedelta | None = None) -> Decimal:
    """The contract's leverage. In hedge mode, the lower of its two sides."""
    return await self.shared.leverage(self.symbol, ttl=ttl)

  async def set_leverage(self, leverage: Decimal) -> None:
    """Set the contract's leverage, a whole number. Its margin mode stays.

    Raises:
      ValueError: `leverage` is not a positive whole number.
      NotImplementedError: The account is in hedge mode.
      BadRequest: It is above what BingX allows on the contract.
    """
    value = whole_leverage(leverage)
    await self.check_one_way()
    await self.shared.set_leverage(self.symbol, value)
    log.info('%s: leverage set to %s', self.id, value)

  async def check_one_way(self):
    """Raise `NotImplementedError` in hedge mode, where an order must also say which
    position it is for, the long or the short."""
    if await self.shared.hedge_mode():
      raise NotImplementedError(
        'The BingX account is in hedge mode, where the SDK sends no orders. Switch its '
        'perpetuals to one-way mode.'
      )

  async def query_order(self, id: str) -> OrderState | None:
    """Look an order up by id, open or done. `None` does not prove there is no order: a
    cancelled one can be missing for a while. Do not poll a missing order quickly: after
    20 failed reads in 8 minutes BingX blocks the call."""
    return await perp_trading.query_order(self.shared, self.symbol, id)

  async def open_orders(self) -> Sequence[OrderState]:
    """The account's resting limit orders of the contract. Stop, take-profit and trailing
    orders are left out."""
    return await perp_trading.open_orders(self.shared, self.symbol)

  async def prepare(self, order: Order, settings: Settings) -> trading.Placement:
    """A perpetual order, in one-way mode.

    Raises:
      NotImplementedError: The account is in hedge mode.
      ValueError: The price or the size is not positive or is off its step, the client
        order id has capitals, or there is another `bingx` setting than `reduce_only`.
    """
    await self.check_one_way()
    limit = trading.limit_terms(self.symbol, order, await self.rules())
    terms = trading.Terms(
      limit.qty,
      limit.price,
      reduce_only=perp_trading.reduce_only(settings),
      post_only=order['type'] == 'POST_ONLY',
    )
    request = perp_trading.order_request(self.symbol, order, terms)
    return trading.Placement(
      terms=terms,
      own_id=order.get('client_order_id') is not None,
      send=partial(perp_trading.place_order, self.shared, request),
    )

  def lookups(self) -> trading.Lookups:
    """The order reads of one placement call, which stop when too many orders of the
    account are missing."""
    return trading.Lookups(partial(perp_trading.lookup, self.shared, self.symbol))

  async def cancel_order(self, id: str, *, settings: Settings = {}) -> Any:
    """Cancel by id.

    Raises:
      OrderNotFound: The order is not open.
    """
    return await perp_trading.cancel_order(self.shared, self.symbol, id)

  async def cancel_orders(self, ids: Sequence[str], *, settings: Settings = {}) -> Any:
    """Cancel every order, 10 per request, 5 requests at once with a second between
    groups, as many as BingX allows. All are tried; then the first error is raised, an
    `OrderNotFound` only when there is no other: after another error, an order may still
    rest."""
    size = perp_trading.CANCEL_SIZE
    batches = [ids[first : first + size] for first in range(0, len(ids), size)]
    cancel = partial(perp_trading.cancel_orders, self.shared, self.symbol)
    results = await trading.in_groups(
      batches, cancel, size=perp_trading.BATCHES_PER_SECOND
    )
    trading.raise_first(results)
    return results

  async def cancel_open_orders(self, *, settings: Settings = {}) -> Any:
    """Cancel every open limit order of the account on the contract, in one request. Stop,
    take-profit and trailing orders stay.

    Raises:
      ApiError: BingX could not cancel some, which may still rest.
    """
    return await perp_trading.cancel_open_orders(self.shared, self.symbol)

  async def cancel_all_after(self, after: timedelta) -> CancelAfter:
    """Set the account's timer, in whole seconds from 10 to 120; `timedelta(0)` disarms
    it. When it fires, BingX cancels every USDT-M order of the account.

    Raises:
      NotSupported: Demo trading has no timer.
      BadRequest: `after` is not a whole number of seconds, or outside 10 to 120 s.
      ApiError: BingX did not confirm it: the timer may not be set.
    """
    if self.shared.demo:
      raise NotSupported('BingX demo trading has no cancel-all timer')
    return await trading.cancel_all_after(
      self.shared, self.shared.client.swap.trade, after
    )

  def trades_history(self, start: datetime, end: datetime) -> PaginatedResponse[Trade]:
    """The account's fills of the last 7 days, oldest first. BingX keeps no older ones: an
    earlier `start` begins there."""
    return PaginatedResponse(
      history.perp_trades_history(
        self.shared, self.symbol, [self.settlement], start, end
      )
    )

  def funding_payments(
    self, start: datetime, end: datetime
  ) -> PaginatedResponse[FundingPayment]:
    """The account's funding payments of the last 3 months, positive when received. BingX
    keeps no older ones: an earlier `start` begins there."""
    return PaginatedResponse(
      history.funding_payments(self.shared, self.symbol, [self.settlement], start, end)
    )

  def trades_stream(
    self,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Trade]]:
    """Not supported: BingX streams these fills without saying whether they were as maker.
    `confirm` and `trades_history` have them."""
    raise NotImplementedError(
      'BingX streams fills of perpetuals without their maker flag. Use `confirm` or '
      '`trades_history`.'
    )
