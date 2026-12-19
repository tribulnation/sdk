"""The perpetual Market object; market ids are the venue's instrument names."""

import logging
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import asyncio

from typing_extensions import Any, AsyncContextManager, AsyncIterable, Sequence
from typed_evedex.schemas import Instrument, TradingFees, User
from tribulnation.sdk.core import OverflowPolicy, PaginatedResponse
from tribulnation.sdk.market._confirm import wait_final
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

from ..core import (
  COLLATERAL,
  FUNDING_SETTLEMENT,
  random_client_order_id,
  tradable,
)
from . import account, books, history, orders
from .orders import replace_many
from .common import FINAL, Public, signed

log = logging.getLogger(__name__)

NO_FUNDING_HISTORY = 'EVEDEX publishes no funding-rate history: only the current rate'
NO_FUNDING_PAYMENTS = (
  "EVEDEX funding payments are not supported: the account ledger's `fundingRate` "
  'entries name no instrument'
)


def index_price(row: Instrument) -> Decimal:
  """The instrument's index price: its base coin's `avgLastPrice` times `lotSize`."""
  return row['from']['avgLastPrice'] * row['lotSize']


def next_settlement(now: datetime) -> datetime:
  """The next whole UTC hour after `now`: EVEDEX settles funding hourly."""
  hour = now.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
  return hour + FUNDING_SETTLEMENT


def next_funding(row: Instrument, *, now: datetime) -> NextFunding:
  """The next hourly settlement: the current rate, computed every
  `fundingRateInterval` hours, pro-rated to one hour (EVEDEX's documented
  `FR / 8` per hourly settlement); positive when longs pay."""
  return NextFunding(
    rate=row['fundingRate'] / row['fundingRateInterval'],
    time=next_settlement(now),
    interval=FUNDING_SETTLEMENT,
  )


def account_fees(user: User) -> Fees:
  """The account's rates: its personal overrides where set, else the `tradingFees`
  that apply to it."""
  rates: TradingFees = user['tradingFees']
  personal = user['personalTradingFees'] or {}
  return Fees.symmetric(
    maker=personal.get('makerFee', rates['maker']),
    taker=personal.get('takerFee', rates['taker']),
  )


