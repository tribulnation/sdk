"""Market methods whose shape is the same on KuCoin spot and linear perpetuals."""

from abc import abstractmethod
import asyncio
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing_extensions import (
  Any,
  AsyncContextManager,
  AsyncIterable,
  Awaitable,
  Iterator,
  Sequence,
)

from typed_kucoin import KuCoin
from tribulnation.sdk.core import (
  Error,
  OrderNotFound,
  OrderRejected,
  OverflowPolicy,
  PositionLimitExceeded,
)
from tribulnation.sdk.market._confirm import wait_final
from tribulnation.sdk.market import (
  Book,
  Market,
  Order,
  OrderResponse,
  OrderState,
  Settings,
  Trade,
)
from ..errors import POSITION_LIMIT_CODES, error_code, not_found, refused
from . import books
from .candles import CANDLE_INTERVALS
from .common import OrderEvent, Public, Scope
from .fills import connect_orders
from .orders import (
  KucoinSettings,
  NativeOrder,
  kucoin_settings,
  native_order,
  random_client_oid,
)
from .transport import Unacknowledged

TRADES_WINDOW = timedelta(days=7)
"""The widest `startAt`/`endAt` span either fills endpoint accepts."""
BATCH = 20
"""Most orders one batch placement takes, on either product line."""


def windows(
  start: datetime, end: datetime, now: datetime
) -> Iterator[tuple[datetime, datetime]]:
  """Inclusive millisecond windows of at most `TRADES_WINDOW` covering `[start, min(end, now)]`."""
  horizon = min(end, now)
  lower = start
  while lower <= horizon:
    upper = min(lower + TRADES_WINDOW - timedelta(milliseconds=1), horizon)
    yield lower, upper
    lower = upper + timedelta(milliseconds=1)


def refusal(exc: Error) -> OrderRejected:
  """The `OrderRejected` for a definitive refusal; `PositionLimitExceeded` for its codes."""
  if error_code(exc) in POSITION_LIMIT_CODES:
    return PositionLimitExceeded(*exc.args)
  else:
    return OrderRejected(*exc.args)


