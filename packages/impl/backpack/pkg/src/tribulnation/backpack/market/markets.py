"""The Market objects, spot and perpetual; market ids are Backpack's symbols."""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from secrets import randbits

from typing_extensions import (
  Any,
  AsyncContextManager,
  AsyncIterable,
  ClassVar,
  Literal,
  Sequence,
)
from typed_backpack.futures.mark_prices import MarkPrice
from tribulnation.sdk.core import (
  ApiError,
  MissingData,
  OrderNotFound,
  OverflowPolicy,
  PaginatedResponse,
)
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

from ..core import COLLATERAL
from . import account, books, history, orders
from .common import Public, parse_next_funding


@dataclass(frozen=True, kw_only=True)
class NativeMarket(Public, Market):
  """What spot and perpetual markets share."""

  symbol: str
  """Backpack's symbol (`SOL_USDC`, `SOL_USDC_PERP`)."""
  KIND: ClassVar[Literal['SPOT', 'PERP']]
  """What Backpack calls its kind of market."""
  CANDLE_INTERVALS = history.CANDLE_INTERVALS

  @property
  def market_id(self) -> str:
    """Backpack's symbol."""
    return self.symbol

  def reduce_only(self, settings: Settings) -> bool:
    """Whether `settings` ask for a reduce-only order.

    Raises:
      ValueError: They are not Backpack's, or the market does not take them.
    """
    return orders.reduce_only(settings)

  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    """The REST book.

    Args:
      levels: Keep at most this many levels per side.
      settings: Unused: Backpack has no depth settings.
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
    """The book, up to 5000 levels per side at first, then after every change. Consumers of one market
    share a single upstream. A missed change ends the stream with `NetworkError`.

    Args:
      levels: Keep at most this many levels per side.
      queue_size: Books buffered for this subscriber.
      overflow: What to do when the buffer is full.
      settings: Unused: Backpack has no depth settings.
    """
    return books.depth_stream(
      self.shared, self.symbol, levels=levels, queue_size=queue_size, overflow=overflow
    )

  async def rules(self, *, refetch: bool = False) -> Rules:
    """Price and quantity steps and limits.

    The bounds relative to the price are the narrower of those from the last traded price
    and, on perpetuals, from the mean mark price. Backpack also bounds how far an order may
    reach past the best price, and the distance to the index price: see `details`. It
    publishes no fee schedule in its API: `fees()` reads the account's.
    """
    m = await self.shared.market(self.symbol, self.KIND, refetch=refetch)
    price, quantity = m['filters']['price'], m['filters']['quantity']
    lowest, highest = price.get('minMultiplier'), price.get('maxMultiplier')
    if (band := price.get('meanMarkPriceBand')) is not None:
      lowest = max(lowest or band['minMultiplier'], band['minMultiplier'])
      highest = min(highest or band['maxMultiplier'], band['maxMultiplier'])
    return Rules(
      fee_asset=COLLATERAL,
      tick_size=price['tickSize'],
      step_size=quantity['stepSize'],
      fixed_min_qty=quantity['minQuantity'],
      max_qty=quantity.get('maxQuantity'),
      fixed_min_price=price['minPrice'],
      fixed_max_price=price.get('maxPrice'),
      rel_min_price=lowest,
      rel_max_price=highest,
      api=m['orderBookState'] not in ('Closed', 'CancelOnly'),
      details=m,
    )

  async def fees(self, *, refetch: bool = False) -> Fees:
    """The account's maker and taker rates, the same in every market of the exchange."""
    return await account.fees(self.shared, self.KIND)

  def candles(
    self, interval: CandleInterval, start: datetime, end: datetime
  ) -> PaginatedResponse[Candle]:
    """Trade candles opening in `[start, end)`, oldest first."""
    self.check_candles(interval, start, end)
    return PaginatedResponse(
      history.candles(self.shared, self.symbol, interval, start, end)
    )

  async def query_order(self, id: str) -> OrderState | None:
    """Look an order up by id, open or ended. `None` right after placing does not prove
    there is no order."""
    return await orders.query_order(self.shared, self.symbol, id)

  async def open_orders(self) -> Sequence[OrderState]:
    """The account's orders in the market's book."""
    return await orders.open_orders(self.shared, self.symbol)

  def random_client_order_id(self) -> str:
    """A random 32-bit number, the only form Backpack takes."""
    return str(randbits(32))

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    """Sign and send an order: `LIMIT` rests until cancelled, `POST_ONLY` never takes,
    `MARKET` is an immediate-or-cancel limit at `price`.

    `settings={'backpack': {'reduce_only': True}}` makes it reduce-only, on perpetuals.

    Raises:
      AuthError: The client has no credentials, or Backpack refused them.
      OrderRejected: Backpack refused the order: nothing rests.
      BadRequest: The order is invalid and was not sent.
      ApiError: The outcome is unknown: this order may rest.
      ValueError: The settings are not Backpack's, or the market does not take them.
    """
    response = await orders.place_order(
      self.shared, self.symbol, order, reduce_only=self.reduce_only(settings)
    )
    return await wait_final(response, lambda: inactive_fill(self, response.id), confirm)

  async def replace_order(
    self, id: str, order: Order, *, settings: Settings = {}
  ) -> OrderResponse:
    """Cancel, then place. An order the market would not take raises before the cancel, so
    the resting order stays.

    Raises:
      ApiError: As in `place_order`, or Backpack accepted the cancel without running it
        yet: `id` may still rest, and `order` was not sent.
    """
    orders.order_request(self.symbol, order, reduce_only=self.reduce_only(settings))
    try:
      if await orders.cancel_order(self.shared, self.symbol, id) is None:
        raise ApiError(f'Backpack has not cancelled {id} yet: no order was placed')
    except OrderNotFound:
      pass
    return await self.place_order(order, settings=settings)

  async def cancel_order(self, id: str, *, settings: Settings = {}) -> Any:
    """Cancel by id. Backpack may accept a cancel before it runs it: the answer is then
    `None`.

    Raises:
      OrderNotFound: The order is not open.
    """
    return await orders.cancel_order(self.shared, self.symbol, id)

  async def cancel_open_orders(self, *, settings: Settings = {}) -> Any:
    """Cancel every open order of the account in the market, in one request, trigger
    orders included."""
    return await orders.cancel_open_orders(self.shared, self.symbol)

  def trades_history(self, start: datetime, end: datetime) -> PaginatedResponse[Trade]:
    """The account's fills, oldest first, liquidations included."""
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
    """The account's new fills on this market, from the one stream of order events that
    every market of the account shares."""
    return history.trades_stream(
      self.shared, self.symbol, queue_size=queue_size, overflow=overflow
    )


