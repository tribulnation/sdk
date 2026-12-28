"""The Market object. Its id is the venue's symbol (`BTC-PERP`, `XAU-SWAP`)."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import uuid4
import asyncio

from typing_extensions import Any, AsyncContextManager, AsyncIterable
from typed_variational.schemas import PricePrecision
from tribulnation.sdk.core import MissingData, OverflowPolicy, PaginatedResponse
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
  Rules,
  Settings,
  Trade,
)

from ..core import STATS_TTL, Listing
from . import account, depth, orders
from .common import Public

NO_FEES = Fees.symmetric(maker=Decimal(0), taker=Decimal(0))
NO_STREAMS = 'Variational has no streams'
NO_CANDLES = 'Variational has no candles'
NO_FUNDING_HISTORY = 'Variational has no funding history'


def next_funding(row: Listing) -> NextFunding | None:
  """The next payment of a perpetual; `None` for a swap, and when the venue has none."""
  if row['contract_type'] == 'swap' or row['funding'] is None:
    return None
  funding = row['funding']
  rate = funding['next']
  if rate is None:
    return None
  return NextFunding(
    rate=rate['interval_rate'],
    time=funding['next_timestamp'],
    interval=timedelta(seconds=funding['interval_seconds']),
  )


def tick_size(precision: PricePrecision, *, price: Decimal) -> Decimal:
  """The finest price step the venue accepts around `price`."""
  if price < 1:
    digits = precision['max_decimal_only_figures']
    return Decimal(1).scaleb(price.adjusted() - digits + 1)
  digits = precision['max_significant_figures']
  return min(
    Decimal(1).scaleb(-precision['min_decimal_figures']),
    Decimal(1).scaleb(price.adjusted() - digits + 1),
  )


@dataclass(frozen=True, kw_only=True)
class VariationalPerpMarket(Public, PerpMarket):
  """A perpetual or a swap, margined and settled in USDC."""

  symbol: str
  """The venue's symbol, e.g. `BTC-PERP`."""

  @property
  def market_id(self) -> str:
    """The venue's symbol."""
    return self.symbol

  @property
  def exchange_id(self) -> str:
    """Always `perp`."""
    return 'perp'

  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    """The venue's quotes as a book: indicative, not executable. Variational has no order
    book, and an order may fill at another price.

    It has at most three levels a side: `Book.market_buy_price` and `market_sell_price`
    give the quoted price for orders of 1,000, 100,000 and, on the largest markets,
    1,000,000 USDC, or a slightly worse one, and an estimate in between. `Book.time` is when the venue made the
    quotes, usually up to 100 seconds ago.

    Raises:
      MissingData: The market has no quotes, as when a swap's market is closed, or they
        are more than 3 minutes old.
    """
    book = depth.depth(await self.shared.listing(self.symbol, ttl=STATS_TTL))
    return book if levels is None else book.limit(levels)

  def depth_stream(
    self,
    *,
    levels: int | None = None,
    queue_size: int = 1,
    overflow: OverflowPolicy = 'latest',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Book]]:
    """Not supported: Variational has no streams."""
    raise NotImplementedError(NO_STREAMS)

  async def rules(self, *, refetch: bool = False) -> Rules:
    """Price and size steps, smallest value, and whether the market takes new positions
    now (`api`). Needs an API key. There are no trading fees.

    Both steps depend on the price and are read each time. `tick_size` is the one at the
    mark price. The step can change at a power of ten, so a limit price on the other side
    of one from the mark may need a coarser step.

    Raises:
      MissingData: The venue has no price for the market now, and so no steps.
    """
    instrument, prices = await asyncio.gather(
      self.shared.call(lambda: self.shared.client.instruments.get(self.symbol)),
      self.shared.call(lambda: self.shared.client.ticker.get(self.symbol)),
    )
    step, mark = instrument.get('size_step'), prices.get('mark_price')
    if step is None or mark is None:
      raise MissingData(
        f'Variational has no price for {self.symbol} now',
        market_id=self.symbol,
        field='rules',
      )
    return Rules(
      fee_asset=instrument['settlement_asset'],
      tick_size=tick_size(instrument['price_precision'], price=mark),
      step_size=step,
      min_value=instrument['min_notional'],
      fees=NO_FEES,
      api=instrument.get('status') == 'open' and not instrument['close_only'],
      details=instrument,
    )

  async def fees(self, *, refetch: bool = False) -> Fees:
    """Zero: Variational charges no trading fees. Nothing is requested."""
    return NO_FEES

  async def index(self, *, settings: Settings = {}) -> Decimal:
    """The index price. Needs an API key. When it stops updating, the venue keeps giving
    the last one, without a sign here.

    Raises:
      MissingData: The venue has none for the market now.
    """
    ticker = await self.shared.call(lambda: self.shared.client.ticker.get(self.symbol))
    index = ticker.get('index_price')
    if index is None:
      raise MissingData(
        f'Variational has no index price for {self.symbol}',
        market_id=self.symbol,
        field='index',
      )
    return index

  async def next_funding(self, *, ttl: timedelta | None = None) -> NextFunding:
    """The rate and time of a perpetual's next payment; longs pay when it is positive.

    One request reads every market, and the venue allows 10 in 10 seconds: for many
    markets, pass a `ttl` or use `perp_stats`. Just after a payment, `time` can still be
    that payment's for a few minutes: it is served as the venue gives it.

    Raises:
      NotImplementedError: The market is a swap: longs and shorts pay different rates,
        and the SDK holds one.
      MissingData: The venue has no funding data for the market now.
    """
    row = await self.shared.listing(self.symbol, ttl=ttl)
    if row['contract_type'] == 'swap':
      raise NotImplementedError(
        'Variational swaps have different funding rates for longs and shorts'
      )
    funding = next_funding(row)
    if funding is None:
      raise MissingData(
        f'Variational has no funding data for {self.symbol}',
        market_id=self.symbol,
        field='funding',
      )
    return funding

  def candles(
    self, interval: CandleInterval, start: datetime, end: datetime
  ) -> PaginatedResponse[Candle]:
    """Not supported: Variational has no candles."""
    raise NotImplementedError(NO_CANDLES)

  def funding_rates(
    self, start: datetime | None = None, end: datetime | None = None
  ) -> PaginatedResponse[FundingRate]:
    """Not supported: Variational has no funding history."""
    raise NotImplementedError(NO_FUNDING_HISTORY)

  def funding_payments(
    self, start: datetime, end: datetime
  ) -> PaginatedResponse[FundingPayment]:
    """Not supported: Variational has no funding history."""
    raise NotImplementedError(NO_FUNDING_HISTORY)

  def trades_stream(
    self,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Trade]]:
    """Not supported: Variational has no streams."""
    raise NotImplementedError(NO_STREAMS)

  def trades_history(self, start: datetime, end: datetime) -> PaginatedResponse[Trade]:
    """The account's fills, newest first, liquidations included. They carry no fee: the
    venue charges none. A fill can appear a few seconds late, and its time can be a
    second or two before its order's.

    Each week is at least one request, of the 60 a minute that orders need too: a year
    is 53."""
    return PaginatedResponse(
      account.trades_history(self.shared, self.symbol, start=start, end=end)
    )

  async def query_order(self, id: str) -> OrderState | None:
    """Look an order up by id, whatever its status. An order fills whole or not at all."""
    return await orders.query_order(self.shared, id, symbol=self.symbol)

  async def open_orders(self) -> Sequence[OrderState]:
    """The account's limit orders waiting or executing in the market. Take-profit,
    stop-loss and stop-limit orders are left out."""
    return await orders.open_orders(self.shared, self.symbol)

  def random_client_order_id(self) -> str:
    """A random UUID. Variational takes up to 36 letters, digits, `_`, `:` or `-`."""
    return str(uuid4())

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    """Place a limit order, which fills whole or not at all, never worse than its price.

    `LIMIT` waits until Variational would fill it at `price`, then fills or is rejected.

    `MARKET` is that same order, cancelled if it has not filled in about two seconds, and
    the call returns once it is over: `filled_qty` is always its final fill, whatever
    `confirm` is. **Until it is cancelled it can wait on the venue, and it keeps waiting
    if this process dies.** If the calling task is cancelled, the order is still followed
    to its end first, and that end logged.

    Without a `client_order_id`, a random one is sent. Never reuse one: if the reply to
    a `MARKET` order is lost, the earlier order is what gets cancelled or reported. **Do
    not call this inside `Context.retried()`**: a retry places another order.

    `settings={'variational': {'reduce_only': True}}` makes it reduce-only.

    Raises:
      AuthError: The client has no API key, or it may not trade.
      OrderRejected: Variational refused or rejected the order: nothing rests or filled.
      BadRequest: The client order id was already used, so the earlier order may rest;
        or the order is invalid and was not sent.
      RateLimited: The order was not placed: too many requests.
      ApiError: The outcome is unknown: this order may rest or fill. The message has its
        client order id.
      NotImplementedError: The order is `POST_ONLY`: the venue has none.
      ValueError: The settings are not Variational's.
    """
    request = orders.order_request(self.symbol, order, settings=settings)
    client_id = order.get('client_order_id') or self.random_client_order_id()
    if order['type'] == 'MARKET':
      return await orders.place_market(self.shared, request, client_id=client_id)
    return await orders.place_limit(
      self.shared, request, client_id=client_id, confirm=confirm
    )

  async def replace_order(
    self, id: str, order: Order, *, settings: Settings = {}
  ) -> OrderResponse:
    """Cancel, then place. An order or settings the market does not take raise before the
    cancel, so the resting order stays."""
    orders.order_request(self.symbol, order, settings=settings)
    return await super().replace_order(id, order, settings=settings)

  async def cancel_order(self, id: str, *, settings: Settings = {}) -> Any:
    """Cancel by id.

    Raises:
      OrderNotFound: The order filled, was rejected or is unknown.
      BadRequest: The order is being executed: it may still fill.
    """
    return await orders.cancel_order(self.shared, id)

  async def cancel_open_orders(self, *, settings: Settings = {}) -> Any:
    """Cancel every order waiting in the market, in one request: take-profit, stop-loss
    and stop-limit orders included. One being executed may still fill."""
    return await orders.cancel_open_orders(self.shared, self.symbol)

  async def perp_position(self, *, ttl: timedelta | None = None) -> PerpPosition:
    """The signed position, its entry price and the venue's liquidation estimate."""
    return await account.perp_position(self.shared, self.symbol, ttl=ttl)

  async def perp_collateral(self, *, ttl: timedelta | None = None) -> PerpCollateral:
    """The margin behind this market: the account's cross pool, or the collateral set
    aside for it in isolated margin."""
    return await account.collateral(self.shared, self.symbol, ttl=ttl)

  async def collateral_id(self) -> str:
    """The cross pool, `<account_id>:perp`, which isolated markets draw on too."""
    return f'{self.account_id}:perp'

  async def leverage(self, *, ttl: timedelta | None = None) -> Decimal:
    """The leverage set for this market. The API cannot change it."""
    return account.leverage(await self.shared.position(self.symbol, ttl=ttl))

  async def available_notional(self, *, ttl: timedelta | None = None) -> Decimal:
    """The market's leverage times the collateral free for it."""
    return await account.available_notional(self.shared, self.symbol, ttl=ttl)
