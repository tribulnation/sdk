"""USDT perpetuals."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from typing_extensions import (
  AsyncIterable,
  AsyncIterator,
  Awaitable,
  Callable,
  Literal,
  Sequence,
)
from typed_gate.futures.schemas import Contract, FuturesOrder
from tribulnation.sdk.core import (
  OrderNotFound,
  PaginatedResponse,
)
from tribulnation.sdk.market import (
  Book,
  Candle,
  CandleInterval,
  Fees,
  FundingPayment,
  FundingRate,
  NextFunding,
  Order,
  OrderState,
  Rules,
  Settings,
)

from tribulnation.gate.core import present, wrap_exceptions
from .impl import account, history, parse, trading
from .impl.market import FEES_TTL, check_levels
from .impl.mixin import LISTING_TTL, MODES_TTL
from .impl.perp_account import GatePerpAccount
from .impl.orders import gate_settings, native_order, perp_request
from .impl.rules import contract_size, perp_rules
from .impl.streams import merged_books, perp_fills

BOOK_LEVELS = 300
"""The most levels per side of `depth`."""


@dataclass(frozen=True, kw_only=True)
class GatePerpMarket(GatePerpAccount):
  """A perpetual settled in USDT. Its sizes are in base units, never in contracts.

  Nothing about its account and its orders has run against Gate: it follows Gate's
  documentation.
  """

  CANDLES_PAGE = 2000

  @property
  def exchange_id(self) -> Literal['perp']:
    """`perp`."""
    return 'perp'

  async def rules(self, *, refetch: bool = False) -> Rules:
    """Fetch the contract's rules, reused for an hour unless `refetch`.

    Gate refuses a price too far from the mark: `rel_min_price` and `rel_max_price`.

    Raises:
      ValueError: Gate no longer lists it.
    """
    return perp_rules(await self.listed(ttl=None if refetch else LISTING_TTL))

  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    """Fetch the order book, at most 300 levels per side, which is also the default.

    `depth_stream` has 400.
    """
    check_levels(levels)
    limit = min(levels or BOOK_LEVELS, BOOK_LEVELS)
    row = await self.call_gate(
      lambda: self.client.futures.order_book(
        contract=self.symbol, settle='usdt', limit=limit
      )
    )
    return parse.book(
      bids=[(level['p'], level['s']) for level in row['bids']],
      asks=[(level['p'], level['s']) for level in row['asks']],
      time=row['current'],
      size=self.size,
    )

  @wrap_exceptions
  async def open_book(
    self,
  ) -> tuple[AsyncIterable[Book], Callable[[], Awaitable[object]]]:
    """Open the contract's channel of books."""
    stream = await self.client.streams.futures.obu(
      self.symbol, level=400, settle='usdt'
    )
    return merged_books(stream, self.size), stream.unsubscribe

  async def candle_page(
    self, interval: CandleInterval, *, start: datetime, end: datetime
  ) -> Sequence[Candle]:
    """The contract's candles between two times."""
    rows = await self.call_gate(
      lambda: self.client.futures.candlesticks(
        self.symbol, settle='usdt', interval=interval, from_=start, to=end
      )
    )
    return [parse.perp_candle(row, self.size) for row in rows]

  async def contract(self, *, ttl: timedelta | None = None) -> Contract:
    """The contract alone, with its prices and funding."""
    return await self.cache.reads.read(
      ('contract', self.symbol),
      lambda: self.call_gate(
        lambda: self.client.futures.contract(contract=self.symbol, settle='usdt')
      ),
      ttl=ttl,
    )

  async def index(self, *, settings: Settings = {}) -> Decimal:
    """Fetch the index price."""
    return (await self.contract())['index_price']

  async def next_funding(self, *, ttl: timedelta | None = None) -> NextFunding:
    """Fetch the predicted rate of the next settlement; longs pay when it is positive."""
    return parse.next_funding(await self.contract(ttl=ttl))

  def funding_rates(
    self, start: datetime | None = None, end: datetime | None = None
  ) -> PaginatedResponse[FundingRate]:
    """Fetch the rates charged within `[start, end]`, newest first.

    Gate keeps years of them, 90 per request.

    Raises:
      ValueError: A bound has no timezone.
    """
    history.check_bounds(start, end)
    return PaginatedResponse(self.funding_pages(start, end))

  async def funding_pages(
    self, start: datetime | None, end: datetime | None
  ) -> AsyncIterator[Sequence[FundingRate]]:
    """The pages back from `end` until `start`, which is not sent: Gate refuses one older
    than 180 days, and serves the same rates without it. Its own end is exclusive."""
    to = None if end is None else end + timedelta(seconds=1)
    pages = self.client.futures.funding_rate_history_paged(
      self.symbol, settle='usdt', to=to
    )
    async for page in pages.via(self.call_gate):
      kept = [row for row in page if start is None or row['t'] >= start]
      if kept:
        yield [FundingRate(rate=row['r'], time=row['t']) for row in kept]
      if len(kept) < len(page):
        break

  def funding_payments(
    self, start: datetime, end: datetime
  ) -> PaginatedResponse[FundingPayment]:
    """Fetch the account's funding payments within `[start, end]`, positive when received.

    Raises:
      ValueError: A bound has no timezone.
    """
    history.check_bounds(start, end)
    return PaginatedResponse(self.payment_pages(start, end))

  async def payment_pages(
    self, start: datetime, end: datetime
  ) -> AsyncIterator[Sequence[FundingPayment]]:
    """The contract's payments, without its name."""
    async for page in history.funding(self, start, end, contract=self.symbol):
      yield [FundingPayment(amount=row.amount, time=row.time) for row in page]

  async def fees(self, *, refetch: bool = False) -> Fees:
    """Fetch the account's rates on this contract, reused for an hour unless `refetch`.

    Raises:
      MissingData: Gate does not send both rates.
    """
    rates = await self.cache.reads.read(
      ('fees', self.id),
      lambda: self.call_gate(
        lambda: self.client.futures.fee('usdt', contract=self.symbol)
      ),
      ttl=None if refetch else FEES_TTL,
    )
    return account.fees(rates, self.symbol)

  def fill_pages(
    self, start: datetime, end: datetime
  ) -> AsyncIterator[Sequence[parse.Fill]]:
    """The contract's fills."""
    return history.perp_pages(self, start, end, contract=self.symbol)

  @wrap_exceptions
  async def open_fills(
    self,
  ) -> tuple[AsyncIterable[parse.Fill], Callable[[], Awaitable[object]]]:
    """Open the channel of the account's fills on every contract, which takes its user ID."""
    detail = await self.call_gate(self.client.account.detail)
    user_id = present(detail.get('user_id'), 'the account', 'user_id')
    stream = await self.client.streams.futures.usertrades(
      user_id, contracts=['!all'], settle='usdt'
    )
    return perp_fills(stream), stream.unsubscribe

  async def query_order(self, id: str) -> OrderState | None:
    """Read one order of this contract, `None` when Gate does not have it here.

    Gate keeps an order that was cancelled without a fill for a short time only.
    """
    row = await trading.find(self, lambda: self.client.futures.order(id, settle='usdt'))
    if row is not None and row.get('contract') == self.symbol:
      return parse.perp_order(row, self.symbol, self.size)

  async def open_orders(self) -> Sequence[OrderState]:
    """Fetch the open orders of this contract. Trigger orders placed elsewhere are not in
    it."""
    rows = await self.pending_orders(self.symbol)
    return [parse.perp_order(row, self.symbol, self.size) for row in rows]

  async def ready(self, order: Order, settings: Settings) -> trading.ReadyOrder:
    """Check an order against the contract's rules and the account's modes."""
    venue = gate_settings(settings, kind='perp')
    contract = await self.listed(ttl=LISTING_TTL)
    native = native_order(order, perp_rules(contract))
    await self.trading_account(ttl=MODES_TTL)
    size = contract_size(contract)
    request = perp_request(native, self.symbol, size=size, settings=venue)

    async def send(deadline: datetime) -> parse.Placed:
      """Send it."""
      row = await self.client.futures.create_order(
        request, settle='usdt', x_gate_exptime=deadline
      )
      return parse.perp_placed(row, size)

    return trading.ReadyOrder(client_order_id=native.client_order_id, send=send)

  async def cancel_order(self, id: str, *, settings: Settings = {}) -> FuturesOrder:
    """Cancel one order. Gate finds it by its ID alone, even on another contract.

    Raises:
      OrderNotFound: The order filled, was cancelled or never existed.
    """
    return await trading.cancel(
      self, lambda: self.client.futures.cancel_order(id, settle='usdt')
    )

  async def cancel_open_orders(
    self, *, settings: Settings = {}
  ) -> Sequence[FuturesOrder]:
    """Cancel every open order of this contract."""
    try:
      return await trading.cancel(
        self, lambda: self.client.futures.cancel_orders('usdt', contract=self.symbol)
      )
    except OrderNotFound:
      return []

  async def start_timer(self, seconds: int) -> object:
    """Set the timer of this contract."""
    return await self.client.futures.countdown_cancel_all(
      seconds, settle='usdt', contract=self.symbol
    )
