"""The perpetual markets; market ids are Ondo Perps' own."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
import asyncio
import logging

from typing_extensions import (
  Any,
  AsyncContextManager,
  AsyncIterable,
  Awaitable,
  ClassVar,
  Sequence,
)
from typed_ondo_perps.markets.list import PerpsMarket
from typed_ondo_perps.schemas import FeeRate
from tribulnation.sdk.core import OrderNotFound, OverflowPolicy, PaginatedResponse
from tribulnation.sdk.market import (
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

from ..core import COLLATERAL, FUNDING_INTERVAL, missing
from . import account, books, history, orders
from .common import Public

log = logging.getLogger(__name__)


def parse_fees(rate: FeeRate) -> Fees:
  """Maker and taker rates, as fractions."""
  return Fees.symmetric(maker=rate['makerFee'], taker=rate['takerFee'])


async def outcome(placed: Awaitable[OrderResponse]) -> OrderResponse | Exception:
  """The response, or the error, of one order of several."""
  try:
    return await placed
  except Exception as exc:
    return exc


@dataclass(frozen=True, kw_only=True)
class OndoPerpMarket(Public, PerpMarket):
  """A perpetual quoted in USD, settled in USDC, on cross margin."""

  symbol: str
  """Ondo Perps' market id, such as `XAU-USD.P`."""
  CANDLE_INTERVALS = frozenset(history.RESOLUTIONS)
  COMPOSES_MARGIN: ClassVar[bool] = True

  @property
  def market_id(self) -> str:
    """Ondo Perps' market id."""
    return self.symbol

  @property
  def exchange_id(self) -> str:
    """Always `perp`."""
    return 'perp'

  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    """The REST book, at most 100 levels per side.

    Args:
      levels: Keep at most this many levels per side.
      settings: Unused: Ondo Perps has no depth settings.
    """
    return await books.depth(self.shared, self.symbol, levels=levels)

  def depth_stream(
    self,
    *,
    levels: int | None = None,
    queue_size: int = 1,
    overflow: OverflowPolicy = 'latest',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Book]]:
    """The book as it changes, at most 100 levels per side, whole in every message.
    Consumers of one market share a single upstream.

    `levels=1` reads the top-of-book channel instead, sent on subscribe and on every change
    of the best bid or ask. Its `time` is the last change, so it is old on a quiet market.

    Args:
      levels: Keep at most this many levels per side.
      queue_size: Books buffered for this subscriber.
      overflow: What to do when the buffer is full.
      settings: Unused: Ondo Perps has no depth settings.
    """
    return books.depth_stream(
      self.shared,
      self.symbol,
      levels=levels,
      queue_size=queue_size,
      overflow=overflow,
    )

  def candles(
    self, interval: CandleInterval, start: datetime, end: datetime
  ) -> PaginatedResponse[Candle]:
    """Trade candles opening in `[start, end)`, oldest first, with base volume only.
    Periods without trades are included, from the market's first trade on. `1m`, `5m` and
    `15m` go back about 90 days. What is older is left out without an error, and so is
    every candle of a market that is disabled or no longer listed."""
    self.check_candles(interval, start, end)
    return PaginatedResponse(
      history.candles(self.shared, self.symbol, interval, start, end)
    )

  async def query_order(self, id: str) -> OrderState | None:
    """Look one of the account's orders up, open or closed: by its id, or by `client:` and
    its client order id."""
    return await orders.query_order(self.shared, self.symbol, id)

  async def open_orders(self) -> Sequence[OrderState]:
    """The account's resting orders in the market, take profits and stop losses left
    out."""
    return await orders.open_orders(self.shared, self.symbol)

  def random_client_order_id(self) -> str:
    """A random id. Ondo Perps never takes one twice, not even of a closed order."""
    return orders.random_client_order_id()

  async def place_once(
    self, order: Order, *, settings: Settings, confirm: timedelta | None
  ) -> OrderResponse:
    """What `place_order` does. Not an `SDK.method`, so that `place_orders` can use it
    without a caller's retries repeating an order."""
    request = orders.order_request(
      self.symbol, order, reduce_only=orders.reduce_only(settings)
    )
    row = await orders.place_order(self.shared, request)
    response = orders.order_response(row)
    if orders.is_active(row):
      return await wait_final(
        response, lambda: inactive_fill(self, response.id), confirm
      )
    else:
      return response

  async def replace_once(
    self, id: str, order: Order, *, settings: Settings
  ) -> OrderResponse:
    """What `replace_order` does. Not an `SDK.method`, as `place_once`."""
    request = orders.order_request(
      self.symbol, order, reduce_only=orders.reduce_only(settings)
    )
    try:
      await self.cancel_order(id)
    except OrderNotFound:
      pass
    row = await orders.place_order(self.shared, request)
    return orders.order_response(row)

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    """Send an order: `LIMIT` rests until cancelled, `POST_ONLY` never takes, `MARKET` is
    an immediate-or-cancel limit at `price`. The answer says what filled on arrival,
    final for `MARKET`.

    `settings={'ondo-perps': {'reduce_only': True}}` makes it reduce-only.

    The order is sent once, with a random client order id if it has none. If its outcome is
    unknown, the error names that id and how to look the order up: do that instead of
    retrying. A `Context.retried()` around this call repeats all of it.

    Raises:
      AuthError: The client has no API key, or it may not trade.
      OrderRejected: Ondo Perps refused the order: nothing rests.
      BadRequest: The client order id was already used, so the earlier order may rest;
        or the order is invalid and was not sent.
      ApiError, NetworkError, ValidationError: The outcome is unknown, and the order may
        rest, whenever the text says so.
      ValueError: The settings are not Ondo Perps'.
    """
    return await self.place_once(order, settings=settings, confirm=confirm)

  async def place_orders(
    self,
    orders: Sequence[Order],
    *,
    settings: Settings = {},
    confirm: timedelta | None = None,
  ) -> Sequence[OrderResponse | Exception]:
    """Place several orders at the same time, each once, as `place_order` does. A
    `Context.retried()` around this call repeats none of them."""
    return await asyncio.gather(
      *[
        outcome(self.place_once(order, settings=settings, confirm=confirm))
        for order in orders
      ]
    )

  async def replace_order(
    self, id: str, order: Order, *, settings: Settings = {}
  ) -> OrderResponse:
    """Cancel, then place, as `place_order` does: once. Settings that are not Ondo Perps'
    raise `ValueError`, and a price or size that no order can have `BadRequest`, before
    the cancel, so the resting order stays.

    Give `order` a new client order id or none: with the resting order's own, the cancel
    goes through, the placement raises `BadRequest` and nothing rests."""
    return await self.replace_once(id, order, settings=settings)

  async def replace_orders(
    self, orders: Sequence[tuple[str, Order]], *, settings: Settings = {}
  ) -> Sequence[OrderResponse | Exception]:
    """Replace several orders at the same time, each once, as `replace_order` does. A
    `Context.retried()` around this call places none of them twice."""
    return await asyncio.gather(
      *[
        outcome(self.replace_once(id, order, settings=settings)) for id, order in orders
      ]
    )

  async def cancel_order(self, id: str, *, settings: Settings = {}) -> Any:
    """Cancel by id.

    Raises:
      OrderNotFound: The order is not open.
    """
    return await orders.cancel_order(self.shared, id)

  async def cancel_open_orders(self, *, settings: Settings = {}) -> Any:
    """Cancel every resting order of the account in the market, in one request. The take
    profit and stop loss of a position stay, and so does a running TWAP."""
    await orders.cancel_open_orders(self.shared, self.symbol)

  def trades_history(self, start: datetime, end: datetime) -> PaginatedResponse[Trade]:
    """The account's fills, newest first, with inclusive bounds. Fees are in USDC."""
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
    """The account's new fills on this market, from the one stream every market
    shares."""
    return history.trades_stream(
      self.shared, self.symbol, queue_size=queue_size, overflow=overflow
    )

  async def row(self, *, refetch: bool = False) -> PerpsMarket:
    """Its listing.

    Raises:
      ValueError: Ondo Perps does not list it.
    """
    rows = await self.shared.perp_markets(refetch=refetch)
    if self.symbol in rows:
      return rows[self.symbol]
    raise ValueError(f'Unknown Ondo Perps perpetual: {self.symbol!r}')

  async def rules(self, *, refetch: bool = False) -> Rules:
    """Price and size steps, and the fees of the lowest tier, which the sandbox does not
    publish. The smallest order is one size step. The largest position and the leverage
    brackets stay in `details`."""
    row = await self.row(refetch=refetch)
    tier = await self.shared.standard_fees(refetch=refetch)
    fees = None
    if tier is not None:
      # A tier lists only the markets that differ from `default`.
      rates = tier['perpsFees']
      fees = parse_fees(rates.get(self.symbol, rates['default']))
    return Rules(
      fee_asset=COLLATERAL,
      tick_size=row['quoteIncrement'],
      step_size=row['baseIncrement'],
      fees=fees,
      api=row['tradingState'] == 'TRADING' and not row.get('disabled', False),
      details=row,
    )

  async def fees(self, *, refetch: bool = False) -> Fees:
    """The account's maker and taker rates in the market.

    Raises:
      MissingData: Ondo Perps sent none for the market.
    """
    rates = (await self.shared.account_fees())['perpsFeesByMarket']
    if self.symbol in rates:
      return parse_fees(rates[self.symbol])
    raise missing(self.symbol, 'fees')

  async def index(self, *, settings: Settings = {}) -> Decimal:
    """The market's oracle price, which funding follows.

    Raises:
      MissingData: Ondo Perps sent none for the market.
    """
    prices = await self.shared.mark_prices(ttl=None)
    if self.symbol in prices:
      return prices[self.symbol]['oraclePrice']
    raise missing(self.symbol, 'index')

  async def next_funding(self, *, ttl: timedelta | None = None) -> NextFunding:
    """Ondo Perps' estimate for the current hour, positive when longs pay, and the full
    hour it is paid at."""
    row = await self.shared.next_funding(self.symbol, ttl=ttl)
    return NextFunding(
      rate=row['rate'], time=row['intervalEnds'], interval=FUNDING_INTERVAL
    )

  def funding_rates(
    self, start: datetime | None = None, end: datetime | None = None
  ) -> PaginatedResponse[FundingRate]:
    """Paid hourly rates, newest first, with inclusive bounds. Each is stamped just
    after its hour, usually by seconds but at times by many minutes."""
    return PaginatedResponse(
      history.funding_rates(self.shared, self.symbol, start, end)
    )

  async def leverage(self, *, ttl: timedelta | None = None) -> Decimal:
    """The account's leverage on the market."""
    return await self.shared.leverage(self.symbol, ttl=ttl)

  async def collateral_id(self) -> str:
    """The margin wallet, `<account_id>:perp`: apart from Ondo Perps' spot wallet."""
    return f'{self.account_id}:perp'

  async def set_leverage(self, leverage: Decimal):
    """Set the account's leverage on the market. It applies to an open position too.

    Raises:
      ValueError: `leverage` is not a positive whole number, or is above the market's
        maximum, or Ondo Perps no longer lists the market.
      AuthError: The client has no API key.
      BadRequest: Ondo Perps refused it, as when the margin does not cover it.
    """
    await account.set_leverage(self.shared, await self.row(), leverage)
    log.info('%s: leverage set to %s', self.id, leverage)

  async def perp_position(self, *, ttl: timedelta | None = None) -> PerpPosition:
    """The signed position, its entry price and Ondo Perps' liquidation estimate."""
    return await account.perp_position(self.shared, self.symbol, ttl=ttl)

  async def perp_collateral(self, *, ttl: timedelta | None = None) -> PerpCollateral:
    """The account's one cross-margin wallet, whatever the market."""
    return await account.collateral(self.shared, ttl=ttl)

  async def margin_funding(self, *, ttl: timedelta | None) -> PerpCollateral:
    """What funds new orders, for `margin()`: see `account.margin_funding`."""
    return await account.margin_funding(self.shared, self.symbol, ttl=ttl)

  async def margin_limits(self, *, ttl: timedelta | None) -> RemainingPositionLimit:
    """How much each side may still open, for `margin()`: see `account.margin_limits`.
    `remaining_position_limit()` does not have it."""
    return await account.margin_limits(self.shared, await self.row(), ttl=ttl)

  async def margin_mark(self, *, ttl: timedelta | None) -> Decimal:
    """The mark price, for `margin()`."""
    return await account.mark(self.shared, self.symbol, ttl=ttl)

  def funding_payments(
    self, start: datetime, end: datetime
  ) -> PaginatedResponse[FundingPayment]:
    """The account's hourly funding on the market, newest first, with inclusive bounds,
    positive when received, in USDC."""
    return PaginatedResponse(
      history.funding_payments(self.shared, self.symbol, start, end)
    )
