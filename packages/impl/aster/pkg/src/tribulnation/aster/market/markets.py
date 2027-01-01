"""Spot and perpetual Market objects over native Aster symbols."""

from abc import abstractmethod
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import asyncio
import logging
import secrets
from typing_extensions import (
  Any,
  AsyncContextManager,
  AsyncIterable,
  Awaitable,
  ClassVar,
  Iterable,
  Literal,
  Sequence,
  TypedDict,
)
from pydantic import TypeAdapter, ValidationError
from typed_aster.futures import Futures
from typed_aster.futures.account.schemas import (
  FuturesAccount,
  FuturesAccountAsset,
  FuturesAccountPosition,
)
from typed_aster.futures.position.risk import PositionRisk
from typed_aster.futures.trade.place_order import Request as FuturesOrderRequest
from typed_aster.futures.trade.schemas import FuturesOrder
from typed_aster.futures.trade.user_trades import AccountTradeItem
from typed_aster.schemas import AccountInfo, AccountTrade, BatchError
from typed_aster.spot import Spot
from typed_aster.spot.market.exchange_info import SpotSymbol
from typed_aster.spot.trade.cancel_batch_orders import SpotBatchCancelledOrder
from typed_aster.spot.trade.place_order import Request as SpotOrderRequest
from typed_aster.spot.trade.schemas import SpotOrder
from tribulnation.sdk.core import (
  ApiError,
  BadRequest,
  Error,
  MissingData,
  OrderNotFound,
  OrderRejected,
  OverflowPolicy,
  PositionLimitExceeded,
  PaginatedResponse,
)
from tribulnation.sdk.util import inactive_fill, wait_final
from tribulnation.sdk.market import (
  POSITION_LIMIT_TTL,
  Book,
  CancelAfter,
  Candle,
  CandleInterval,
  Balance,
  ExchangeTrade,
  Fees,
  FundingPayment,
  FundingRate,
  Market,
  NextFunding,
  Order,
  OrderResponse,
  OrderState,
  PerpCollateral,
  PerpMarket as SDKPerpMarket,
  PerpPosition,
  RemainingPositionLimit,
  Rules,
  SpotBalances,
  SpotMarket as SDKSpotMarket,
  SpotRules,
  Settings,
  Trade,
)
from tribulnation.sdk.market.types.candles import candle_windows
from tribulnation.sdk.util import to_decimal, whole_leverage
from ..core import POSITION_RISK, Public, Scope, Shared
from .settings import Settings as AsterSettings
from .streams import (
  SOURCE_LEVELS,
  book_feed,
  book_time,
  connect_books,
  connect_trades,
  depth_source,
  depth_tier,
)

log = logging.getLogger(__name__)

DepthLimit = Literal[5, 10, 20, 50, 100, 500, 1000]
DEPTH_LIMITS: tuple[DepthLimit, ...] = (5, 10, 20, 50, 100, 500, 1000)
CANDLE_PAGE = 500
BATCH_SIZE = 10
"""Native maximum orders per batch cancellation."""
ORDER_NOT_FOUND = -2013
"""`Order does not exist`, answered by order queries and modifies."""
GONE_CODES = frozenset({-2011, ORDER_NOT_FOUND})
"""Codes for an order that no longer rests: `Unknown order sent` (cancels) and
`Order does not exist`."""
TRADES_WINDOW = timedelta(days=7)
"""Widest `userTrades` time window; a wider one is refused with `-4165`."""
TRADES_PAGE = 1000
AMBIGUOUS_CODES = frozenset({-1000, -1001, -1006, -1007, -1008})
"""UNKNOWN, DISCONNECTED, UNEXPECTED_RESP, TIMEOUT and server-busy: Binance-style codes
under which the order's execution status is unknown, even on a `4XX`."""
DEAD_STATUSES = frozenset({'EXPIRED', 'REJECTED'})
"""Final statuses of an order that will never rest."""
FINAL_STATUSES = frozenset({'FILLED', 'CANCELED', 'EXPIRED', 'REJECTED'})
"""Statuses of an order that is no longer active: its `executedQty` is final."""
LEVERAGE_ABOVE_MAX = -2027
"""Aster refusing an order because the symbol's leverage exceeds the maximum it now allows."""
POSITION_LIMIT_CODES = frozenset({-5018})
"""Refusals of an order that would take the position past a limit: `-5018` "You've
reached the maximum notional value limit for this symbol", the leverage bracket's
`maxNotional` (mainnet, 2026-11-16). `-2027` is not one: Aster answers it when the
symbol's leverage setting is above the maximum (see `lower_to_max_leverage`)."""
LEVERAGE_RECHECK = 10.0
"""Seconds a symbol's leverage check after a `-2027` stands: concurrent orders refused
together share one check and its outcome."""
INVALID_LEVERAGE = -4028
"""Aster refusing `remainingOpenableNotionalValue` because the leverage sent is above the
symbol's current maximum (`Invalid leverage`), e.g. an account's setting kept after Aster
lowered that maximum."""
MAX_LEVERAGE = 'leverageBracket'
"""First part of the `SharedReads` key of a symbol's maximum leverage, with the symbol."""
MAX_LEVERAGE_TTL = timedelta(minutes=15)
"""How long a symbol's maximum leverage is reused for its open-interest allowance."""
MAX_LEVERAGE_RETRY = 60.0
"""Seconds before a symbol's maximum leverage that failed to be read is asked again."""


class ErrorBody(TypedDict):
  """The native error payload of a rejected request."""

  code: int


error_body = TypeAdapter(ErrorBody)


def error_code(exc: BadRequest) -> int | None:
  """The native code of a typed-aster `BadRequest(status, payload)`, if present."""
  try:
    return error_body.validate_python(exc.args[1])['code']
  except (IndexError, ValidationError):
    return None


def cancelled(
  row: SpotBatchCancelledOrder | FuturesOrder | BatchError,
) -> SpotBatchCancelledOrder | FuturesOrder | Exception:
  """One batch cancel's acknowledgement, or its error as an exception."""
  if 'code' not in row:
    return row
  elif row['code'] in GONE_CODES:
    return OrderNotFound(row['msg'], row)
  else:
    return BadRequest(row['msg'], row)


def rejected(exc: BadRequest) -> bool:
  """Whether a placement `BadRequest` is the venue refusing the order outright.

  Aster answers malformed or refused requests with a `4XX` `{code, msg}` body before the
  order reaches the matching engine. The codes in `AMBIGUOUS_CODES`, a `408`, or a body
  without a code leave the outcome unknown.
  """
  code = error_code(exc)
  return (
    code is not None
    and code not in AMBIGUOUS_CODES
    and bool(exc.args)
    and exc.args[0] != 408
  )


def refusal(exc: BadRequest) -> OrderRejected:
  """The `OrderRejected` for a definitive refusal (see `rejected`): `PositionLimitExceeded` for the codes in `POSITION_LIMIT_CODES`."""
  if error_code(exc) in POSITION_LIMIT_CODES:
    return PositionLimitExceeded(*exc.args)
  else:
    return OrderRejected(*exc.args)


