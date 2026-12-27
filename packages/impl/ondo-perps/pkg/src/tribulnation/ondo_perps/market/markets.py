"""The Market objects, perpetual and spot; market ids are Ondo Perps' own."""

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
  Mapping,
  Sequence,
)
from typed_ondo_perps.markets.list import PerpsMarket, SpotMarket as SpotRow
from typed_ondo_perps.schemas import FeeRate
from tribulnation.sdk.core import OrderNotFound, OverflowPolicy, PaginatedResponse
from tribulnation.sdk.market import (
  Book,
  Candle,
  CandleInterval,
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
  Rules,
  Settings,
  SpotBalances,
  SpotMarket,
  SpotRules,
  Trade,
)
from tribulnation.sdk.util import inactive_fill, wait_final

from ..core import COLLATERAL, FUNDING_INTERVAL, Kind, missing
from . import account, books, history, orders
from .common import Public

log = logging.getLogger(__name__)


def parse_fees(rate: FeeRate) -> Fees:
  """Maker and taker rates, as fractions."""
  return Fees.symmetric(maker=rate['makerFee'], taker=rate['takerFee'])


def account_fees(rates: Mapping[str, FeeRate], market: str) -> Fees:
  """The account's rates in a market.

  Raises:
    MissingData: Ondo Perps sent none for the market.
  """
  if market in rates:
    return parse_fees(rates[market])
  raise missing(market, 'fees')


def standard_fees(rates: Mapping[str, FeeRate], market: str) -> Fees:
  """A market's rates in a tier, which lists only those that differ from `default`."""
  return parse_fees(rates.get(market, rates['default']))


async def outcome(placed: Awaitable[OrderResponse]) -> OrderResponse | Exception:
  """The response, or the error, of one order of several."""
  try:
    return await placed
  except Exception as exc:
    return exc


@dataclass(frozen=True, kw_only=True)
class NativeMarket(Public, Market):
  """What perpetual and spot markets share."""

  symbol: str
  """Ondo Perps' market id (`XAU-USD.P`, `SPY-USDC`)."""
  KIND: ClassVar[Kind]
  CANDLE_INTERVALS = frozenset(history.RESOLUTIONS)

  @property
  def market_id(self) -> str:
    """Ondo Perps' market id."""
    return self.symbol

  @property
  def exchange_id(self) -> str:
    """The market's kind: `perp` or `spot`."""
    return self.KIND

  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    """The REST book, at most 100 levels per side.

    Args:
      levels: Keep at most this many levels per side.
      settings: Unused: Ondo Perps has no depth settings.
    """
    return await books.depth(self.shared, self.symbol, self.KIND, levels=levels)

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

    Args:
      levels: Keep at most this many levels per side.
      queue_size: Books buffered for this subscriber.
      overflow: What to do when the buffer is full.
      settings: Unused: Ondo Perps has no depth settings.
    """
    return books.depth_stream(
      self.shared,
      self.symbol,
      self.KIND,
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
      history.candles(self.shared, self.symbol, self.KIND, interval, start, end)
    )

  def reduce_only(self, settings: Settings) -> bool:
    """Whether `settings` ask for a reduce-only order.

    Raises:
      ValueError: They are not Ondo Perps', or the market does not take them.
    """
    return orders.reduce_only(settings)

  async def query_order(self, id: str) -> OrderState | None:
    """Look one of the account's orders up, open or closed: by its id, or by `client:` and
    its client order id."""
    return await orders.query_order(self.shared, self.symbol, self.KIND, id)

  async def open_orders(self) -> Sequence[OrderState]:
    """The account's resting orders in the market, take profits and stop losses left
    out."""
    return await orders.open_orders(self.shared, self.symbol, self.KIND)

  def random_client_order_id(self) -> str:
    """A random id. Ondo Perps never takes one twice, not even of a closed order."""
    return orders.random_client_order_id()

  async def place_once(
    self, order: Order, *, settings: Settings, confirm: timedelta | None
  ) -> OrderResponse:
    """What `place_order` does. Not an `SDK.method`, so that `place_orders` can use it
    without a caller's retries repeating an order."""
    reduce_only = self.reduce_only(settings)
    request = orders.order_request(self.symbol, order)
    row = await orders.place_order(
      self.shared, self.KIND, request, reduce_only=reduce_only
    )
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
    reduce_only = self.reduce_only(settings)
    request = orders.order_request(self.symbol, order)
    try:
      await self.cancel_order(id)
    except OrderNotFound:
      pass
    row = await orders.place_order(
      self.shared, self.KIND, request, reduce_only=reduce_only
    )
    return orders.order_response(row)

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    """Send an order: `LIMIT` rests until cancelled, `POST_ONLY` never takes, `MARKET` is
    an immediate-or-cancel limit at `price`. The answer says what filled on arrival,
    final for `MARKET`.

    `settings={'ondo-perps': {'reduce_only': True}}` makes it reduce-only, on
    perpetuals.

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
      ValueError: The settings are not Ondo Perps', or the market does not take them.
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
    """Cancel, then place, as `place_order` does: once. Settings the market does not take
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
    return await orders.cancel_order(self.shared, self.KIND, id)

  async def cancel_open_orders(self, *, settings: Settings = {}) -> Any:
    """Cancel every resting order of the account in the market, in one request. The take
    profit and stop loss of a position stay, and so does a running TWAP."""
    await orders.cancel_open_orders(self.shared, self.symbol, self.KIND)

  def trades_history(self, start: datetime, end: datetime) -> PaginatedResponse[Trade]:
    """The account's fills, newest first, with inclusive bounds. Fees are in USDC, a spot
    buy's in the asset bought."""
    return PaginatedResponse(
      history.trades_history(self.shared, self.symbol, self.KIND, start, end)
    )

  def trades_stream(
    self,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Trade]]:
    """The account's new fills on this market, from the one stream every market of its
    kind shares."""
    return history.trades_stream(
      self.shared, self.symbol, self.KIND, queue_size=queue_size, overflow=overflow
    )