@dataclass(frozen=True, kw_only=True)
class BackpackSpotMarket(NativeMarket, SpotMarket):
  """A spot market against USDC."""

  KIND = 'SPOT'
  COMPOSES_MARGIN: ClassVar[bool] = True

  @property
  def exchange_id(self) -> str:
    """The spot exchange."""
    return 'spot'

  def reduce_only(self, settings: Settings) -> bool:
    """Always false.

    Raises:
      ValueError: The settings are not Backpack's, or ask for a reduce-only order.
    """
    if super().reduce_only(settings):
      raise ValueError('Backpack spot orders cannot be reduce-only')
    return False

  async def rules(self, *, refetch: bool = False) -> SpotRules:
    """As a perpetual's, with the pair's assets. `fee_asset` is `None`: each fill names
    its own."""
    rules = replace(await super().rules(refetch=refetch), fee_asset=None)
    m = await self.shared.market(self.symbol, self.KIND)
    return SpotRules(**vars(rules), base=m['baseSymbol'], quote=m['quoteSymbol'])

  async def balances(self, *, ttl: timedelta | None = None) -> SpotBalances:
    """The account's balances of both assets; what it lends is not free."""
    m = await self.shared.market(self.symbol, self.KIND)
    base, quote = await account.balances(
      self.shared, m['baseSymbol'], m['quoteSymbol'], ttl=ttl
    )
    return SpotBalances(base=base, quote=quote)

  async def margin_balances(self, *, ttl: timedelta | None) -> SpotBalances:
    """The balances, `free` also at most what the equity behind the account's positions
    and debts allows."""
    m = await self.shared.market(self.symbol, self.KIND)
    base, quote = await account.margin_balances(
      self.shared, base=m['baseSymbol'], quote=m['quoteSymbol'], ttl=ttl
    )
    return SpotBalances(base=base, quote=quote)


@dataclass(frozen=True, kw_only=True)
class BackpackPerpMarket(NativeMarket, PerpMarket):
  """A USDC-margined perpetual market, on the account's cross margin."""

  KIND = 'PERP'

  @property
  def exchange_id(self) -> str:
    """The perpetual exchange."""
    return 'perp'

  async def perp_position(self, *, ttl: timedelta | None = None) -> PerpPosition:
    """The signed position, its entry price and Backpack's liquidation estimate."""
    return await account.perp_position(self.shared, self.symbol, ttl=ttl)

  async def perp_collateral(self, *, ttl: timedelta | None = None) -> PerpCollateral:
    """The account's one cross bucket, whatever the market."""
    return await account.collateral(self.shared, ttl=ttl)

  async def collateral_id(self) -> str:
    """USDC's spot collateral id, `<account_id>:spot:USDC`, for every market: spot and
    perpetuals share one account."""
    return f'{self.account_id}:spot:{COLLATERAL}'

  async def leverage(self, *, ttl: timedelta | None = None) -> Decimal:
    """The account's leverage limit, or the market's highest leverage where lower. The
    limit is one setting for the whole account, so `set_leverage` is not supported."""
    return await account.leverage(self.shared, self.symbol, ttl=ttl)

  async def mark_price(self, *, ttl: timedelta | None) -> MarkPrice:
    """The market's index, mark and funding estimate.

    Raises:
      MissingData: Backpack sent no prices for the market, as when it is closed.
    """
    price = (await self.shared.mark_prices(ttl=ttl)).get(self.symbol)
    if price is None:
      raise MissingData(
        'Backpack sent no prices for the market',
        market_id=self.symbol,
        field='markPrice',
      )
    return price

  async def index(self, *, settings: Settings = {}) -> Decimal:
    """The market's index price.

    Raises:
      MissingData: Backpack sent none.
    """
    index = (await self.mark_price(ttl=None)).get('indexPrice')
    if index is None:
      raise MissingData(
        'Backpack sent no index price', market_id=self.symbol, field='indexPrice'
      )
    return index

  async def next_funding(self, *, ttl: timedelta | None = None) -> NextFunding:
    """Backpack's estimate for the running interval, positive when longs pay, and the time
    it is paid at."""
    market = await self.shared.market(self.symbol, self.KIND)
    return parse_next_funding(await self.mark_price(ttl=ttl), market)

  def funding_rates(
    self, start: datetime | None = None, end: datetime | None = None
  ) -> PaginatedResponse[FundingRate]:
    """Paid rates, newest first, with inclusive bounds."""
    return PaginatedResponse(
      history.funding_rates(self.shared, self.symbol, start, end)
    )

  def funding_payments(
    self, start: datetime, end: datetime
  ) -> PaginatedResponse[FundingPayment]:
    """The account's funding on the market, inclusive bounds, oldest first, positive when
    received, in USDC."""
    return PaginatedResponse(
      history.funding_payments(self.shared, self.symbol, start, end)
    )
