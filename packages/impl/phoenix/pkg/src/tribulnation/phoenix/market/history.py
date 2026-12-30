"""Ended orders, personal fills and their stream, funding rates and payments, and candles."""

from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from typing_extensions import AsyncIterable, AsyncIterator, Mapping, Sequence, TypeVar
from typed_core import PaginatedResponse
from typed_phoenix.schemas import OrderV2, Trade as TradeRow
from typed_phoenix.streams.trader_state import TraderFill, TraderStateMessage
from tribulnation.sdk.core import BadRequest, OverflowPolicy
from tribulnation.sdk.market import (
  Candle,
  CandleInterval,
  ExchangeFundingPayment,
  ExchangeTrade,
  FundingRate,
  OrderResponse,
  OrderState,
  Trade,
)

from ..core import COLLATERAL, Shared
from ..sender import Sender
from .common import book_sequence, order_id

T = TypeVar('T')
CANDLE_INTERVALS = frozenset[CandleInterval](('1m', '5m', '15m', '1h', '4h', '1d'))
CANDLES = 1000
"""Candles of one page."""
PAGE = 100
"""Rows of one page of the account's histories."""
RATES = timedelta(hours=500)
"""One window of funding rates: Phoenix refuses one of over a year."""
CLOCKS = timedelta(minutes=1)
"""How far this computer's clock may be from the chain's."""
Place = tuple[int, int, int]
"""Where on the chain an instruction ran: slot, transaction and instruction."""


async def candles(
  shared: Shared, symbol: str, interval: CandleInterval, start: datetime, end: datetime
) -> AsyncIterable[Sequence[Candle]]:
  """Trade candles opening in `[start, end)`, oldest first. Phoenix refuses equal bounds.

  It also sends candles without a trade, which are left out: at the mark price, or from
  another exchange for the time before it listed the market.
  """
  if start < end:
    pages = shared.client.exchange.candles_v2_paged(
      symbol=symbol, timeframe=interval, from_=start, to=end, limit=CANDLES
    )
    async for page in pages.via(shared.call):
      found = [
        Candle(
          time=c['time'],
          open=c['open'],
          high=c['high'],
          low=c['low'],
          close=c['close'],
          volume=c.get('volume'),
          quote_volume=c.get('volumeQuote'),
          trades=c.get('tradeCount'),
        )
        for c in page
        if c.get('tradeCount') != 0
      ]
      if found:
        yield found


async def funding_rates(
  shared: Shared, symbol: str, start: datetime | None, end: datetime | None
) -> AsyncIterable[Sequence[FundingRate]]:
  """Settled rates with `start <= time <= end`, newest first. Phoenix gives them in percent.

  Phoenix answers only the newest rates of a long range, so they are read in windows that
  fit. Without `start`, until a window has none.
  """
  last = end or datetime.now(timezone.utc)
  upper = last
  more = start is None or start <= last
  while more:
    lower = upper - RATES if start is None else max(upper - RATES, start)
    found = await shared.call(
      lambda: shared.client.exchange.funding_rate_history(
        symbol, start_time=lower, end_time=upper, limit=501
      )
    )
    # Both bounds of a window are inclusive, and it shares them with its neighbours.
    rates = [
      FundingRate(rate=row['fundingRatePercentage'] / 100, time=row['timestamp'])
      for row in reversed(found['rates'])
      if row['timestamp'] < upper or upper == last
    ]
    if rates:
      yield rates
    more = bool(found['rates']) if start is None else lower > start
    upper = lower


async def pages_of(
  shared: Shared, pages: PaginatedResponse[T, str]
) -> AsyncIterable[Sequence[T]]:
  """The pages of one of the account's histories; none for a wallet that never used
  Phoenix, which it answers with a 404."""
  try:
    async for page in pages.via(shared.call):
      yield page
  except BadRequest as exc:
    if exc.args[0] != 404:
      raise


async def funding_payments(
  shared: Shared, symbol: str | None, start: datetime, end: datetime
) -> AsyncIterable[Sequence[ExchangeFundingPayment]]:
  """The cross account's funding with `start <= time <= end`, newest first, positive when
  received. Phoenix does not filter by time, so this pages back from now."""
  pages = shared.client.trader.funding_history_paged(
    authority=shared.require_address(), trader_pda_index=0, symbol=symbol, limit=PAGE
  )
  async for page in pages_of(shared, pages):
    rows = [
      ExchangeFundingPayment(
        amount=row['fundingPayment'], time=row['timestamp'], market_id=row['symbol']
      )
      for row in page
      if start <= row['timestamp'] <= end and row['subaccountIndex'] == 0
    ]
    if rows:
      yield rows
    if page and page[-1]['timestamp'] < start:
      break