@dataclass(frozen=True, kw_only=True)
class OndoPerpMarket(NativeMarket, PerpMarket):
  """A perpetual quoted in USD, settled in USDC, on cross margin."""

  KIND = 'perp'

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
    return Rules(
      fee_asset=COLLATERAL,
      tick_size=row['quoteIncrement'],
      step_size=row['baseIncrement'],
      fees=None if tier is None else standard_fees(tier['perpsFees'], self.symbol),
      api=row['tradingState'] == 'TRADING' and not row.get('disabled', False),
      details=row,
    )

  async def fees(self, *, refetch: bool = False) -> Fees:
    """The account's maker and taker rates in the market."""
    found = await self.shared.account_fees()
    return account_fees(found['perpsFeesByMarket'], self.symbol)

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
    """The margin wallet, `<account_id>:perp`: separate from the spot wallet."""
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

  def funding_payments(
    self, start: datetime, end: datetime
  ) -> PaginatedResponse[FundingPayment]:
    """The account's hourly funding on the market, newest first, with inclusive bounds,
    positive when received, in USDC."""
    return PaginatedResponse(
      history.funding_payments(self.shared, self.symbol, start, end)
    )


@dataclass(frozen=True, kw_only=True)
class OndoSpotMarket(NativeMarket, SpotMarket):
  """A spot market against USDC."""

  KIND = 'spot'

  async def row(self, *, refetch: bool = False) -> SpotRow:
    """Its listing.

    Raises:
      ValueError: Ondo Perps does not list it.
    """
    rows = await self.shared.spot_markets(refetch=refetch)
    if self.symbol in rows:
      return rows[self.symbol]
    raise ValueError(f'Unknown Ondo Perps spot market: {self.symbol!r}')

  async def rules(self, *, refetch: bool = False) -> SpotRules:
    """As a perpetual's, with the pair's assets. `fee_asset` is `None`: a buy pays its fee
    in the asset bought, a sell in USDC."""
    row = await self.row(refetch=refetch)
    tier = await self.shared.standard_fees(refetch=refetch)
    return SpotRules(
      base=row['pair']['base'],
      quote=row['pair']['quote'],
      fee_asset=None,
      tick_size=row['quoteIncrement'],
      step_size=row['baseIncrement'],
      fees=None if tier is None else standard_fees(tier['spotFees'], self.symbol),
      api=row['tradingState'] == 'TRADING' and not row.get('disabled', False),
      details=row,
    )

  async def fees(self, *, refetch: bool = False) -> Fees:
    """The account's maker and taker rates in the market."""
    found = await self.shared.account_fees()
    return account_fees(found['spotFeesByMarket'], self.symbol)

  def reduce_only(self, settings: Settings) -> bool:
    """Always false.

    Raises:
      ValueError: The settings are not Ondo Perps', or ask for a reduce-only order.
    """
    if super().reduce_only(settings):
      raise ValueError('Ondo Perps spot orders cannot be reduce-only')
    return False

  async def balances(self, *, ttl: timedelta | None = None) -> SpotBalances:
    """The spot wallet's balances of both assets, from one read."""
    pair = (await self.row())['pair']
    held = await self.shared.spot_balances(ttl=ttl)
    return SpotBalances(
      base=account.balance(held, pair['base']),
      quote=account.balance(held, pair['quote']),
    )