def leverage_above_max(exc: OrderRejected) -> bool:
  """Whether Aster refused an order because the symbol's leverage is above its maximum (`-2027`)."""
  cause = exc.__cause__
  return isinstance(cause, BadRequest) and error_code(cause) == LEVERAGE_ABOVE_MAX


def dead_on_arrival(row: SpotOrder | FuturesOrder) -> bool:
  """Whether a placement result is final with nothing filled, e.g. a GTX that would
  have crossed or an IOC (a `LIMIT` with the IOC setting, or a `MARKET`) with nothing
  to match at its price."""
  return row.get('status') in DEAD_STATUSES and row.get('executedQty') == 0


def order_state(row: SpotOrder | FuturesOrder) -> OrderState:
  """Map a native order with signed base quantities."""
  if 'price' not in row or 'origQty' not in row or 'executedQty' not in row:
    raise MissingData(
      'Aster order lacks its price or quantities',
      market_id=row['symbol'],
      field='price/origQty/executedQty',
    )
  sign = 1 if row['side'] == 'BUY' else -1
  return OrderState(
    id=str(row['orderId']),
    price=row['price'],
    qty=sign * row['origQty'],
    filled_qty=sign * row['executedQty'],
    active=row['status'] in ('NEW', 'PARTIALLY_FILLED'),
    details=row,
  )


def parse_trade(row: AccountTradeItem | AccountTrade) -> Trade:
  """Map one spot or perpetual account trade with a signed base quantity.

  The fee keeps the fill's own `commissionAsset`: spot fills pay in the asset they
  deliver, so it differs between buys and sells.

  Raises:
    MissingData: The row lacks its side or maker flag, or has a fee amount without
      its asset (or vice versa). An incomplete trade is never emitted.
  """
  if 'side' not in row or 'maker' not in row:
    raise MissingData(
      'Aster trade lacks its side or maker flag',
      market_id=row['symbol'],
      field='side/maker',
    )
  fee = None
  if 'commission' in row and 'commissionAsset' in row:
    fee = Trade.Fee(amount=row['commission'], asset=row['commissionAsset'])
  elif 'commission' in row or 'commissionAsset' in row:
    raise MissingData(
      'Aster trade has an incomplete commission',
      market_id=row['symbol'],
      field='commission/commissionAsset',
    )
  return Trade(
    id=str(row['id']),
    order_id=str(row['orderId']),
    price=row['price'],
    qty=row['qty'] if row['side'] == 'BUY' else -row['qty'],
    time=row['time'],
    maker=row['maker'],
    fee=fee,
    details=row,
  )


def exchange_trade(row: AccountTradeItem | AccountTrade) -> ExchangeTrade:
  """Map one account trade, keeping its native symbol as the market ID."""
  return ExchangeTrade(**vars(parse_trade(row)), market_id=row['symbol'])


def trade_windows(
  start: datetime, end: datetime, now: datetime
) -> Iterable[tuple[datetime, datetime]]:
  """Inclusive `userTrades` windows of at most seven days covering `[start, end]`.

  The venue refuses a future `startTime` and an `endTime` well ahead of now, so the
  walk stops at `now`.
  """
  horizon = min(end, now)
  lower = start
  while lower <= horizon:
    upper = min(lower + TRADES_WINDOW, horizon)
    yield lower, upper
    lower = upper + timedelta(milliseconds=1)