def ended_orders(
  shared: Shared, symbol: str | None
) -> AsyncIterable[Sequence[OrderV2]]:
  """The wallet's orders that ended, isolated accounts included, the last to end first. One
  that never rested ended when it was sent."""
  pages = shared.client.trader.orders_v2_paged(
    user_pubkey=shared.require_address(), market_symbol=symbol, limit=PAGE
  )
  return pages_of(shared, pages)


def rested_id(order: OrderV2) -> str | None:
  """The id of an order that rested; `None` for one that did not."""
  if placed := order.get('placedOrder'):
    number = book_sequence(placed['orderSequenceNumber'], buy=placed['side'] == 'buy')
    return order_id(placed['price'], number)


def ended_at(order: OrderV2) -> datetime:
  """When an order ended."""
  state = order.get('currentOrderState')
  ends = (state.get('cancelledAt'), state.get('lastFillAt')) if state else ()
  return max([order['createdAt'], *[time for time in ends if time is not None]])


def parse_ended(id: str, order: OrderV2) -> OrderState | None:
  """An order that rested, whole: what it filled on arrival and while it rested. `None`
  while Phoenix does not say what became of it."""
  if rest := order.get('currentOrderState'):
    arrival = order.get('fillBeforePlacement')
    filled = rest['filledBaseQty'] + (arrival['totalBaseQtyFilled'] if arrival else 0)
    sign = 1 if rest['side'] == 'buy' else -1
    return OrderState(
      id=id,
      price=rest['price'],
      qty=sign * order['intended']['baseQty'],
      filled_qty=sign * filled,
      active=rest['orderStatus'] == 'active',
      details=order,
    )


async def ended_order(shared: Shared, symbol: str, id: str) -> OrderState | None:
  """An order of the cross account that rested and ended, by id. One that was sent here is
  looked for among those that ended since, and any other among all."""
  sent = shared.sender.found.get(id)
  async for page in ended_orders(shared, symbol):
    for order in page:
      cross = order['traderPdaIndex'] == 0 and order['traderSubaccountIndex'] == 0
      if cross and rested_id(order) == id:
        return parse_ended(id, order)
    if sent is not None and page and ended_at(page[-1]) < sent.signed_on - CLOCKS:
      break


@dataclass(kw_only=True)
class Orders:
  """The orders that a walk through the fills needs, read only as far back as it is."""

  pages: AsyncIterator[Sequence[OrderV2]]
  """What is left of `ended_orders`."""
  taken: dict[Place, OrderV2] = field(default_factory=dict[Place, OrderV2])
  """By the instruction that sent them."""
  rested: dict[tuple[str, str], OrderV2] = field(
    default_factory=dict[tuple[str, str], OrderV2]
  )
  """Those that rested, by market and id."""
  oldest: datetime | None = None
  """When the last one read ended."""

  async def back_to(self, time: datetime):
    """Read every order that ended since `time`: an order ends at its last fill or
    later."""
    while self.oldest is None or self.oldest >= time:
      page = await anext(self.pages, None)
      if page is None:
        break
      for order in page:
        self.oldest = ended_at(order)
        self.taken[place_of(order)] = order
        if id := rested_id(order):
          self.rested[order['marketSymbol'], id] = order


def place_of(row: OrderV2 | TradeRow) -> Place:
  """Where the instruction of a row ran."""
  return row['slot'], row['slotIndex'], row['instructionIndex']


def clean(price: Decimal) -> Decimal:
  """A fill's price, to 12 digits: Phoenix sends rounding noise after them, such as
  `676.1500000000001`."""
  return Decimal(f'{round(price, 11 - price.adjusted()).normalize():f}')


def maker_order_id(row: TradeRow) -> str | None:
  """The id of the resting order that a fill is of; `None` for a taker fill. That one can have
  a number too, but it is the other side's."""
  number = row.get('orderSequenceNumber')
  if row['liquidity'] == 'maker' and number is not None:
    buy = row['baseLotsDelta'] > 0
    return order_id(clean(row['price']), book_sequence(number, buy=buy))