@dataclass(frozen=True, kw_only=True)
class NativeMarket(Public, Market):
  """One native symbol of either product line."""

  symbol: str
  CANDLE_INTERVALS = CANDLE_INTERVALS

  @property
  @abstractmethod
  def scope(self) -> Scope:
    """The product line this symbol trades on."""

  @property
  @abstractmethod
  def multiplier(self) -> Decimal:
    """Base units per native quantity unit: `1` on spot, the contract size on perpetuals."""

  @property
  def client(self) -> KuCoin:
    """The shared typed client."""
    return self.shared.client

  @property
  def market_id(self) -> str:
    """Keep the native KuCoin symbol."""
    return self.symbol

  @property
  def exchange_id(self) -> str:
    """`spot` or `perp`, the Catalogue's explicit exchange IDs."""
    return self.scope

  @abstractmethod
  def submit(self, order: NativeOrder) -> Awaitable[OrderResponse]:
    """Send one validated order, raising venue errors untranslated by `place_order`."""

  @abstractmethod
  def cancel(self, id: str) -> Awaitable[object]:
    """Cancel one native order by its KuCoin order ID, raising translated errors."""

  @abstractmethod
  def fetch_order(self, id: str) -> Awaitable[OrderState | None]:
    """Read one native order of this symbol, `None` when it belongs to another."""

  @abstractmethod
  def fetch_client_order(self, client_oid: str) -> Awaitable[OrderState | None]:
    """Read one order of this symbol by its client order ID over REST; `None` when it
    belongs to another symbol. A missing order may raise instead."""

  @abstractmethod
  def event_trade(self, event: OrderEvent) -> Trade | None:
    """The fill an order push of this symbol reports, if any."""

  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    """Fetch up to 100 public price levels per side, in base units."""
    return await books.depth(
      self.shared, self.exchange_id, self.symbol, self.multiplier, levels=levels
    )

  def depth_stream(
    self,
    *,
    levels: int | None = None,
    queue_size: int = 1,
    overflow: OverflowPolicy = 'latest',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Book]]:
    """Subscribe to up to five levels with bounded per-subscriber buffering."""
    return books.depth_stream(
      self.shared,
      self.exchange_id,
      self.symbol,
      self.multiplier,
      levels=levels,
      queue_size=queue_size,
      overflow=overflow,
    )

  def random_client_order_id(self) -> str:
    """128 random bits as 32 hex digits, within KuCoin's 40-character `clientOid`."""
    return random_client_oid()

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    """Place a `LIMIT` (GTC), `POST_ONLY` (`postOnly`) or `MARKET` (IOC limit at the price) order.

    `settings={'kucoin': {'time_in_force': 'IOC'}}` sends a `LIMIT` order
    immediate-or-cancel at its price, read back and confirmed as a `MARKET` order is;
    `{'reduce_only': True}` sends `reduceOnly` on perpetuals (see `KucoinSettings`).
    The order and its settings are validated first; nothing is rounded. Without a
    `client_order_id`, a random one is sent.

    Over the trade WebSocket (`order_transport='ws'`), `details` also carries KuCoin's
    gateway receive and send times (`inTime`, `outTime`). When the frame was sent but no
    reply came, the order is looked up once by its client order ID: found, it is
    returned (or refused when it already ended with nothing filled); not found, the
    `NetworkError` is raised, since the order may still arrive. It is never sent twice.
    `confirm` as in `Market.place_order`.

    Raises:
      ValueError: The order is off the tick or step grid, below the minimum size or
        notional, above the maximum, or (perpetuals) not a whole number of contracts;
        or the `kucoin` settings name an unknown key or value, ask `reduce_only` of a
        spot market, or set `time_in_force` on an order other than `LIMIT`. Nothing is
        sent.
      OrderRejected: KuCoin refused it with a definitive code, or answered that it ended
        with nothing filled (a crossing post-only or an unmatched IOC, where KuCoin
        reports the outcome at placement).
      PositionLimitExceeded: The refusal says the position limit is reached.
      NetworkError: KuCoin could not be reached, or the order may rest without an answer.
    """
    venue = kucoin_settings(settings, scope=self.scope)
    native = native_order(order, await self.rules(), venue)
    try:
      response = await self.submit(native)
    except Unacknowledged as exc:
      response = await self.reconcile(native, exc)
    except Error as exc:
      if refused(exc):
        raise refusal(exc) from exc
      raise
    return await self._confirm(order, response, settings, confirm)

  async def reconcile(self, order: NativeOrder, exc: Unacknowledged) -> OrderResponse:
    """The order an unanswered placement created, found by its client order ID.

    Raises:
      OrderRejected: The order exists but already ended with nothing filled.
      Unacknowledged: `exc`, when the lookup finds nothing or fails.
    """
    try:
      state = await self.fetch_client_order(order.client_oid)
    except Error:
      state = None
    if state is None:
      raise exc
    elif not state.active and state.filled_qty == 0:
      raise OrderRejected(f'Order {state.id} ended with nothing filled', state.details)
    else:
      return OrderResponse(
        id=state.id,
        details=state.details,
        filled_qty=None if state.active else abs(state.filled_qty),
      )

  async def place_orders(
    self,
    orders: Sequence[Order],
    *,
    settings: Settings = {},
    confirm: timedelta | None = None,
  ) -> Sequence[OrderResponse | Exception]:
    """Place several orders, each as `place_order` does, one result per order.

    Raises:
      ValueError: The `kucoin` settings are refused (see `place_order`); nothing is
        sent.
    """
    venue = kucoin_settings(settings, scope=self.scope)
    results: list[OrderResponse | Exception] = []
    for offset in range(0, len(orders), BATCH):
      batch = orders[offset : offset + BATCH]
      results.extend(await self.place_batch(batch, settings=settings, venue=venue))

    async def one(
      order: Order, result: OrderResponse | Exception
    ) -> OrderResponse | Exception:
      if isinstance(result, Exception):
        return result
      return await self._confirm(order, result, settings, confirm)

    return await asyncio.gather(
      *[one(order, result) for order, result in zip(orders, results, strict=True)]
    )

  async def _confirm(
    self,
    order: Order,
    response: OrderResponse,
    settings: Settings,
    confirm: timedelta | None,
  ) -> OrderResponse:
    """`confirm` one placed order: a reply `reply_final` declares final answers at
    once, any other is polled through `query_order` until no longer active."""
    if confirm is None or (
      response.filled_qty is not None
      and self.reply_final(order, response, settings=settings)
    ):
      return response

    async def read() -> Decimal | None:
      state = await self.query_order(response.id)
      return abs(state.filled_qty) if state is not None and not state.active else None

    return replace(response, filled_qty=await wait_final(response.id, read, confirm))

  async def place_batch(
    self, orders: Sequence[Order], *, settings: Settings, venue: KucoinSettings
  ) -> Sequence[OrderResponse | Exception]:
    """Place up to `BATCH` orders; `venue` is `settings['kucoin']` as `place_orders`
    checked it. The default sends them one by one through `place_order`."""
    return await super().place_orders(orders, settings=settings)

  async def replace_order(
    self, id: str, order: Order, *, settings: Settings = {}
  ) -> OrderResponse:
    """Replace resting order `id` with `order`: cancel, then place, as
    `Market.replace_order` does, once `order` and its settings pass `place_order`'s
    checks.

    Raises:
      ValueError: `order` or its `kucoin` settings are refused (see `place_order`);
        nothing is sent and `id` still rests.
    """
    native_order(order, await self.rules(), kucoin_settings(settings, scope=self.scope))
    return await super().replace_order(id, order, settings=settings)

  async def replace_orders(
    self, orders: Sequence[tuple[str, Order]], *, settings: Settings = {}
  ) -> Sequence[OrderResponse | Exception]:
    """Replace several resting orders, each as `replace_order` does: one result per
    `(id, order)`, an invalid order's `ValueError` among them with its `id` untouched.

    Raises:
      ValueError: The `kucoin` settings are refused (see `place_order`); nothing is
        sent.
    """
    kucoin_settings(settings, scope=self.scope)
    return await super().replace_orders(orders, settings=settings)

  def reply_final(
    self, order: Order, response: OrderResponse, *, settings: Settings
  ) -> bool:
    """Whether a placement's `filled_qty` is final: here always once it is set.

    Perpetual and UTA placements set it only from a read-back that found the IOC
    (`MARKET`, or `LIMIT` with the `IOC` setting) done, and an unanswered placement
    only from a lookup that found the order no longer active; anything else leaves it
    `None`, which confirmation resolves by polling `query_order`. Classic spot, whose
    synchronous reply also reports a resting order's fill, narrows this.
    """
    return True

  async def cancel_order(self, id: str, *, settings: Settings = {}) -> Any:
    """Cancel one order and return KuCoin's acknowledgement.

    Over the trade WebSocket the acknowledgement also carries `inTime` and `outTime`; a
    cancel sent without a reply is sent again over REST.

    Raises:
      OrderNotFound: KuCoin answered that the order does not exist or already finished.
    """
    try:
      return await self.cancel(id)
    except Error as exc:
      if not_found(exc):
        raise OrderNotFound(*exc.args) from exc
      raise

  async def query_order(self, id: str) -> OrderState | None:
    """Read one order of this symbol, finished ones too; `None` when KuCoin has none.

    Cancelled orders stay readable for days, not forever.
    """
    try:
      return await self.fetch_order(id)
    except Error as exc:
      if not_found(exc):
        return None
      raise

  def trades_stream(
    self,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Trade]]:
    """Subscribe to this symbol's fills from the account's private order channel.

    Fills carry the order and client order IDs and the liquidity role (the fee type
    charged), but no fee: KuCoin's order pushes do not report it. `trades_history`
    does. A dropped connection fails the stream with `NetworkError`; subscribing again
    reconnects.
    """
    return self.shared.stream(
      self.scope,
      lambda: connect_orders(self.shared, self.scope),
      select=self.event_trade,
      queue_size=queue_size,
      overflow=overflow,
    )
