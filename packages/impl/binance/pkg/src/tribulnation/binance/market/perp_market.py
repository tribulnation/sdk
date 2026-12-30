"""Binance USD-M futures market."""

from typing_extensions import (
  Any,
  AsyncContextManager,
  AsyncIterable,
  AsyncIterator,
  Literal,
  Sequence,
)
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from tribulnation.sdk.core import OverflowPolicy, PaginatedResponse
from tribulnation.sdk.util import epoch_time
from tribulnation.sdk.market import (
  PerpMarket as _PerpMarket,
  Book,
  CancelAfter,
  Candle,
  CandleInterval,
  FundingPayment,
  FundingRate,
  NextFunding,
  Order,
  OrderResponse,
  OrderState,
  PerpCollateral,
  PerpPosition,
  Rules,
  Fees,
  Settings,
  Trade,
)

from typed_core.util import StreamManager
from typed_binance.core import timestamp_millis
from typed_binance.schemas import MarkPriceInfo
from typed_binance.usdm_futures.public_streams.book_ticker import BookTickerEvent
from typed_binance.usdm_futures.public_streams.partial_depth import PartialDepthEvent

from .impl import (
  SharedMixin,
  wrap_exceptions,
  not_implemented,
  futures_permission_error,
  bbo_side,
  shared_books,
)

REST_DEPTH_LEVELS: tuple[Literal[5, 10, 20, 50, 100, 500, 1000], ...] = (
  5,
  10,
  20,
  50,
  100,
  500,
  1000,
)
"""Depth values Binance's USD-M futures REST order book accepts (`limit`)."""

DEFAULT_STREAM_SPEED: Literal[100, 250, 500] = 100
"""Partial-depth push interval, in milliseconds."""


def rest_levels(levels: int | None) -> Literal[5, 10, 20, 50, 100, 500, 1000] | None:
  """Round `levels` up to the smallest depth the REST book actually serves."""
  if levels is None:
    return None
  for choice in REST_DEPTH_LEVELS:
    if choice >= levels:
      return choice
  return REST_DEPTH_LEVELS[-1]


def stream_levels(levels: int | None) -> Literal[5, 10, 20]:
  """Round `levels` up to the smallest depth the WS stream actually serves."""
  if levels is None or levels > 10:
    return 20
  if levels > 5:
    return 10
  return 5


def parse_bbo(event: BookTickerEvent) -> Book:
  """Convert a `bookTicker` push into a one-level book, timed by its transaction time."""
  return Book(
    bids=bbo_side(event['b'], event['B']),
    asks=bbo_side(event['a'], event['A']),
    time=epoch_time(event['T'], timestamp_millis),
  )


def parse_depth(event: PartialDepthEvent) -> Book:
  """Convert a partial-depth push, a full snapshot, into a book."""
  return Book(
    bids=[Book.Entry(price, qty) for price, qty in event['b']],
    asks=[Book.Entry(price, qty) for price, qty in event['a']],
    time=epoch_time(event['T'], timestamp_millis),
  )


def one_mark_price(
  response: MarkPriceInfo | list[MarkPriceInfo],
) -> MarkPriceInfo:
  """Unwrap `premium_index`, which answers with a list when no symbol is given."""
  if not isinstance(response, list):
    return response
  if not response:
    raise ValueError('premium_index returned no rows')
  return response[0]