async def spot_trade_rows(
  shared: Shared, lower: datetime, upper: datetime
) -> AsyncIterable[Sequence[AccountTrade]]:
  """Every spot fill of the account within inclusive `[lower, upper]`, any symbol.

  Without a symbol, the order of `fromId` across symbols is unverified, so a window
  that fills a page is halved and requested again instead of walked by ID. Each
  request is retried on its own.

  Raises:
    ApiError: A single millisecond holds a full page, which halving cannot split.
  """
  pending = [(lower, upper)]
  while pending:
    lo, hi = pending.pop()
    rows = await shared.call(
      lambda: shared.client.spot.trade.user_trades(
        start_time=lo, end_time=hi, limit=TRADES_PAGE
      )
    )
    if len(rows) < TRADES_PAGE:
      if rows:
        yield rows
      continue
    if hi - lo < timedelta(milliseconds=1):
      raise ApiError('Aster spot fills fill a page within one millisecond')
    middle = lo + (hi - lo) / 2
    middle = middle.replace(microsecond=middle.microsecond // 1000 * 1000)
    pending.append((middle + timedelta(milliseconds=1), hi))
    pending.append((lo, middle))


def spot_balance(info: AccountInfo, asset: str) -> Balance:
  """One spot asset's balance: free plus locked in open orders, and the free part.
  An unlisted asset holds zero."""
  for row in info['balances']:
    if row['asset'] == asset:
      return Balance(total=row['free'] + row['locked'], free=row['free'])
  return Balance(total=Decimal(0), free=Decimal(0))


def one_way_row(
  positions: Sequence[FuturesAccountPosition], symbol: str
) -> FuturesAccountPosition:
  """The symbol's single one-way (`BOTH`) row of the futures account.

  Raises:
    NotImplementedError: The symbol has hedge-mode (`LONG`/`SHORT`) rows.
    MissingData: The account lists no row for the symbol.
  """
  rows = [p for p in positions if p['symbol'] == symbol]
  if any(p['positionSide'] != 'BOTH' for p in rows):
    raise NotImplementedError('Aster hedge-mode positions are not supported')
  if len(rows) != 1:
    raise MissingData(
      'Aster account information omits the symbol', market_id=symbol, field='positions'
    )
  return rows[0]


def isolated_equity(row: FuturesAccountPosition) -> Decimal:
  """An isolated position's own margin: its isolated wallet plus unrealized PnL."""
  return row['isolatedWallet'] + row['unrealizedProfit']


def notional_leverage(notional: Decimal, equity: Decimal) -> Decimal:
  """Position notional over equity; zero when the bucket has no positive equity."""
  return notional / equity if equity > 0 else Decimal(0)


def asset_row(account: FuturesAccount, asset: str) -> FuturesAccountAsset:
  """The account's row of one margin asset.

  Raises:
    ApiError: The account lists no row for the asset.
  """
  row = next((r for r in account['assets'] if r['asset'] == asset), None)
  if row is None:
    raise ApiError(f'Aster account information omits {asset}')
  return row


def joint_collateral(account: FuturesAccount) -> PerpCollateral:
  """The cross-margin bucket in Multi-Assets mode, in USDT: every margin asset backs every
  cross position."""
  return cross_collateral(
    account['positions'],
    equity=account['totalMarginBalance'],
    free=account['availableBalance'],
    initial=account['totalInitialMargin'],
    maintenance=account['totalMaintMargin'],
  )


def asset_collateral(
  account: FuturesAccount, asset: str, positions: Sequence[FuturesAccountPosition]
) -> PerpCollateral:
  """The cross-margin bucket of one asset in Single-Asset mode, in that asset.

  Args:
    positions: The positions of the contracts margined in the asset.
  """
  row = asset_row(account, asset)
  return cross_collateral(
    positions,
    equity=row['marginBalance'],
    free=row['availableBalance'],
    initial=row['initialMargin'],
    maintenance=row['maintMargin'],
  )


def cross_collateral(
  positions: Sequence[FuturesAccountPosition],
  *,
  equity: Decimal,
  free: Decimal,
  initial: Decimal,
  maintenance: Decimal,
) -> PerpCollateral:
  """The cross-margin bucket of the positions that share the given figures.

  Isolated positions' own margin, initial and maintenance requirements are taken out of
  them, and leverage counts only cross positions' notional.
  """
  isolated = [p for p in positions if p['isolated']]
  cross_equity = equity - sum((isolated_equity(p) for p in isolated), Decimal(0))
  notional = sum(
    (abs(p['notional']) for p in positions if not p['isolated']), Decimal(0)
  )
  return PerpCollateral(
    equity=cross_equity,
    free_collateral=free,
    initial_margin=initial - sum((p['initialMargin'] for p in isolated), Decimal(0)),
    maintenance_margin=maintenance
    - sum((p['maintMargin'] for p in isolated), Decimal(0)),
    leverage=notional_leverage(notional, cross_equity),
    margin_mode='cross',
  )


async def pool_collateral(
  shared: Shared, account: FuturesAccount, asset: str
) -> PerpCollateral:
  """The cross-margin bucket that backs contracts margined in `asset`: the joint one in
  Multi-Assets mode, else the asset's own."""
  if await shared.multi_assets():
    return joint_collateral(account)
  else:
    positions = [
      p
      for p in account['positions']
      if (p['positionAmt'] or p['isolatedWallet'] or p['initialMargin'])
      and await shared.margin_asset(p['symbol']) == asset
    ]
    return asset_collateral(account, asset, positions)


def isolated_collateral(row: FuturesAccountPosition) -> PerpCollateral:
  """One isolated position's own bucket; margin above its initial margin is free."""
  equity = isolated_equity(row)
  return PerpCollateral(
    equity=equity,
    free_collateral=max(equity - row['initialMargin'], Decimal(0)),
    initial_margin=row['initialMargin'],
    maintenance_margin=row['maintMargin'],
    leverage=notional_leverage(abs(row['notional']), equity),
    margin_mode='isolated',
  )


@dataclass(frozen=True)
class NativeOrder:
  """An SDK order in native terms: side, absolute quantity and time in force."""

  side: Literal['BUY', 'SELL']
  quantity: Decimal
  price: Decimal
  """Limit price; for a `MARKET` order the protection bound."""
  time_in_force: Literal['GTC', 'GTX', 'IOC']
  client_order_id: str | None = None
  """Sent as `newClientOrderId`; the venue generates one when `None`."""


def plain_decimal(x: Decimal) -> Decimal:
  """Write `x` in positional form without fractional trailing zeros, as the venue parses it.

  `Decimal.normalize()`, which the SDK's tick and step rounding applies, turns round
  numbers into exponent form (`190` into `1.9E+2`). typed-aster sends a request decimal
  as its `str()`, and the venue rejects exponent form with -1102 ("Mandatory parameter
  'quantity' was not sent, was empty/null, or malformed").
  """
  return Decimal(f'{x.normalize():f}')


def position_leverage(rows: Sequence[PositionRisk], symbol: str) -> Decimal:
  """The symbol's initial leverage from its `positionRisk` rows.

  Leverage is a per-symbol setting, so hedge-mode `LONG`/`SHORT` rows repeat it; the
  lowest is used should they ever differ. Flat symbols are listed too, so a missing
  row is a malformed response rather than an unconfigured symbol.

  Raises:
    MissingData: No row reports a positive leverage for the symbol.
  """
  values = [r['leverage'] for r in rows if r['symbol'] == symbol and r['leverage'] > 0]
  if not values:
    raise MissingData(
      'Aster position risk omits the symbol', market_id=symbol, field='leverage'
    )
  return Decimal(min(values))


def parse_position(row: PositionRisk) -> PerpPosition:
  """A one-way `positionRisk` row as a position.

  `liquidationPrice` is `0` on flat rows and wherever the venue names no price, which
  the SDK reports as `None`.
  """
  liquidation = row['liquidationPrice']
  return PerpPosition(
    size=row['positionAmt'],
    entry_price=row['entryPrice'],
    liquidation_price=liquidation if liquidation > 0 else None,
  )


def native_order(order: Order, settings: AsterSettings = {}) -> NativeOrder:
  """Map MARKET (IOC), LIMIT (GTC, or the `time_in_force` setting) and POST_ONLY (GTX) orders.

  Every order is a native `LIMIT` at the SDK price, which is not rounded.

  Raises:
    ValueError: The quantity or price is invalid, or `time_in_force` is set on an
      order other than `LIMIT`.
  """
  time_in_force = settings.get('time_in_force')
  if time_in_force is not None and order['type'] != 'LIMIT':
    raise ValueError(
      f'Aster time_in_force applies to LIMIT orders only, not {order["type"]}'
    )
  qty = to_decimal(order['qty'])
  if not qty.is_finite() or not qty:
    raise ValueError('Order quantity must be finite and nonzero')
  side = 'BUY' if qty > 0 else 'SELL'
  quantity = plain_decimal(abs(qty))
  price = to_decimal(order['price'])
  if not price.is_finite() or price <= 0:
    raise ValueError('Limit price must be finite and positive')
  if order['type'] == 'MARKET':
    tif = 'IOC'
  elif order['type'] == 'POST_ONLY':
    tif = 'GTX'
  else:
    tif = time_in_force or 'GTC'
  return NativeOrder(
    side=side,
    quantity=quantity,
    price=plain_decimal(price),
    time_in_force=tif,
    client_order_id=order.get('client_order_id'),
  )


def aster_settings(settings: Settings) -> AsterSettings:
  """The `aster` settings; other venues' keys are ignored, so one dict serves every venue."""
  return settings.get('aster', {})


def reject_settings(settings: Settings):
  """Refuse `aster` settings where no Aster setting applies (only `place_order` takes any)."""
  if aster_settings(settings):
    raise NotImplementedError('Aster order settings apply to place_order only')


@dataclass(frozen=True, kw_only=True)
class NativeMarket(Public, Market):
  """Market methods whose native requests are identical on spot and perpetuals."""

  symbol: str
  CANDLE_INTERVALS: ClassVar[frozenset[CandleInterval]] = frozenset(
    ('1m', '5m', '15m', '1h', '4h', '1d')
  )

  @property
  @abstractmethod
  def scope(self) -> Scope:
    """The native exchange this symbol trades on."""

  @property
  @abstractmethod
  def api(self) -> Spot | Futures:
    """The typed client surface of this exchange."""

  @abstractmethod
  def fetch_order(self, order_id: int) -> Awaitable[SpotOrder | FuturesOrder]:
    """Query one native order."""

  @abstractmethod
  def submit(self, order: NativeOrder) -> Awaitable[SpotOrder | FuturesOrder]:
    """Place one native order."""

  @abstractmethod
  def placement_fill(self, row: SpotOrder | FuturesOrder) -> Decimal | None:
    """The base quantity `submit`'s answer reports filled, or `None` if it does not."""

  @abstractmethod
  def cancel(self, order_id: int) -> Awaitable[object]:
    """Cancel one native order."""

  @abstractmethod
  def cancel_batch(
    self, order_ids: list[int]
  ) -> Awaitable[Sequence[SpotBatchCancelledOrder | FuturesOrder | BatchError]]:
    """Cancel up to `BATCH_SIZE` native orders, one result per order."""

  @property
  def market_id(self) -> str:
    """The native symbol, e.g. `BTCUSDT`."""
    return self.symbol

  @property
  def exchange_id(self) -> str:
    """`spot` or `perp`."""
    return self.scope

  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    """Read up to 1000 levels per side; quantities are in base units.

    REST has no faster endpoint. With `aster.depth_source` set to `'fast'` or `'bbo'`,
    the smallest snapshot is read and trimmed to 5 or 1 levels per side (and to
    `levels` if lower), matching the stream's shape; `'depth'` (the default) keeps the
    full reach.

    Args:
      levels: Keep at most this many levels per side; an upper bound, so more than
        the source serves returns what it serves.
      settings: Venue settings; `aster.depth_source` selects the shape.

    Raises:
      ValueError: `levels` is below 1, or the source is unknown.
    """
    if levels is not None and levels < 1:
      raise ValueError('levels must be at least 1')
    source = depth_source(settings)
    cap = DEPTH_LIMITS[-1] if source == 'depth' else SOURCE_LEVELS[source]
    levels = cap if levels is None else min(levels, cap)
    limit: DepthLimit = next(n for n in DEPTH_LIMITS if n >= levels)
    raw = await self.shared.call(
      lambda: self.api.market.depth(self.symbol, limit=limit)
    )
    book = Book(
      bids=[Book.Entry(*r) for r in raw['bids']],
      asks=[Book.Entry(*r) for r in raw['asks']],
      time=book_time(raw),
    )
    return book.limit(levels)

  def depth_stream(
    self,
    *,
    levels: int | None = None,
    queue_size: int = 1,
    overflow: OverflowPolicy = 'latest',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Book]]:
    """Stream books from the `aster.depth_source` feed.

    Unset, it is `'bbo'` at `levels=1` and `'depth'` (up to 20 levels) otherwise.

    `levels` is an upper bound: `'depth'` subscribes to the smallest partial-depth
    tier (5, 10 or 20) holding `min(levels, 20)` and trims to it, so `levels=50`
    serves 20 and `levels=7` reads `@depth10` and keeps 7; `'fast'` and `'bbo'` serve
    at most 5 and 1. Consumers of one symbol, source and tier share a single upstream
    subscription; each source is a different feed (see `Settings.depth_source`), so
    books from different sources need not agree tick-for-tick. While every consumer
    keeps only the newest book (the default `queue_size=1, overflow='latest'`), the
    upstream keeps only the newest frame, so a stale one is never decoded nor
    converted; the yielded stream's `skipped` counts the books this consumer never saw.

    Args:
      levels: Keep at most this many levels per side; it selects the `'depth'` tier.
      queue_size: Books buffered for this subscriber.
      overflow: What to do when the buffer is full.
      settings: Venue settings; `aster.depth_source` selects the feed.

    Raises:
      ValueError: `levels` is below 1, or the source is unknown.
    """
    if levels is not None and levels < 1:
      raise ValueError('levels must be at least 1')
    source, served = book_feed(depth_source(settings, levels=levels), levels)
    tier = depth_tier(served)
    return self.shared.stream(
      self.shared.books,
      (self.scope, self.symbol, source, served),
      lambda: connect_books(self.shared, self.scope, self.symbol, source, tier=tier),
      select=lambda book: book if levels is None else book.limit(levels),
      queue_size=queue_size,
      overflow=overflow,
      connect_latest=lambda: connect_books(
        self.shared, self.scope, self.symbol, source, tier=tier, keep_latest=True
      ),
    )

  async def fees(self, *, refetch: bool = False) -> Fees:
    """Read this account's maker and taker commission rates; needs `user` and `signer`.

    The quoted rates apply to buys and sells alike and exclude any optional
    fee-payment discount (ADR 0002).
    """
    row = await self.shared.call(lambda: self.api.account.commission_rate(self.symbol))
    return Fees.symmetric(
      maker=row['makerCommissionRate'], taker=row['takerCommissionRate']
    )

  def candles(
    self, interval: CandleInterval, start: datetime, end: datetime
  ) -> PaginatedResponse[Candle]:
    """Read trade candles in half-open `[start, end)` windows of 500."""
    self.check_candles(interval, start, end)
    return PaginatedResponse(self.candle_pages(interval, start, end))

  async def candle_pages(
    self, interval: CandleInterval, start: datetime, end: datetime
  ) -> AsyncIterable[Sequence[Candle]]:
    """Request each window separately, so a retry repeats only that window."""
    for lower, upper in candle_windows(start, end, interval, size=CANDLE_PAGE):
      rows = await self.shared.call(
        lambda: self.api.market.klines(
          self.symbol,
          interval=interval,
          start_time=lower,
          end_time=upper - timedelta(milliseconds=1),
          limit=CANDLE_PAGE,
        )
      )
      yield [
        Candle(
          time=r[0],
          open=r[1],
          high=r[2],
          low=r[3],
          close=r[4],
          volume=r[5],
          quote_volume=r[7],
          trades=r[8],
        )
        for r in rows
        if start <= r[0] < end
      ]

  async def query_order(self, id: str) -> OrderState | None:
    """Read an order, or `None` for the native order-not-found code."""
    try:
      row = await self.shared.call(lambda: self.fetch_order(int(id)))
    except BadRequest as exc:
      if error_code(exc) == ORDER_NOT_FOUND:
        return None
      raise
    return order_state(row)

  async def open_orders(self) -> Sequence[OrderState]:
    """Read this symbol's active orders."""
    rows = await self.shared.call(lambda: self.api.trade.open_orders(self.symbol))
    return [order_state(r) for r in rows]

  def trades_stream(
    self,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Trade]]:
    """Subscribe to this symbol's fills from the account's shared stream."""
    return self.shared.stream(
      self.shared.trades,
      self.scope,
      lambda: connect_trades(self.shared, self.scope),
      select=lambda fill: fill[1] if fill[0] == self.symbol else None,
      queue_size=queue_size,
      overflow=overflow,
    )

  def random_client_order_id(self) -> str:
    """Generate 128 random bits as 32 hex digits, within `newClientOrderId`'s 36 characters."""
    return secrets.token_hex(16)

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    """Place a MARKET (IOC limit), LIMIT (GTC) or POST_ONLY (GTX) order.

    A MARKET order is a native `LIMIT` immediate-or-cancel at the SDK `price`, so it
    never rests and never fills worse than `price`. Prices are sent as given: callers
    round to the tick grid (buys down with `Rules.trunc_price`, sells up with
    `Rules.ceil_price`), and a price outside the `PERCENT_PRICE` band is refused before
    matching, as `OrderRejected`.
    `settings={'aster': {'time_in_force': 'IOC'}}` sends a LIMIT order
    immediate-or-cancel. `confirm` as in `Market.place_order`.

    Raises:
      ValueError: `time_in_force` is set on a MARKET or POST_ONLY order.
      OrderRejected: Aster refused the order with a definitive `4XX` code, or answered
        that it ended `EXPIRED`/`REJECTED` with nothing filled (e.g. an IOC that found
        nothing to match).
      PositionLimitExceeded: The refusal's code is in `POSITION_LIMIT_CODES`: the
        order would take the position past the leverage bracket's notional cap.
    """
    native = native_order(order, aster_settings(settings))
    try:
      row = await self.shared.call(lambda: self.submit(native))
    except BadRequest as exc:
      if rejected(exc):
        raise refusal(exc) from exc
      raise
    if dead_on_arrival(row):
      raise OrderRejected(f'Order {row["orderId"]} ended {row.get("status")}', row)
    response = OrderResponse(
      id=str(row['orderId']), details=row, filled_qty=self.placement_fill(row)
    )
    # A fill in a final status is the order's total; `NEW` or `PARTIALLY_FILLED`, even
    # for an IOC, is polled.
    if response.filled_qty is not None and row.get('status') in FINAL_STATUSES:
      return response
    else:
      return await wait_final(
        response, lambda: inactive_fill(self, response.id), confirm
      )

  async def cancel_order(self, id: str, *, settings: Settings = {}) -> Any:
    """Cancel one order and return the native acknowledgement.

    Raises:
      OrderNotFound: Aster answered a code in `GONE_CODES`.
    """
    reject_settings(settings)
    try:
      return await self.shared.call(lambda: self.cancel(int(id)))
    except BadRequest as exc:
      if error_code(exc) in GONE_CODES:
        raise OrderNotFound(*exc.args) from exc
      raise

  async def cancel_orders(
    self, ids: Sequence[str], *, settings: Settings = {}
  ) -> Sequence[SpotBatchCancelledOrder | FuturesOrder | Exception]:
    """Cancel in native batches of ten: per order, its acknowledgement or its error.

    An error with a code in `GONE_CODES` is an `OrderNotFound`; any other a `BadRequest`.
    """
    reject_settings(settings)
    order_ids = [int(id) for id in ids]
    results: list[SpotBatchCancelledOrder | FuturesOrder | Exception] = []
    for offset in range(0, len(order_ids), BATCH_SIZE):
      batch = order_ids[offset : offset + BATCH_SIZE]
      rows = await self.shared.call(lambda: self.cancel_batch(batch))
      results.extend(cancelled(row) for row in rows)
    return results

  async def cancel_open_orders(self, *, settings: Settings = {}) -> Any:
    """Cancel every open order on this symbol."""
    reject_settings(settings)
    return await self.shared.call(
      lambda: self.api.trade.cancel_all_open_orders(self.symbol)
    )


