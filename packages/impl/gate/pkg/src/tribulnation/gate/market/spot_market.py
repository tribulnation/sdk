"""Spot pairs."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from typing_extensions import (
  AsyncIterable,
  AsyncIterator,
  Awaitable,
  Callable,
  ClassVar,
  Literal,
  Sequence,
)
from typed_gate.core.envelope import error as gate_error
from typed_gate.spot.cancel_orders import OrderCancel
from typed_gate.spot.schemas import CurrencyPair
from typed_gate.spot.schemas import Order as PairOrder
from tribulnation.sdk.core import NotSupported, OrderNotFound
from tribulnation.sdk.market import (
  Book,
  Candle,
  CandleInterval,
  Fees,
  Order,
  OrderState,
  Settings,
  SpotBalances,
  SpotMarket,
  SpotRules,
)

from tribulnation.gate.core import wrap_exceptions
from .impl import account, history, parse, trading
from .impl.errors import GONE, NO_ORDER, translated
from .impl.market import FEES_TTL, GateTradingMarket, check_levels
from .impl.mixin import LISTING_TTL, BookLevel, find
from .impl.orders import gate_settings, native_order, spot_request
from .impl.rules import spot_rules
from .impl.streams import merged_books, quotes, spot_fills

BOOK_LEVELS = 100
"""The most levels per side of `depth`. Gate sends up to 5000, but above 100 from a copy that
can be a minute old."""
UNIT = Decimal(1)
"""Spot sizes are in base units."""


@dataclass(frozen=True, kw_only=True)
class GateSpotMarket(GateTradingMarket, SpotMarket):
  """A pair, traded with the spot balance and never with a loan.

  Nothing about its account and its orders has run against Gate: it follows Gate's
  documentation.
  """

  CANDLES_PAGE = 999
  COMPOSES_MARGIN: ClassVar[bool] = True

  size: Decimal = UNIT

  @property
  def exchange_id(self) -> Literal['spot']:
    """`spot`."""
    return 'spot'

  async def rules(self, *, refetch: bool = False) -> SpotRules:
    """Fetch the pair's rules, reused for an hour unless `refetch`.

    Raises:
      ValueError: Gate no longer lists it.
    """
    return spot_rules(await self.pair(ttl=None if refetch else LISTING_TTL))

  async def pair(self, *, ttl: timedelta | None) -> CurrencyPair:
    """The pair in Gate's list.

    Raises:
      ValueError: Gate no longer lists it.
    """
    pairs = await self.pairs(ttl=ttl)
    if self.symbol not in pairs:
      raise ValueError(f'Unknown Gate pair: {self.symbol}')
    return pairs[self.symbol]

  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    """Fetch the order book, at most 100 levels per side, which is also the default.

    `depth_stream` has 400.
    """
    check_levels(levels)
    limit = min(levels or BOOK_LEVELS, BOOK_LEVELS)
    row = await self.call_gate(
      lambda: self.client.spot.order_book(currency_pair=self.symbol, limit=limit)
    )
    return parse.book(
      bids=row['bids'], asks=row['asks'], time=row['current'], size=UNIT
    )

  @wrap_exceptions
  async def open_book(
    self, level: BookLevel
  ) -> tuple[AsyncIterable[Book], Callable[[], Awaitable[object]]]:
    """Open the pair's channel of books."""
    stream = await self.client.streams.spot.obu(self.symbol, level=level)
    return merged_books(stream, UNIT), stream.unsubscribe

  @wrap_exceptions
  async def open_quotes(
    self,
  ) -> tuple[AsyncIterable[Book], Callable[[], Awaitable[object]]]:
    """Open the pair's channel of the best bid and ask."""
    stream = await self.client.streams.spot.book_ticker([self.symbol], validate=False)
    return quotes(stream, UNIT), stream.unsubscribe

  async def candle_page(
    self, interval: CandleInterval, *, start: datetime, end: datetime
  ) -> Sequence[Candle]:
    """The pair's candles between two times."""
    rows = await self.call_gate(
      lambda: self.client.spot.candlesticks(
        self.symbol, interval=interval, from_=start, to=end
      )
    )
    return [parse.spot_candle(row) for row in rows]

  async def balances(self, *, ttl: timedelta | None = None) -> SpotBalances:
    """Fetch the spot balance of both assets. What orders hold is in `total` only.

    Raises:
      NotImplementedError: The account is unified.
      MissingData: Gate leaves out an amount.
    """
    pair = await self.pair(ttl=LISTING_TTL)
    rows = await self.spot_accounts(ttl=ttl)
    return SpotBalances(
      base=account.balance(rows, pair['base']),
      quote=account.balance(rows, pair['quote']),
    )

  async def margin_balances(self, *, ttl: timedelta | None) -> SpotBalances:
    """The balances that orders spend: those of the pair's two assets.

    Raises:
      NotSupported: Orders on the pair can be paid in several currencies.
      NotImplementedError: The account is unified.
      MissingData: Gate leaves out an amount.
    """
    if (await self.pair(ttl=LISTING_TTL)).get('trade_quotes') is not None:
      raise NotSupported(
        f'Gate margin snapshots are not supported on {self.symbol}: its orders are paid '
        'in one of several currencies'
      )
    return await self.balances(ttl=ttl)

  async def fees(self, *, refetch: bool = False) -> Fees:
    """Fetch the account's rates on this pair, reused for an hour unless `refetch`.

    They leave out the discount for paying in GT.

    Raises:
      MissingData: Gate does not send both rates.
    """
    rates = await self.cache.reads.read(
      ('fees', self.id),
      lambda: self.call_gate(lambda: self.client.spot.batch_fee(self.symbol)),
      ttl=None if refetch else FEES_TTL,
    )
    return account.fees(rates, self.symbol)

  def fill_pages(
    self, start: datetime, end: datetime
  ) -> AsyncIterator[Sequence[parse.Fill]]:
    """The pair's fills, in windows of 30 days."""
    return history.spot_pages(self, start, end, pair=self.symbol)

  @wrap_exceptions
  async def open_fills(
    self,
  ) -> tuple[AsyncIterable[parse.Fill], Callable[[], Awaitable[object]]]:
    """Open the channel of the account's fills on every pair."""
    stream = await self.client.streams.spot.usertrades(['!all'])
    return spot_fills(stream), stream.unsubscribe

  async def query_order(self, id: str) -> OrderState | None:
    """Read one order of this pair, `None` when Gate does not have it."""
    row = await find(
      self,
      lambda: self.client.spot.order(order_id=id, currency_pair=self.symbol),
      NO_ORDER,
    )
    if row is not None:
      return parse.spot_order(row, self.symbol)

  async def open_orders(self) -> Sequence[OrderState]:
    """Fetch the open orders of this pair. Trigger orders placed elsewhere are not in it.

    Gate sends 100 at a time. With more, one can be missing when another ends during the
    read: `query_order` tells.
    """
    pages = self.client.spot.orders_paged('open', currency_pair=self.symbol, limit=100)
    rows = {row.get('id'): row for row in await pages.via(self.call_gate)}
    return [parse.spot_order(row, self.symbol) for row in rows.values()]

  async def ready(self, order: Order, settings: Settings) -> trading.ReadyOrder:
    """Check an order against the pair's rules.

    Raises:
      NotImplementedError: Orders on the pair can be paid in several currencies.
    """
    gate_settings(settings, kind='spot')
    pair = await self.pair(ttl=LISTING_TTL)
    if (quotes := pair.get('trade_quotes')) is not None:
      raise NotImplementedError(
        f'Gate orders on {self.symbol} are not supported: they are paid in one of '
        f'{", ".join(quotes)}, and Gate does not say which without being told'
      )
    native = native_order(
      order, spot_rules(pair), max_value=pair.get('max_quote_amount')
    )
    request = spot_request(native, self.symbol)

    async def send(deadline: datetime) -> parse.Placed:
      """Send it."""
      row = await self.client.spot.create_order(request, x_gate_exptime=deadline)
      return parse.spot_placed(row)

    return trading.ReadyOrder(client_order_id=native.client_order_id, send=send)

  async def cancel_order(self, id: str, *, settings: Settings = {}) -> PairOrder:
    """Cancel one order of this pair.

    Raises:
      OrderNotFound: The order filled, was cancelled or never existed.
    """
    return await trading.cancel(
      self,
      lambda: self.client.spot.cancel_order(order_id=id, currency_pair=self.symbol),
    )

  async def cancel_open_orders(
    self, *, settings: Settings = {}
  ) -> Sequence[OrderCancel]:
    """Cancel every open order of this pair, margin orders placed elsewhere included.

    Raises:
      Error: An order could not be cancelled, and may still be open.
    """
    try:
      rows = await trading.cancel(
        self, lambda: self.client.spot.cancel_orders(currency_pair=self.symbol)
      )
    except OrderNotFound:
      return []
    for row in rows:
      label = row.get('label')
      if not row.get('succeeded') and label not in GONE:
        raise translated(
          gate_error(
            label or '',
            f'Gate did not cancel order {row.get("id")}, which may still be open',
            row.get('message'),
          )
        )
    return rows

  async def start_timer(self, seconds: int) -> object:
    """Set the timer of this pair."""
    return await self.client.spot.countdown_cancel_all(
      seconds, currency_pair=self.symbol
    )