def parse_trade(row: TradeRow, orders: Orders, sender: Sender) -> ExchangeTrade:
  """A fill from the account's history. The order of a taker fill is the one that the same
  instruction sent."""
  maker = row['liquidity'] == 'maker'
  if maker:
    id = maker_order_id(row)
    order = orders.rested.get((row['marketSymbol'], id)) if id else None
  else:
    order = orders.taken.get(place_of(row))
    id = (rested_id(order) or row.get('signature')) if order else None
  sent = sender.found.get(id) if id else None
  client_id = order['intended'].get('clientOrderId') if order else None
  return ExchangeTrade(
    id=row.get('fillId'),
    order_id=id,
    client_order_id=sent.client_order_id if sent else client_id,
    price=clean(row['price']),
    qty=row['baseLotsDelta'],
    time=row['timestamp'],
    maker=maker,
    fee=Trade.Fee(amount=row['fees'], asset=COLLATERAL),
    details=row,
    market_id=row['marketSymbol'],
  )


def fills(shared: Shared, symbol: str | None) -> AsyncIterable[Sequence[TradeRow]]:
  """The cross account's fills, newest first."""
  pages = shared.client.trader.trades_v2_paged(
    user_pubkey=shared.require_address(),
    trader_pda_index=0,
    subaccount_index=0,
    market_symbol=symbol,
    limit=PAGE,
  )
  return pages_of(shared, pages)


async def filled_at_rest(
  shared: Shared, symbol: str, most: Mapping[str, Decimal]
) -> Mapping[str, Decimal]:
  """What reduce-only orders have filled since they rest, unsigned.

  Phoenix drops such an order when the position is closed or changes side, so none is older
  than the last fill that did. Nor is one sent here older than its signing.

  Args:
    shared: The owner of the client.
    symbol: Their market.
    most: The most that each had filled when the account was read, by id: a fill since then
      does not count.
  """
  filled = dict.fromkeys(most, Decimal(0))
  sent = [shared.sender.found.get(id) for id in most]
  signed = [order.signed_on for order in sent if order is not None]
  oldest = min(signed) - CLOCKS if len(signed) == len(most) else None
  async for page in fills(shared, symbol):
    for row in page:
      if (id := maker_order_id(row)) in filled:
        filled[id] += abs(row['baseLotsDelta'])
    opened = any(row['baseLotsBefore'] * row['baseLotsAfter'] <= 0 for row in page)
    before = oldest is not None and page and page[-1]['timestamp'] < oldest
    if opened or before or all(filled[id] >= most[id] for id in most):
      break
  return {id: min(size, most[id]) for id, size in filled.items()}


async def trades_history(
  shared: Shared, symbol: str | None, start: datetime, end: datetime
) -> AsyncIterable[Sequence[ExchangeTrade]]:
  """The cross account's fills with `start <= time <= end`, newest first. Phoenix does not
  filter by time, so this pages back from now.

  Only taker fills need the orders read back to them. A wallet that quotes can cancel
  thousands an hour, so maker fills, which have their order's id, do without.
  """
  orders = Orders(pages=aiter(ended_orders(shared, symbol)))
  async for page in fills(shared, symbol):
    rows = [row for row in page if start <= row['timestamp'] <= end]
    if rows:
      taken = [row['timestamp'] for row in rows if row['liquidity'] == 'taker']
      if taken:
        await orders.back_to(taken[-1])
      yield [parse_trade(row, orders, shared.sender) for row in rows]
    if page and page[-1]['timestamp'] < start:
      break


def parse_fill(row: TraderFill, sender: Sender) -> Trade:
  """A fill from the account's stream, which names its transaction and not its order: that
  is known for the taker fills of an order sent here. The fill can come before the order's
  id is known."""
  maker = row['liquidity'] == 'maker'
  order = None if maker else sender.found.get(row['signature'])
  placed = order.result if order else None
  return Trade(
    id=row.get('fillId'),
    order_id=placed.id if isinstance(placed, OrderResponse) else None,
    client_order_id=order.client_order_id if order else None,
    price=clean(row['price']),
    qty=row['baseQtyAfter'] - row['baseQtyBefore'],
    time=row['timestamp'],
    maker=maker,
    fee=Trade.Fee(amount=row['fee'], asset=COLLATERAL),
    details=row,
  )


@asynccontextmanager
async def trades_stream(
  shared: Shared, symbol: str, *, queue_size: int, overflow: OverflowPolicy
):
  """Fan out the wallet's changes, filtered to the cross account's fills in one market.

  The bounded queue holds every market's changes, since they share one upstream.
  """

  async def fills(messages: AsyncIterable[TraderStateMessage]) -> AsyncIterator[Trade]:
    """The market's fills in each message."""
    async for message in messages:
      if message['messageType'] == 'delta':
        for change in message['deltas']:
          if change['subaccountIndex'] == 0:
            for row in change.get('tradeHistory', []):
              if row['market'] == symbol:
                yield parse_fill(row, shared.sender)

  source = shared.trader_updates
  async with source.subscribe(queue_size=queue_size, overflow=overflow) as stream:
    yield fills(stream)
