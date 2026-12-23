"""The spot Market object; market ids are BingX's symbols."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from math import ceil
from uuid import uuid4

from typing_extensions import Any, AsyncContextManager, AsyncIterable, Sequence
from tribulnation.sdk.core import (
  BadRequest,
  OrderNotFound,
  OverflowPolicy,
  PaginatedResponse,
)
from tribulnation.sdk.market import (
  Book,
  CancelAfter,
  Candle,
  CandleInterval,
  Fees,
  Order,
  OrderResponse,
  OrderState,
  Settings,
  SpotBalances,
  SpotMarket,
  SpotRules,
  Trade,
)
from tribulnation.sdk.util import confirm_each

from . import books, history, trading
from .common import Public, parse_balance


@dataclass(frozen=True, kw_only=True)
class BingXSpotMarket(Public, SpotMarket):
  """A spot pair."""

  symbol: str
  """BingX's symbol (`BTC-USDT`)."""
  CANDLE_INTERVALS = history.CANDLE_INTERVALS

  @property
  def market_id(self) -> str:
    """BingX's symbol."""
    return self.symbol

  @property
  def exchange_id(self) -> str:
    """The spot exchange."""
    return 'spot'

  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    """The REST book, at most 1000 levels per side.

    Raises:
      ValueError: `levels` is below 1.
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
    """The book as it changes, at most 1000 levels per side, whole in every message. The
    first book of a quiet pair can take about 10 seconds. Consumers of one market and
    depth share a single upstream.

    Raises:
      ValueError: `levels` is below 1.
    """
    return books.depth_stream(
      self.shared, self.symbol, levels=levels, queue_size=queue_size, overflow=overflow
    )

  async def rules(self, *, refetch: bool = False) -> SpotRules:
    """Steps, minimum order value and assets. BingX charges fees in the asset received
    and publishes no fee schedule, so `fee_asset` and `fees` are `None`."""
    row = (await self.shared.symbols(refetch=refetch))[self.symbol]
    base, quote = self.symbol.rsplit('-', 1)
    return SpotRules(
      base=base,
      quote=quote,
      fee_asset=None,
      tick_size=row['tickSize'],
      step_size=row['stepSize'],
      min_value=row['minNotional'],
      api=row['status'] == 1 and row['apiStateBuy'] and row['apiStateSell'],
      details=row,
    )

  async def fees(self, *, refetch: bool = False) -> Fees:
    """The account's maker and taker rates on the pair."""
    rates = await self.shared.call(
      lambda: self.shared.client.spot.trade.commission_rate(self.symbol)
    )
    return Fees.symmetric(
      maker=rates['makerCommissionRate'], taker=rates['takerCommissionRate']
    )

  async def balances(self, *, ttl: timedelta | None = None) -> SpotBalances:
    """The spot account's balances of both assets, from one read of every asset."""
    base, quote = self.symbol.rsplit('-', 1)
    rows = await self.shared.balances(ttl=ttl)
    return SpotBalances(
      base=parse_balance(rows, base), quote=parse_balance(rows, quote)
    )

  def candles(
    self, interval: CandleInterval, start: datetime, end: datetime
  ) -> PaginatedResponse[Candle]:
    """Trade candles opening in `[start, end)`, oldest first, up to 1000 per page. How far
    back they go depends on the interval: 7 days for `1m`.

    Raises:
      BadRequest: A page is older than BingX serves.
    """
    self.check_candles(interval, start, end)
    return PaginatedResponse(
      history.candles(self.shared, self.symbol, interval, start, end)
    )

  async def query_order(self, id: str) -> OrderState | None:
    """Look an order up by id, open or done. `None` does not prove there is no order: a
    cancelled one can be missing for a while. Do not poll a missing order quickly: BingX
    blocks a call that keeps failing."""
    return await trading.query_order(self.shared, self.symbol, id)

  async def open_orders(self) -> Sequence[OrderState]:
    """The account's resting limit orders of the pair."""
    return await trading.open_orders(self.shared, self.symbol)

  def random_client_order_id(self) -> str:
    """32 random hexadecimal digits: BingX takes 1 to 40 letters, digits or underscores."""
    return uuid4().hex

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    """Send an order: `LIMIT` rests until cancelled, `POST_ONLY` never takes, `MARKET` is
    an immediate-or-cancel limit at `price`.

    `filled_qty` is set at once when BingX says the order is done. Else `confirm` reads
    the order until it is, only every 10 seconds while BingX does not find it.

    Use a new client order ID for every order. BingX can answer a used one with its first
    order and place nothing, so an order with an ID of yours is read back once. If that
    fails, `filled_qty` is `None`.

    Raises:
      OrderRejected: BingX refused the order: nothing rests.
      BadRequest: The client order ID was used before, or may have been, and the earlier
        order may rest; or the request is invalid and was not sent.
      ApiError: The outcome is unknown: this order may rest.
      ValueError: The price or the size is off its step, or a `bingx` setting is given.
    """
    lookups = trading.Lookups(self.shared, self.symbol)
    response = await trading.place_order(
      lookups, order, await self.rules(), settings=settings
    )
    return await trading.confirmed(response, lookups, confirm)

  async def place_orders(
    self,
    orders: Sequence[Order],
    *,
    settings: Settings = {},
    confirm: timedelta | None = None,
  ) -> Sequence[OrderResponse | Exception]:
    """Place every order, 10 at once with a second between groups, as many as BingX
    allows. `confirm` then waits for all of them together. More than 10 orders that are
    not done take turns, 10 reads a second, so give it a second for every 10 and one
    more: an order not read in time has `filled_qty` `None`."""
    lookups = trading.Lookups(self.shared, self.symbol)

    async def place(order: Order) -> OrderResponse:
      """Place one order."""
      return await trading.place_order(
        lookups, order, await self.rules(), settings=settings
      )

    results = await trading.in_groups(orders, place, size=trading.PLACES_PER_SECOND)
    pending = sum(
      isinstance(result, OrderResponse) and result.filled_qty is None
      for result in results
    )
    groups = ceil(pending / trading.READS_PER_SECOND)
    pause = groups if groups > 1 else 0
    return await confirm_each(
      orders,
      results,
      lambda _, placed: trading.confirmed(placed, lookups, confirm, pause=pause),
    )

  async def replace_order(
    self, id: str, order: Order, *, settings: Settings = {}
  ) -> OrderResponse:
    """Cancel, then place. An order that `place_order` refuses with a `ValueError` is
    refused before the cancel, so `id` keeps resting.

    Raises:
      BadRequest: As in `place_order`, or the client order ID is that of `id`, which
        is done, and nothing was placed.
    """
    trading.order_request(self.symbol, order, await self.rules(), settings=settings)
    response = await super().replace_order(id, order, settings=settings)
    if response.id == id:
      raise BadRequest(
        'The client order id belongs to the order replaced', response.details
      )
    return response

  async def replace_orders(
    self, orders: Sequence[tuple[str, Order]], *, settings: Settings = {}
  ) -> Sequence[OrderResponse | Exception]:
    """Replace every order, 5 at once with a second between groups, as many cancels as
    BingX allows."""

    async def replace(item: tuple[str, Order]) -> OrderResponse:
      """Replace one order."""
      id, order = item
      return await self.replace_order(id, order, settings=settings)

    return await trading.in_groups(orders, replace, size=trading.CANCELS_PER_SECOND)

  async def cancel_order(self, id: str, *, settings: Settings = {}) -> Any:
    """Cancel by id.

    Raises:
      OrderNotFound: The order is not open.
    """
    return await trading.cancel_order(self.shared, self.symbol, id)

  async def cancel_orders(self, ids: Sequence[str], *, settings: Settings = {}) -> Any:
    """Cancel every order, 5 at once with a second between groups, as many as BingX
    allows. All are tried; then the first error is raised, an `OrderNotFound` only when
    there is no other: after another error, an order may still rest.

    Not BingX's batch cancel, whose reply does not say which order failed.
    """

    async def cancel(id: str) -> Any:
      """Cancel one order."""
      return await self.cancel_order(id, settings=settings)

    results = await trading.in_groups(ids, cancel, size=trading.CANCELS_PER_SECOND)
    errors = [result for result in results if isinstance(result, Exception)]
    if errors:
      raise min(errors, key=lambda error: isinstance(error, OrderNotFound))
    return results

  async def cancel_open_orders(self, *, settings: Settings = {}) -> Any:
    """Cancel every open order of the account on the pair, in one request: stop and
    trigger orders included."""
    return await trading.cancel_open_orders(self.shared, self.symbol)

  async def cancel_all_after(self, after: timedelta) -> CancelAfter:
    """Set the account's timer, in whole seconds from 10 to 120; `timedelta(0)` disarms
    it. When it fires, BingX cancels every spot order of the account.

    Raises:
      BadRequest: `after` is not a whole number of seconds, or outside 10 to 120 s.
      ApiError: BingX did not confirm it: the timer may not be set.
    """
    return await trading.cancel_all_after(self.shared, after)

  def trades_history(self, start: datetime, end: datetime) -> PaginatedResponse[Trade]:
    """The account's fills of the last 7 days, oldest first, fees in the asset received.
    They carry no client order ID.

    Raises:
      ValueError: `start` is more than 7 days ago, by over a minute.
    """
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
    """The account's new fills on this market, from the one stream every market of the
    account shares.

    Raises:
      MissingData: BingX sent a fill without saying whether it was as maker.
    """
    return history.trades_stream(
      self.shared, self.symbol, queue_size=queue_size, overflow=overflow
    )