@dataclass(frozen=True, kw_only=True)
class EvedexPerpMarket(Public, PerpMarket):
  """A USDT-margined perpetual, on the account's one cross-margin balance."""

  name: str
  """The instrument's name (`BTCUSD`)."""
  CANDLE_INTERVALS = history.CANDLE_INTERVALS

  @property
  def market_id(self) -> str:
    """The instrument's name."""
    return self.name

  @property
  def exchange_id(self) -> str:
    """The perpetual exchange."""
    return 'perp'

  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    """The aggregated REST book, at most 100 levels per side, stamped with its time.

    Args:
      levels: Keep at most this many levels per side.
      settings: Unused: EVEDEX has no depth settings.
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
    """The venue's whole book on every publication, at most 100 levels per side.
    Consumers of one market share a single upstream.

    Args:
      levels: Keep at most this many levels per side.
      queue_size: Books buffered for this subscriber.
      overflow: What to do when the buffer is full.
      settings: Unused: EVEDEX has no depth settings.
    """
    return books.depth_stream(
      self.shared, self.name, levels=levels, queue_size=queue_size, overflow=overflow
    )

  async def rules(self, *, refetch: bool = False) -> Rules:
    """Tick (`priceIncrement`), step (`quantityIncrement`), minimum and maximum
    quantity, minimum notional (`minVolume`) and the instrument's standard fee rates.
    `api` is open for every account (`trading` `all` or `schedule`, the session open
    and the matcher active). The relative price bounds are the mark-price band,
    `markPriceLimit` either side of the mark (±30% on most instruments; a buy 7% under
    the mark was accepted on mainnet, 2026-11-19). The absolute range the venue
    accepts now (`minPrice`/`maxPrice`) and the leverage tiers stay in `details`."""
    row = await self.shared.instrument(self.name, refetch=refetch)
    fees = row['fees']
    return Rules(
      fee_asset=COLLATERAL,
      tick_size=row['priceIncrement'],
      step_size=row['quantityIncrement'],
      fixed_min_qty=row['minQuantity'],
      min_value=row['minVolume'],
      max_qty=row['maxQuantity'],
      rel_min_price=1 - row['markPriceLimit'],
      rel_max_price=1 + row['markPriceLimit'],
      fees=Fees.symmetric(maker=fees['maker'], taker=fees['taker']),
      api=tradable(row),
      details={
        'type': row['type'],
        'trading': row['trading'],
        'marketState': row['marketState'],
        'matcherState': row['matcherState'],
        'minPrice': row['minPrice'],
        'maxPrice': row['maxPrice'],
        'markPriceLimit': row['markPriceLimit'],
        'maxLeverage': row['maxLeverage'],
        'leverageLimit': row['leverageLimit'],
        'lotSize': row['lotSize'],
      },
    )

  async def fees(self, *, refetch: bool = False) -> Fees:
    """The account's maker and taker rates, the same on every market and side.

    Raises:
      AuthError: The client is public.
    """
    user = await account.me(self.shared, ttl=None)
    return account_fees(user)

  def candles(
    self, interval: CandleInterval, start: datetime, end: datetime
  ) -> PaginatedResponse[Candle]:
    """Trade candles opening in `[start, end)`, from the venue's newest-first walk;
    volume in the base asset and the quote coin (USD)."""
    self.check_candles(interval, start, end)
    return PaginatedResponse(
      history.candles(self.shared, self.name, interval, start, end)
    )

  async def query_order(self, id: str) -> OrderState | None:
    """Look an order up by id, open or closed."""
    return await orders.query_order(self.shared, self.name, id)

  async def open_orders(self) -> Sequence[OrderState]:
    """The account's open orders on the market, with their fill progress."""
    return await orders.open_orders(self.shared, self.name)

  def random_client_order_id(self) -> str:
    """A fresh venue order id (`DDDDD:<26 hex>`), sent as the order's own id."""
    return random_client_order_id()

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    """Sign and send a limit order at the account's leverage on the market: `LIMIT`
    rests until cancelled (or `settings['evedex']['time_in_force']`), `MARKET` is an
    immediate-or-cancel limit at `price`. See `orders.place_order`.

    `client_order_id` becomes the order's id, so it must be a venue order id
    (`random_client_order_id()`). The leverage is the one `set_leverage` set, else the
    last positions answer read, of any age (`account.order_leverage`), so an order is
    one request once either is stored (the instrument record is cached). `confirm` as
    in `Market.place_order`: a reply that already shows the order done (`FILLED`,
    `CANCELLED`, `EXPIRED`) is its fill; the usual `NEW` is confirmed by polling
    `query_order`.

    Raises:
      RateLimited: The venue refused the request for its rate limit; not an
        `OrderRejected`. Whether the order was placed is not known: look it up by its
        client order id, when one was given.
    """
    row = await self.shared.instrument(self.name)
    leverage = await account.order_leverage(self.shared, row)
    response = await orders.place_order(
      self.shared, row, order, leverage=leverage, settings=settings.get('evedex', {})
    )
    if confirm is None or (
      response.filled_qty is not None and response.details['status'] in FINAL
    ):
      return response

    async def read() -> Decimal | None:
      state = await self.query_order(response.id)
      return abs(state.filled_qty) if state is not None and not state.active else None

    # The venue knows a placed order only 0.1 to 0.2 s after accepting it, and an IOC
    # ended within 0.4 s (demo, 2026-12-01): an earlier poll only spends requests.
    # Polls back off to one a second, sparing the account's request limit.
    fill = await wait_final(
      response.id,
      read,
      confirm,
      first=timedelta(milliseconds=200),
      cap=timedelta(seconds=1),
    )
    return replace(response, filled_qty=fill)

  async def replace_order(
    self, id: str, order: Order, *, settings: Settings = {}
  ) -> OrderResponse:
    """Replace resting order `id` with `order`, natively where the venue can.

    A `LIMIT` naming no other client order id, nor a time in force but `GTC`, amends
    `id` in place (`replace_limit`): one heavy request, no lookup, and the response's
    id is `id` itself. Any other order takes the SDK default, cancel then place, whose
    id is the new order's. A failed amend never falls back to cancel then place.

    Preconditions of the amend, which the venue does not check and this method does
    not look up: `order` is on `id`'s side (the venue keeps the side and takes an
    unsigned quantity), and `id` has filled nothing (whether the venue's `quantity`
    is the new total or what rests from now on is unverified). A fill racing the
    amend is kept: the order rests `order`'s size from then on, or less if the
    venue's quantity is the order's total.

    Raises:
      NotImplementedError: A `POST_ONLY` order, refused before anything is sent; `id`
        still rests.
      ValueError: Zero size, non-positive or off-grid price or size, or a client
        order id that is not a venue order id; nothing was sent.
      OrderNotFound: The venue does not know `id` (`order_not_found_error`: filled,
        cancelled or unknown); nothing was placed.
      RateLimited: The venue refused the amend for its rate limit; `id` may still rest
        at its old price and size.
      BadRequest: The venue refused the amend; `id` may still rest at its old price
        and size (look it up to know).
      ApiError: Any other venue error, or the default's (see `Market.replace_order`).
      NetworkError: The venue could not be reached; `id` may rest at either terms.
    """
    if order['type'] == 'POST_ONLY':
      raise NotImplementedError(orders.POST_ONLY_REFUSED)
    row = await self.shared.instrument(self.name)
    orders.checked(row, order)
    if orders.amendable(id, order, settings.get('evedex', {})):
      return await orders.replace_order(self.shared, row, id, order)
    else:
      return await super().replace_order(id, order, settings=settings)

  async def replace_orders(
    self, orders: Sequence[tuple[str, Order]], *, settings: Settings = {}
  ) -> Sequence[OrderResponse | Exception]:
    """Replace several resting orders, each as `replace_order` does: one result per
    `(id, order)`, the response or its error, in order.

    Invalid entries are refused before anything is sent and nothing is looked up;
    the entries that can be amended in place (with `replace_order`'s preconditions) go
    in one `replace_limit_batch` request per 50 (an `Order not found` failure is
    `OrderNotFound`, any other an `ApiError`, its order possibly still resting), and the
    others are cancelled, then placed.
    """

    async def default(id: str, order: Order) -> OrderResponse:
      """Cancel then place, as the SDK default does."""
      return await super(EvedexPerpMarket, self).replace_order(
        id, order, settings=settings
      )

    evedex = settings.get('evedex', {})
    return await replace_many(self.shared, self.name, orders, default, evedex)

  async def cancel_order(self, id: str, *, settings: Settings = {}) -> Any:
    """Cancel by id.

    Raises:
      OrderNotFound: The venue does not know the id.
      RateLimited: The venue refused the request for its rate limit; the order may
        still rest.
    """
    return await orders.cancel_order(self.shared, id)

  async def cancel_open_orders(self, *, settings: Settings = {}) -> Any:
    """Cancel every open order of the account on the market, in one request."""
    return await orders.cancel_open_orders(self.shared, self.name)

  def trades_history(self, start: datetime, end: datetime) -> PaginatedResponse[Trade]:
    """The account's fills, with their fees in USDT (`usdt`)."""
    return PaginatedResponse(history.trades_history(self.shared, self.name, start, end))

  def trades_stream(
    self,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Trade]]:
    """The account's new fills on this market, from the wallet-authenticated
    `orderFills` channel, which every market shares; fills carry no fee.

    Raises:
      AuthError: The client has no wallet key.
    """
    return history.trades_stream(
      self.shared, self.name, queue_size=queue_size, overflow=overflow
    )

  async def perp_position(self, *, ttl: timedelta | None = None) -> PerpPosition:
    """The signed position and entry price."""
    return await account.perp_position(self.shared, self.name, ttl=ttl)

  async def perp_collateral(self, *, ttl: timedelta | None = None) -> PerpCollateral:
    """The account's one cross bucket, whatever the market."""
    return await account.collateral(self.shared, ttl=ttl)

  async def collateral_id(self) -> str:
    """The account's cross pool, `<account_id>:perp`, for every market."""
    return f'{self.account_id}:{self.exchange_id}'

  async def leverage(self, *, ttl: timedelta | None = None) -> Decimal:
    """The account's leverage setting on the market: the position record's; without
    one, the value `set_leverage` set (what orders sign), else 1. A record set from
    another client reads as that, while this client's orders keep signing its target."""
    return Decimal(await account.leverage(self.shared, self.name, ttl=ttl))

  async def set_leverage(self, leverage: Decimal):
    """Set the account's leverage on the market; the next `leverage()` reads it.

    Every order signs a leverage, which a position the order opens takes, so the
    value is also kept as the market's target: every later order of this client
    (every market of the account shares it) signs it, whatever the position record
    reads, and a market going flat or flipping cannot reopen at the venue's default
    of 1. The target lives in this client's memory: set it again after the client
    restarts (behind the engine's gateway, the gateway and its tasks restart
    together), and change it through this client, not another one, whose change
    this client's orders would sign back. A different target replacing one logs a
    warning; one above the market's maximum, or named by an order's refusal, is
    dropped with a warning.

    Raises:
      ValueError: `leverage` is not a positive whole number, or is above the market's
        `maxLeverage`.
      AuthError: The client is public.
    """
    await account.set_leverage(self.shared, self.name, leverage)
    log.info('%s: leverage set to %s', self.id, leverage)

  async def remaining_position_limit(
    self, *, ttl: timedelta | None = None
  ) -> RemainingPositionLimit:
    """The instrument's `leverageLimit` notional at the account's leverage, less the
    position held in each direction, at the mark price.

    Raises:
      NotImplementedError: The account has its own leverage limits.
    """
    row, user, rows = await asyncio.gather(
      self.shared.call(
        lambda: self.shared.client.exchange.market.instrument(self.name)
      ),
      account.me(self.shared, ttl=ttl),
      account.positions(self.shared, ttl=ttl),
    )
    p = account.record(rows, self.name)
    return account.remaining_position_limit(
      row,
      user=user,
      size=Decimal(0) if p is None else signed(p['side'], p['quantity']),
      leverage=account.setting(self.shared, p, self.name),
    )

  async def index(self, *, settings: Settings = {}) -> Decimal:
    """The instrument's index price: its base coin's `avgLastPrice` times `lotSize`."""
    row = await self.shared.call(
      lambda: self.shared.client.exchange.market.instrument(self.name)
    )
    return index_price(row)

  async def next_funding(self, *, ttl: timedelta | None = None) -> NextFunding:
    """The next hourly settlement: the instrument's current rate (computed every 8
    hours) pro-rated to one hour, at the next whole hour; positive when longs pay."""
    row = await self.shared.reads.read(
      ('instrument', self.name),
      lambda: self.shared.call(
        lambda: self.shared.client.exchange.market.instrument(self.name)
      ),
      ttl=ttl,
    )
    return next_funding(row, now=datetime.now(timezone.utc))

  def funding_rates(
    self, start: datetime | None = None, end: datetime | None = None
  ) -> PaginatedResponse[FundingRate]:
    """Not supported: EVEDEX publishes only the current rate."""
    raise NotImplementedError(NO_FUNDING_HISTORY)

  def funding_payments(
    self, start: datetime, end: datetime
  ) -> PaginatedResponse[FundingPayment]:
    """Not supported: the account ledger's funding entries name no instrument."""
    raise NotImplementedError(NO_FUNDING_PAYMENTS)