@dataclass(frozen=True, kw_only=True)
class SpotMarket(NativeMarket, SDKSpotMarket):
  """A spot pair in the spot wallet, separate from the futures wallet. Balances and
  fills are mainnet-only: testnet omits them."""

  @property
  def scope(self) -> Scope:
    """The spot exchange."""
    return 'spot'

  @property
  def api(self) -> Spot:
    """The typed spot surface."""
    return self.client.spot

  async def symbol_info(self, *, refetch: bool = False) -> SpotSymbol:
    """The pair's cached exchange information."""
    row = (await self.shared.spot_symbols(refetch=refetch)).get(self.symbol)
    if row is None:
      raise ValueError(f'Aster spot market is not trading: {self.symbol}')
    return row

  async def rules(self, *, refetch: bool = False) -> SpotRules:
    """Read the pair's filters and assets. The fee asset depends on the fill (ADR 0028).

    A spot fill pays its fee in the asset it delivers: the base asset on a buy and the
    quote asset on a sell. `Trade.fee.asset` names it per fill.
    """
    row = await self.symbol_info(refetch=refetch)
    tick = step = min_qty = max_qty = min_price = max_price = None
    rel_min = rel_max = None
    notionals: list[Decimal] = []
    for f in row['filters']:
      if f['filterType'] == 'PRICE_FILTER':
        tick, min_price, max_price = f['tickSize'], f['minPrice'], f['maxPrice']
      elif f['filterType'] == 'LOT_SIZE':
        step, min_qty, max_qty = f['stepSize'], f['minQty'], f['maxQty']
      elif f['filterType'] == 'MIN_NOTIONAL':
        notionals.append(f['minNotional'])
      elif f['filterType'] == 'NOTIONAL':
        notionals.append(f['minNotional'])
      elif f['filterType'] == 'PERCENT_PRICE':
        rel_min, rel_max = f['multiplierDown'], f['multiplierUp']
    if tick is None or step is None:
      raise MissingData(
        'Aster symbol lacks price or lot filters',
        market_id=self.symbol,
        field='filters',
      )
    return SpotRules(
      base=row['baseAsset'],
      quote=row['quoteAsset'],
      fee_asset=None,
      tick_size=tick,
      step_size=step,
      fixed_min_qty=min_qty or None,
      max_qty=max_qty or None,
      fixed_min_price=min_price or None,
      fixed_max_price=max_price or None,
      min_value=max(notionals) if notionals else None,
      rel_min_price=rel_min,
      rel_max_price=rel_max,
      api=True,
      details=row,
    )

  def trades_history(self, start: datetime, end: datetime) -> PaginatedResponse[Trade]:
    """Read this pair's fills within inclusive `[start, end]` bounds, up to now.

    Mainnet only: testnet `userTrades` omits confirmed buy fills.
    """
    if start.tzinfo is None or end.tzinfo is None:
      raise ValueError('Trade history bounds must be timezone-aware')
    if not self.shared.mainnet:
      raise NotImplementedError(
        'Aster testnet spot trade history is not supported: userTrades omits buy fills'
      )
    return PaginatedResponse(self.trade_pages(start, end))

  async def trade_pages(
    self, start: datetime, end: datetime
  ) -> AsyncIterable[Sequence[Trade]]:
    """Walk seven-day windows with the typed `fromId` pager, retrying each page."""
    for lower, upper in trade_windows(start, end, datetime.now(timezone.utc)):
      pages = self.api.trade.user_trades_paged(
        self.symbol, start_time=lower, end_time=upper, limit=TRADES_PAGE
      )
      async for rows in pages.via(self.shared.call):
        if page := [parse_trade(r) for r in rows if start <= r['time'] <= end]:
          yield page

  async def balances(self, *, ttl: timedelta | None = None) -> SpotBalances:
    """The base and quote balances: free plus locked in open orders, and the free part.

    Raises:
      NotImplementedError: On testnet, whose account information omits funded
        balances.
    """
    info = await self.shared.spot_account_info()
    row = await self.symbol_info()
    return SpotBalances(
      base=spot_balance(info, row['baseAsset']),
      quote=spot_balance(info, row['quoteAsset']),
    )

  def fetch_order(self, order_id: int):
    """Query one spot order."""
    return self.api.trade.order(symbol=self.symbol, order_id=order_id)

  def submit(self, order: NativeOrder):
    """Place one spot order."""
    request: SpotOrderRequest = {
      'symbol': self.symbol,
      'side': order.side,
      'type': 'LIMIT',
      'quantity': order.quantity,
      'price': order.price,
      'timeInForce': order.time_in_force,
    }
    if order.client_order_id is not None:
      request['newClientOrderId'] = order.client_order_id
    return self.api.trade.place_order(request)

  def placement_fill(self, row: SpotOrder | FuturesOrder) -> Decimal | None:
    """`None`: spot placement answers before matching (`NEW`, `executedQty` 0 even for
    an order that fills at once) and takes no `newOrderRespType`."""
    return None

  def cancel(self, order_id: int):
    """Cancel one spot order."""
    return self.api.trade.cancel_order(symbol=self.symbol, order_id=order_id)

  def cancel_batch(self, order_ids: list[int]):
    """Cancel up to ten spot orders."""
    return self.api.trade.cancel_batch_orders(self.symbol, order_id_list=order_ids)