@dataclass(frozen=True, kw_only=True)
class PerpMarket(SharedMixin, _PerpMarket):
  """A Binance USD-M futures market.

  Public depth, candles, index and funding data are implemented. Private USD-M
  trading and account data are outside this implementation's spot-side account
  scope; the configured account cannot access them. See `futures_permission_error`.
  """

  symbol: str

  CANDLE_INTERVALS = frozenset[CandleInterval]({'1m', '5m', '15m', '1h', '4h', '1d'})

  @property
  def exchange_id(self) -> str:
    return 'usdm'

  @property
  def market_id(self) -> str:
    return self.symbol

  @wrap_exceptions
  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    raw = await self.client.usdm_futures.http.market.depth(
      symbol=self.symbol, limit=rest_levels(levels)
    )
    book = Book(
      bids=[Book.Entry(price, qty) for price, qty in raw['bids']],
      asks=[Book.Entry(price, qty) for price, qty in raw['asks']],
    )
    return book if levels is None else book.limit(levels)

  def depth_stream(
    self,
    *,
    levels: int | None = None,
    queue_size: int = 1,
    overflow: OverflowPolicy = 'latest',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Book]]:
    """Subscribe to the order book over Binance's public WS streams.

    `levels=1` reads `bookTicker`, pushed on every change of the best bid or ask; any
    other `levels` reads partial depth, every 100 ms. Books of both are timed by the
    transaction time `T`.

    Readers of one symbol and feed share a single upstream subscription. While each keeps
    only the newest book (the default `queue_size=1, overflow='latest'`), so does the
    upstream: a frame replaced before it is read is never decoded nor converted. The
    yielded stream's `skipped` counts the books this reader never saw.
    """

    tier = 1 if levels == 1 else stream_levels(levels)

    def feed(*, keep_latest: bool) -> StreamManager[Book, Any, Any]:
      """Open the feed of `tier` levels."""
      streams = self.client.usdm_futures.public_streams
      symbol = self.symbol.lower()
      if tier == 1:
        return streams.book_ticker(symbol, keep_latest=keep_latest).map(parse_bbo)
      else:
        return streams.partial_depth(
          symbol, levels=tier, speed=DEFAULT_STREAM_SPEED, keep_latest=keep_latest
        ).map(parse_depth)

    return shared_books(
      self.shared,
      (self.exchange_id, self.symbol, tier),
      feed,
      levels=levels,
      queue_size=queue_size,
      overflow=overflow,
    )

  @wrap_exceptions
  async def index(self, *, settings: Settings = {}) -> Decimal:
    raw = await self.client.usdm_futures.http.market.premium_index(symbol=self.symbol)
    return one_mark_price(raw)['indexPrice']

  @wrap_exceptions
  async def next_funding(self, *, ttl: timedelta | None = None) -> NextFunding:
    raw = await self.client.usdm_futures.http.market.premium_index(symbol=self.symbol)
    premium = one_mark_price(raw)
    info = await self.client.usdm_futures.http.market.funding_info()
    cfg = next((f for f in info if f['symbol'] == self.symbol), None)
    interval_hours = cfg['fundingIntervalHours'] if cfg else 8
    return NextFunding(
      rate=premium['lastFundingRate'],
      time=premium['nextFundingTime'],
      interval=timedelta(hours=interval_hours),
    )

  @PaginatedResponse.lift
  async def funding_rates(
    self, start: datetime | None = None, end: datetime | None = None
  ):
    """Fetch historical funding rates.

    An omitted start begins one millisecond after the epoch, before Binance existed.
    The venue treats zero as an omitted bound and returns a recent slice instead.
    The typed client's walk then advances through every retained page.
    """
    earliest = datetime(1970, 1, 1, microsecond=1000, tzinfo=timezone.utc)
    lower = max(start, earliest) if start is not None else earliest
    if end is not None and end < lower:
      return
    paging = self.client.usdm_futures.http.market.funding_rate_paged(
      self.symbol,
      start_time=lower,
      end_time=end,
      limit=1000,
    ).via(self.call_binance)
    async for rows in paging:
      yield [FundingRate(rate=r['fundingRate'], time=r['fundingTime']) for r in rows]

  def candles(
    self,
    interval: CandleInterval,
    start: datetime,
    end: datetime,
  ) -> PaginatedResponse[Candle]:
    """Fetch USD-M trade candles, preserving the venue's native page order."""
    self.check_candles(interval, start, end)
    return PaginatedResponse(self.walk_candles(interval, start, end))

  async def walk_candles(
    self,
    interval: CandleInterval,
    start: datetime,
    end: datetime,
  ) -> AsyncIterator[Sequence[Candle]]:
    """Fetch and retry individual pages within the requested half-open range."""
    if start == end:
      return
    paging = self.client.usdm_futures.http.market.klines_paged(
      self.symbol,
      interval=interval,
      start_time=start,
      end_time=end,
      limit=1000,
    ).via(self.call_binance)
    async for rows in paging:
      page = [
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
      if page:
        yield page

  async def rules(self, *, refetch: bool = False) -> Rules:
    """Read public USD-M filters; price/quantity precision are not increments."""
    symbols = await self.shared.load_perp_symbols(refetch=refetch)
    info = symbols[self.symbol]
    filters = {item['filterType']: item for item in info['filters']}
    price = filters['PRICE_FILTER']
    lot = filters['LOT_SIZE']
    percent = filters.get('PERCENT_PRICE')
    notional = filters.get('MIN_NOTIONAL')
    tick_size = price.get('tickSize')
    step_size = lot.get('stepSize')
    if tick_size is None or step_size is None or tick_size <= 0 or step_size <= 0:
      raise ValueError(
        'Binance futures filters lack positive price/quantity increments'
      )
    # Regular, non-discounted USDT crypto perpetual schedule, checked 2026-09-10:
    # https://www.binance.com/en-BH/fee/futureFee
    # Do not extend this rate to USDC, TradFi or other products by guessing.
    standard = (
      info['quoteAsset'] == 'USDT'
      and info['underlyingType'] == 'COIN'
      and info['contractType'] == 'PERPETUAL'
    )
    return Rules(
      fee_asset=info['marginAsset'],
      tick_size=tick_size,
      step_size=step_size,
      fixed_min_qty=lot.get('minQty') or None,
      max_qty=lot.get('maxQty') or None,
      fixed_min_price=price.get('minPrice') or None,
      fixed_max_price=price.get('maxPrice') or None,
      min_value=notional.get('notional') if notional is not None else None,
      rel_min_price=percent.get('multiplierDown') if percent is not None else None,
      rel_max_price=percent.get('multiplierUp') if percent is not None else None,
      fees=Fees.symmetric(maker=Decimal('0.0002'), taker=Decimal('0.0005'))
      if standard
      else None,
      api=info['status'] == 'TRADING',
      details=info,
    )

  @wrap_exceptions
  async def fees(self, *, refetch: bool = False) -> Fees:
    """Read ordinary-order account commissions, excluding RPI and BNB payment."""
    rates = await self.client.usdm_futures.http.trading.trading_fee(self.symbol)
    maker = rates.get('makerCommissionRate')
    taker = rates.get('takerCommissionRate')
    if (
      rates.get('symbol', self.symbol) != self.symbol or maker is None or taker is None
    ):
      raise ValueError('Binance futures account fee response is missing matching rates')
    return Fees.symmetric(maker=maker, taker=taker)

  async def open_orders(self) -> Sequence[OrderState]:
    raise futures_permission_error('open_orders', self.id)

  def trades_history(self, start: datetime, end: datetime) -> PaginatedResponse[Trade]:
    raise futures_permission_error('trades_history', self.id)

  def trades_stream(
    self,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Trade]]:
    raise futures_permission_error('trades_stream', self.id)

  async def available_notional(self, *, ttl: timedelta | None = None) -> Decimal:
    raise futures_permission_error('available_notional', self.id)

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    raise not_implemented('place_order', self.id)

  async def cancel_order(self, id: str, *, settings: Settings = {}) -> object:
    raise not_implemented('cancel_order', self.id)

  @wrap_exceptions
  async def cancel_all_after(self, after: timedelta) -> CancelAfter:
    """Count this symbol's orders down with `countdownCancelAll`, in milliseconds; `timedelta(0)` disarms.

    `after` rounds to the nearest millisecond, but a positive one never to `0`, which
    would disarm.

    Per symbol: each contract has its own countdown, and it cancels only this symbol's
    orders. The request mirrors Aster's verified one; like the other private USD-M
    endpoints, it has not been run against an account with USD-M Futures access (see
    `futures_permission_error`).
    """
    timer = CancelAfter.checked(after, scope='market')
    countdown = max(1, round(after / timedelta(milliseconds=1))) if after else 0
    await self.client.usdm_futures.http.trading.countdown_cancel_all(
      self.symbol, countdown_time=countdown
    )
    return timer

  def funding_payments(
    self, start: datetime, end: datetime
  ) -> PaginatedResponse[FundingPayment]:
    raise futures_permission_error('funding_payments', self.id)

  async def perp_position(self, *, ttl: timedelta | None = None) -> PerpPosition:
    raise futures_permission_error('perp_position', self.id)

  async def perp_collateral(self, *, ttl: timedelta | None = None) -> PerpCollateral:
    raise futures_permission_error('perp_collateral', self.id)