@dataclass(frozen=True, kw_only=True)
class PerpMarket(NativeMarket, SDKPerpMarket):
  """A linear perpetual: one-way positions, in cross or isolated margin."""

  @property
  def scope(self) -> Scope:
    """The perpetual exchange."""
    return 'perp'

  @property
  def api(self) -> Futures:
    """The typed futures surface."""
    return self.client.futures

  async def rules(self, *, refetch: bool = False) -> Rules:
    """Read the contract's filters. The fee asset depends on the fill (ADR 0028).

    With the account's futures `feeBurn` setting on, fees are paid in ASTER while the
    futures wallet holds it, and in the margin asset otherwise; with it off, in the
    margin asset. Rules read no account settings (ADR 0001, 0002), so no single asset
    is claimed: `Trade.fee.asset` names it per fill.
    """
    row = (await self.shared.perp_symbols(refetch=refetch)).get(self.symbol)
    if row is None:
      raise ValueError(f'Aster perpetual is not trading: {self.symbol}')
    tick = step = min_qty = max_qty = min_price = max_price = None
    min_value = rel_min = rel_max = None
    for f in row['filters']:
      if f['filterType'] == 'PRICE_FILTER':
        tick, min_price, max_price = f['tickSize'], f['minPrice'], f['maxPrice']
      elif f['filterType'] == 'LOT_SIZE':
        step, min_qty, max_qty = f['stepSize'], f['minQty'], f['maxQty']
      elif f['filterType'] == 'MIN_NOTIONAL':
        min_value = f['notional']
      elif f['filterType'] == 'PERCENT_PRICE':
        rel_min, rel_max = f['multiplierDown'], f['multiplierUp']
    if tick is None or step is None:
      raise MissingData(
        'Aster contract lacks price or lot filters',
        market_id=self.symbol,
        field='filters',
      )
    return Rules(
      fee_asset=None,
      tick_size=tick,
      step_size=step,
      fixed_min_qty=min_qty or None,
      max_qty=max_qty or None,
      fixed_min_price=min_price or None,
      fixed_max_price=max_price or None,
      min_value=min_value,
      rel_min_price=rel_min,
      rel_max_price=rel_max,
      api=True,
      details=row,
    )

  async def index(self, *, settings: Settings = {}) -> Decimal:
    """Read the published index price."""
    rows = await self.shared.call(lambda: self.api.market.premium_index(self.symbol))
    for row in rows if isinstance(rows, list) else [rows]:
      if row['symbol'] == self.symbol:
        return row['indexPrice']
    raise MissingData(
      'Aster premium index omits the symbol', market_id=self.symbol, field='indexPrice'
    )

  async def next_funding(self, *, ttl: timedelta | None = None) -> NextFunding:
    """Read the predicted rate, settlement time and the symbol's own interval."""
    rows = await self.shared.call(lambda: self.api.market.premium_index(self.symbol))
    premium = next(
      (
        r
        for r in (rows if isinstance(rows, list) else [rows])
        if r['symbol'] == self.symbol
      ),
      None,
    )
    configs = await self.shared.call(lambda: self.api.market.funding_info(self.symbol))
    config = next((r for r in configs if r['symbol'] == self.symbol), None)
    if premium is None or config is None:
      raise MissingData(
        'Aster funding data omits the symbol', market_id=self.symbol, field='funding'
      )
    if (hours := config['fundingIntervalHours']) is None:
      raise MissingData(
        'Aster funding configuration has no interval',
        market_id=self.symbol,
        field='fundingIntervalHours',
      )
    return NextFunding(
      rate=premium['lastFundingRate'],
      time=premium['nextFundingTime'],
      interval=timedelta(hours=hours),
    )

  def funding_rates(
    self, start: datetime | None = None, end: datetime | None = None
  ) -> PaginatedResponse[FundingRate]:
    """Read settled funding rates; each native page is retried on its own."""
    return PaginatedResponse(self.funding_rate_pages(start, end))

  async def funding_rate_pages(
    self, start: datetime | None, end: datetime | None
  ) -> AsyncIterable[Sequence[FundingRate]]:
    """Map the typed funding-rate pager through the SDK request seam."""
    pages = self.api.market.funding_rate_paged(
      self.symbol, start_time=start, end_time=end, limit=1000
    )
    async for page in pages.via(self.shared.call):
      yield [FundingRate(rate=r['fundingRate'], time=r['fundingTime']) for r in page]

  def trades_history(self, start: datetime, end: datetime) -> PaginatedResponse[Trade]:
    """Read this symbol's fills within inclusive `[start, end]` bounds.

    The venue refuses a future `startTime` (`-4181`) and an `endTime` more than
    about a day ahead (`-4165`), so the walk stops at the current time.
    """
    if start.tzinfo is None or end.tzinfo is None:
      raise ValueError('Trade history bounds must be timezone-aware')
    return PaginatedResponse(self.trade_pages(start, end))

  async def trade_pages(
    self, start: datetime, end: datetime
  ) -> AsyncIterable[Sequence[Trade]]:
    """Walk seven-day windows with the typed `fromId` pager, retrying each page."""
    for lower, upper in trade_windows(start, end, datetime.now(timezone.utc)):
      pages = self.api.trade.user_trades_paged(
        self.symbol, start_time=lower, end_time=upper, limit=TRADES_PAGE
      )
      async for rows in pages.via(self.shared.call):
        if page := [parse_trade(r) for r in rows if start <= r['time'] <= end]:
          yield page

  def funding_payments(
    self, start: datetime, end: datetime
  ) -> PaginatedResponse[FundingPayment]:
    """Read settled funding cashflows, positive when received."""
    if start.tzinfo is None or end.tzinfo is None:
      raise ValueError('Funding history bounds must be timezone-aware')
    return PaginatedResponse(self.funding_payment_pages(start, end))

  async def funding_payment_pages(
    self, start: datetime, end: datetime
  ) -> AsyncIterable[Sequence[FundingPayment]]:
    """Page native funding income through the retryable request seam."""
    pages = self.api.account.income_paged(
      self.symbol, income_type='FUNDING_FEE', start_time=start, end_time=end, limit=1000
    )
    async for page in pages.via(self.shared.call):
      yield [FundingPayment(amount=r['income'], time=r['time']) for r in page]

  async def one_way_position(self, *, ttl: timedelta | None):
    """Read the symbol's single one-way (`BOTH`) position row."""
    rows = await self.shared.position_risk(self.symbol, ttl=ttl)
    if len(rows) != 1 or rows[0]['positionSide'] != 'BOTH':
      raise NotImplementedError('Aster hedge-mode positions are not supported')
    return rows[0]

  async def perp_position(self, *, ttl: timedelta | None = None) -> PerpPosition:
    """Read the signed one-way size, entry price and liquidation price."""
    return parse_position(await self.one_way_position(ttl=ttl))

  async def leverage(self, *, ttl: timedelta | None = None) -> Decimal:
    """The symbol's configured initial leverage, from the shared `positionRisk` read.

    The setting applies to cross and isolated margin alike.
    """
    rows = await self.shared.position_risk(self.symbol, ttl=ttl)
    return position_leverage(rows, self.symbol)

  async def collateral_id(self) -> str:
    """The futures wallet, `<account_id>:perp`: separate from the spot wallet, and the
    source of new margin in either margin mode (see `available_notional`).

    In Single-Asset mode a contract margined in another asset than USDT has its own pool,
    `<account_id>:perp.<asset>`, e.g. `perp.USD1`."""
    asset = await self.shared.margin_asset(self.symbol)
    if asset == 'USDT' or await self.shared.multi_assets():
      return f'{self.account_id}:perp'
    else:
      return f'{self.account_id}:perp.{asset}'

  async def perp_collateral(self, *, ttl: timedelta | None = None) -> PerpCollateral:
    """The bucket backing this one-way position: cross, or its own isolated margin.

    Both come from the join-margin account view; see `pool_collateral` and
    `isolated_collateral`. Leverage is the used leverage, notional over equity. Figures are
    in the contract's margin asset, but in USDT for the cross bucket in Multi-Assets mode. Its free
    collateral can then be above what a contract in another asset may use: size with
    `available_notional`.

    Raises:
      NotImplementedError: The symbol is in hedge mode.
    """
    account = await self.shared.futures_account(ttl=ttl)
    row = one_way_row(account['positions'], self.symbol)
    if row['isolated']:
      return isolated_collateral(row)
    else:
      asset = await self.shared.margin_asset(self.symbol)
      return await pool_collateral(self.shared, account, asset)

  async def available_notional(self, *, ttl: timedelta | None = None) -> Decimal:
    """The free cross balance times `leverage()`, capped by the venue's notional caps.

    New margin comes from the `availableBalance` of the contract's margin asset in either
    margin mode, so isolated positions are sized against it too. In Multi-Assets mode
    Aster counts the other assets in that figure. Two venue caps also apply: the room
    left in the leverage bracket (`maxNotional` at the current leverage, less the
    position's own notional) and the symbol's remaining open-interest allowance at that
    leverage (`Shared.open_interest_allowance`, reused for 15 minutes and paced across
    symbols, ADR 0069). Reducing or reversing a position is not modelled: the result is
    the same-direction room (ADR 0041).
    """
    leverage = await self.leverage(ttl=ttl)
    account = await self.shared.futures_account(ttl=ttl)
    row = one_way_row(account['positions'], self.symbol)
    funds = asset_row(account, await self.shared.margin_asset(self.symbol))
    remaining = await self.open_interest_allowance(int(leverage))
    caps = [
      funds['availableBalance'] * leverage,
      row['maxNotional'] - abs(row['notional']),
    ]
    if remaining is not None:
      caps.append(remaining)
    return max(min(caps), Decimal(0))

  async def remaining_position_limit(
    self, *, ttl: timedelta | None = POSITION_LIMIT_TTL
  ) -> RemainingPositionLimit:
    """What the leverage bracket and the symbol's open-interest cap leave to open, per direction.

    The bracket caps the position's absolute notional at `maxNotionalValue` (at the
    current leverage), so a direction has that cap less what the position already holds
    in it. The symbol's open-interest allowance (`Shared.open_interest_allowance`)
    bounds both directions. Unlike `available_notional`, free collateral is left out.

    Every symbol reads the one all-symbol `positionRisk` answer, shared for `ttl`. The
    allowance is answered one symbol per request, so it is reused for 15 minutes and
    all symbols together send at most one every 30 s; a symbol not read yet has no
    open-interest bound meanwhile (ADR 0069). A leverage setting above the symbol's
    maximum reads the allowance at that maximum (`open_interest_allowance`).
    """
    row = await self.one_way_position(ttl=ttl)
    leverage = int(position_leverage([row], self.symbol))
    remaining = await self.open_interest_allowance(leverage)
    notional = abs(row['notional'])
    return RemainingPositionLimit.capped(
      max_notional=row['maxNotionalValue'],
      position=notional if row['positionAmt'] >= 0 else -notional,
      remaining=remaining,
    )

  async def open_interest_allowance(self, leverage: int) -> Decimal | None:
    """The symbol's open-interest allowance at `leverage`, or at its maximum if Aster refuses `leverage`.

    Aster answers `-4028` (`Invalid leverage`) for a leverage above the symbol's current
    maximum, which an account keeps after Aster lowers it. The pair is then remembered
    and the allowance read at the maximum (`allowance_max_leverage`), the leverage
    `lower_to_max_leverage` would set. With no maximum known, there is no open-interest
    bound (`None`). Once the maximum reaches `leverage` again, the pair is forgotten and
    this read has no bound; the next one asks at `leverage`. Otherwise as
    `Shared.open_interest_allowance`.
    """
    if (self.symbol, leverage) not in self.shared.invalid_leverages:
      try:
        return await self.shared.open_interest_allowance(self.symbol, leverage=leverage)
      except BadRequest as e:
        if error_code(e) != INVALID_LEVERAGE:
          raise
        if (self.symbol, leverage) not in self.shared.invalid_leverages:
          self.shared.invalid_leverages.add((self.symbol, leverage))
          self.shared.reads.forget((MAX_LEVERAGE, self.symbol))
          log.info(
            'Aster %s: leverage %s is above the maximum; allowance read at the maximum',
            self.symbol,
            leverage,
          )
    if (top := await self.allowance_max_leverage()) is not None:
      if top < leverage:
        return await self.open_interest_allowance(top)
      else:
        self.shared.invalid_leverages.discard((self.symbol, leverage))

  async def allowance_max_leverage(self) -> int | None:
    """`max_leverage()` shared for `MAX_LEVERAGE_TTL`, for the open-interest allowance.

    A failure answers `None`, is logged once per run of failures and is not asked again for
    `MAX_LEVERAGE_RETRY` seconds.
    """
    now = asyncio.get_running_loop().time()
    failed = self.shared.max_leverage_failures.get(self.symbol)
    if failed is None or now - failed >= MAX_LEVERAGE_RETRY:
      try:
        top = await self.shared.reads.read(
          (MAX_LEVERAGE, self.symbol), self.max_leverage, ttl=MAX_LEVERAGE_TTL
        )
      except Error as e:
        if failed is None:
          log.warning(
            'Aster %s: no maximum leverage for the allowance: %r', self.symbol, e
          )
        self.shared.max_leverage_failures[self.symbol] = now
      else:
        self.shared.max_leverage_failures.pop(self.symbol, None)
        return top

  async def max_leverage(self) -> int:
    """The highest initial leverage Aster allows on the symbol: its lowest notional bracket's.

    Raises:
      MissingData: The brackets omit the symbol.
    """
    rows = await self.shared.call(
      lambda: self.api.account.leverage_brackets(self.symbol)
    )
    levels = [
      b['initialLeverage']
      for r in rows
      if r['symbol'] == self.symbol
      for b in r['brackets']
    ]
    if levels:
      return max(levels)
    else:
      raise MissingData(
        'Aster leverage brackets omit the symbol',
        market_id=self.symbol,
        field='brackets',
      )

  async def set_leverage(self, leverage: Decimal):
    """Set the symbol's initial leverage (`POST /fapi/v1/leverage`).

    The setting applies in either margin mode; the margin type is left alone. It is
    sent under the symbol's leverage lock, so it never interleaves with a
    `lower_to_max_leverage` check, and the shared `positionRisk` answer is dropped so
    the next `leverage()` reads it. A leverage above the symbol's maximum is the
    venue's to refuse.

    Raises:
      ValueError: `leverage` is not a positive whole number.
    """
    value = whole_leverage(leverage)
    lock = self.shared.leverage_locks.setdefault(self.symbol, asyncio.Lock())
    async with lock:
      await self.shared.call(
        lambda: self.api.account.set_leverage(self.symbol, leverage=value)
      )
      self.shared.reads.forget(POSITION_RISK)
    log.info('%s: leverage set to %s', self.id, value)

  async def lower_to_max_leverage(self) -> bool:
    """After a `-2027` refusal, lower the symbol's leverage to the highest Aster now allows.

    Aster may lower a symbol's maximum while the account keeps its old setting, and then
    refuses every order on it (`-2027`). The setting is only ever lowered, never raised:
    when it is not above the maximum nothing changes. One check per symbol stands for
    `LEVERAGE_RECHECK` seconds, so concurrent refusals share it and its outcome; a
    failed check counts as one that lowered nothing.

    Returns:
      Whether the setting is now at the maximum after being above it, i.e. whether
      resending the order can succeed.
    """
    lock = self.shared.leverage_locks.setdefault(self.symbol, asyncio.Lock())
    async with lock:
      loop = asyncio.get_running_loop()
      checked = self.shared.leverage_checks.get(self.symbol)
      if checked is not None and loop.time() - checked[0] < LEVERAGE_RECHECK:
        return checked[1]
      self.shared.leverage_checks[self.symbol] = (loop.time(), False)
      top, current = await asyncio.gather(self.max_leverage(), self.leverage(ttl=None))
      if current > top:
        change = await self.shared.call(
          lambda: self.api.account.set_leverage(self.symbol, leverage=top)
        )
        self.shared.reads.forget(POSITION_RISK)
        self.shared.leverage_checks[self.symbol] = (loop.time(), True)
        log.info(
          'Aster %s leverage lowered from %s to %s, the highest now allowed',
          self.symbol,
          current,
          change['leverage'],
        )
        return True
      else:
        return False

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    """Place the order (see `NativeMarket.place_order`), lowering the leverage once if Aster lowered the symbol's maximum.

    The leverage setting is left alone, never raised. An order refused because the
    setting is above the symbol's current maximum (`-2027`) lowers it to that maximum
    (`lower_to_max_leverage`) and is sent once more.

    Raises:
      OrderRejected: As `NativeMarket.place_order`; after a `-2027`, the original
        refusal when the setting was not above the maximum or could not be lowered.
      PositionLimitExceeded: As `NativeMarket.place_order`; the next
        `remaining_position_limit` reads the positions again (`Shared.stale_limits`).
    """
    try:
      return await super().place_order(order, settings=settings, confirm=confirm)
    except PositionLimitExceeded:
      self.shared.stale_limits(self.symbol)
      raise
    except OrderRejected as e:
      if not leverage_above_max(e):
        raise
      try:
        lowered = await self.lower_to_max_leverage()
      except Error as fix:
        log.warning('Aster %s: could not lower the leverage: %r', self.symbol, fix)
        raise e from fix
      if not lowered:
        raise
    return await super().place_order(order, settings=settings, confirm=confirm)

  def fetch_order(self, order_id: int):
    """Query one perpetual order."""
    return self.api.trade.order({'symbol': self.symbol, 'orderId': order_id})

  def submit(self, order: NativeOrder):
    """Place one perpetual order, returning its final state."""
    request: FuturesOrderRequest = {
      'symbol': self.symbol,
      'side': order.side,
      'type': 'LIMIT',
      'quantity': order.quantity,
      'price': order.price,
      'timeInForce': order.time_in_force,
      'newOrderRespType': 'RESULT',
    }
    if order.client_order_id is not None:
      request['newClientOrderId'] = order.client_order_id
    return self.api.trade.place_order(request)

  def placement_fill(self, row: SpotOrder | FuturesOrder) -> Decimal | None:
    """`executedQty` of the `RESULT` answer, `None` when the row omits it.

    Final only when the row's status is in `FINAL_STATUSES`. Aster may answer an IOC
    (`MARKET` included) with `NEW` (`executedQty` 0) or `PARTIALLY_FILLED` before it
    is done; that, like a GTC's, is only what filled on arrival.
    """
    return row.get('executedQty')

  async def cancel_all_after(self, after: timedelta) -> CancelAfter:
    """Count this symbol's orders down with `countdownCancelAll`, in milliseconds; `timedelta(0)` disarms.

    `after` rounds to the nearest millisecond, but a positive one never to `0`, which
    would disarm.

    Per symbol: each perpetual has its own countdown, and it cancels only this symbol's
    orders. Aster checks countdowns about every 10 ms.
    """
    timer = CancelAfter.checked(after, scope='market')
    countdown = max(1, round(after / timedelta(milliseconds=1))) if after else 0
    await self.shared.call(
      lambda: self.api.trade.countdown_cancel_all(self.symbol, countdown_time=countdown)
    )
    return timer

  def cancel(self, order_id: int):
    """Cancel one perpetual order."""
    return self.api.trade.cancel_order({'symbol': self.symbol, 'orderId': order_id})

  def cancel_batch(self, order_ids: list[int]):
    """Cancel up to ten perpetual orders."""
    return self.api.trade.cancel_batch_orders(
      {'symbol': self.symbol, 'orderIdList': order_ids}
    )
