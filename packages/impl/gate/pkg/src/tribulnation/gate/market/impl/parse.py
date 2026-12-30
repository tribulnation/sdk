"""Gate's market data, orders and fills as SDK types, in base units. No I/O."""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal

from typing_extensions import Iterable, Literal, TypedDict
from typed_gate.core import TimestampMillis
from typed_gate.futures.candlesticks import FuturesCandlestick
from typed_gate.futures.my_trades_timerange import MyFuturesTradeTimeRange
from typed_gate.futures.schemas import Contract, FuturesOrder
from typed_gate.futures.tickers import FuturesTicker
from typed_gate.spot.schemas import Order as SpotOrder
from typed_gate.spot.schemas import Trade as SpotTrade
from typed_gate.spot.tickers import Ticker as SpotTicker
from typed_gate.streams.futures.usertrades import UsertradeData as PerpEvent
from typed_gate.streams.spot.usertrades import UsertradeData as SpotEvent
from tribulnation.sdk.market import (
  Book,
  Candle,
  ExchangeTrade,
  NextFunding,
  OrderResponse,
  OrderState,
  PerpStats,
  Ticker,
  Trade,
)

from tribulnation.gate.core import present

ZERO = Decimal(0)


def book(
  *,
  bids: Iterable[tuple[Decimal, Decimal]],
  asks: Iterable[tuple[Decimal, Decimal]],
  time: datetime,
  size: Decimal,
) -> Book:
  """A book, or the levels that change in one.

  Args:
    size: Base units per unit of Gate's sizes.
  """
  return Book(
    bids=[Book.Entry(price, qty * size) for price, qty in bids],
    asks=[Book.Entry(price, qty * size) for price, qty in asks],
    time=time,
  )


Number = Decimal | Literal['']
"""A number, or the empty string Gate sends for none."""


class Quote(TypedDict):
  """A best bid and ask. An empty side has empty strings, or a size of 0."""

  b: Number
  B: Number
  a: Number
  A: Number
  t: TimestampMillis


class QuoteMessage(TypedDict):
  """A message of the channel of the best bid and ask, of a pair or a contract."""

  result: Quote


def side(price: Number, qty: Number) -> list[tuple[Decimal, Decimal]]:
  """One side of a best bid and ask, empty when Gate sends an empty string or 0."""
  return [(price, qty)] if price and qty else []


def quote(row: Quote, size: Decimal) -> Book:
  """A best bid and ask, as a book of one level."""
  return book(
    bids=side(row['b'], row['B']),
    asks=side(row['a'], row['A']),
    time=row['t'],
    size=size,
  )


def spot_ticker(row: SpotTicker) -> Ticker:
  """A pair's ticker. Gate sends an empty string or 0 for a price that does not exist."""
  return Ticker(
    last=row['last'] or None,
    bid=row['highest_bid'] or None,
    ask=row['lowest_ask'] or None,
    base_volume_24h=row['base_volume'],
    quote_volume_24h=row['quote_volume'],
  )


def perp_ticker(row: FuturesTicker) -> Ticker:
  """A contract's ticker. A side without a price has no size either.

  `volume_24h_base` is rounded to whole units, so the volume comes from the contracts.
  """
  size = row['quanto_multiplier']
  bid, ask = row['highest_bid'] or None, row['lowest_ask'] or None
  return Ticker(
    last=row['last'] or None,
    bid=bid,
    ask=ask,
    bid_qty=None if bid is None else row['highest_size'] * size,
    ask_qty=None if ask is None else row['lowest_size'] * size,
    base_volume_24h=row['volume_24h'] * size,
    quote_volume_24h=row['volume_24h_quote'],
  )


def spot_candle(
  row: tuple[datetime, Decimal, Decimal, Decimal, Decimal, Decimal, Decimal, bool],
) -> Candle:
  """A pair's candle."""
  time, quote_volume, close, high, low, open, volume, _ = row
  return Candle(
    time=time,
    open=open,
    high=high,
    low=low,
    close=close,
    volume=volume,
    quote_volume=quote_volume,
  )


def perp_candle(row: FuturesCandlestick, size: Decimal) -> Candle:
  """A contract's candle, its volume from contracts."""
  return Candle(
    time=row['t'],
    open=row['o'],
    high=row['h'],
    low=row['l'],
    close=row['c'],
    volume=row['v'] * size,
    quote_volume=row['sum'],
  )


def next_funding(row: Contract) -> NextFunding:
  """A contract's next settlement."""
  return NextFunding(
    rate=row['funding_rate'],
    time=row['funding_next_apply'],
    interval=timedelta(seconds=row['funding_interval']),
  )


def perp_stats(row: Contract) -> PerpStats:
  """A contract's prices, funding and open interest.

  `position_size` is the size of all long positions. The `total_size` of Gate's tickers
  adds up both sides.
  """
  funding = next_funding(row)
  return PerpStats(
    index=row['index_price'],
    mark=row['mark_price'],
    funding=funding.rate,
    next_funding_time=funding.time,
    funding_interval=funding.interval,
    open_interest=row['position_size'] * row['quanto_multiplier'],
  )


@dataclass(frozen=True, kw_only=True)
class Placed:
  """The answer to an order."""

  response: OrderResponse
  ended: bool
  """Whether the order had already ended, so that its fill is final."""


def spot_placed(row: SpotOrder) -> Placed:
  """The answer to an order on a pair. Without `left`, what filled is unknown.

  Raises:
    MissingData: Gate sends no order ID.
  """
  amount, left = row.get('amount'), row.get('left')
  return Placed(
    response=OrderResponse(
      id=present(row.get('id'), row.get('currency_pair', 'the order'), 'id'),
      filled_qty=None if amount is None or left is None else amount - left,
      details=row,
    ),
    ended=row.get('status') in ('closed', 'cancelled'),
  )


def perp_placed(row: FuturesOrder, size: Decimal) -> Placed:
  """The answer to an order on a contract. Without `left`, what filled is unknown.

  Raises:
    MissingData: Gate sends no order ID.
  """
  total, left = row.get('size'), row.get('left')
  return Placed(
    response=OrderResponse(
      id=str(present(row.get('id'), row.get('contract', 'the order'), 'id')),
      filled_qty=None
      if total is None or left is None
      else (abs(total) - abs(left)) * size,
      details=row,
    ),
    ended=row.get('status') == 'finished',
  )


def spot_order(row: SpotOrder, pair: str) -> OrderState:
  """An order on a pair. One without a price, placed elsewhere, has 0.

  Gate counts a market buy in the quote currency, so its size is what it filled.

  Raises:
    MissingData: Gate leaves out a field.
  """
  market = row.get('type') == 'market'
  side = present(row.get('side'), pair, 'side')
  if market and side == 'buy':
    amount = filled = present(row.get('filled_amount'), pair, 'filled_amount')
  else:
    amount = present(row.get('amount'), pair, 'amount')
    filled = amount - present(row.get('left'), pair, 'left')
  sign = 1 if side == 'buy' else -1
  return OrderState(
    id=present(row.get('id'), pair, 'id'),
    price=row.get('price', ZERO)
    if market
    else present(row.get('price'), pair, 'price'),
    qty=sign * amount,
    filled_qty=sign * filled,
    active=present(row.get('status'), pair, 'status') == 'open',
    details=row,
  )


def perp_order(row: FuturesOrder, contract: str, size: Decimal) -> OrderState:
  """An order on a contract. A market order, placed elsewhere, has a price of 0.

  Gate does not say whether `left` has the sign of `size`.

  Raises:
    MissingData: Gate leaves out a field.
  """
  total = present(row.get('size'), contract, 'size')
  left = present(row.get('left'), contract, 'left')
  return OrderState(
    id=str(present(row.get('id'), contract, 'id')),
    price=present(row.get('price'), contract, 'price'),
    qty=total * size,
    filled_qty=(abs(total) - abs(left)).copy_sign(total) * size,
    active=present(row.get('status'), contract, 'status') == 'open',
    details=row,
  )


@dataclass(frozen=True, kw_only=True)
class Fill:
  """One of the account's fills, in Gate's sizes."""

  market_id: str
  time: datetime
  trade: Trade

  @property
  def key(self) -> tuple[str, str | None, str | None]:
    """What tells it from the others. An order that matches the account's own has the
    other side of the same trade."""
    return self.market_id, self.trade.id, self.trade.order_id

  def scaled(self, size: Decimal) -> Trade:
    """The fill in base units.

    Args:
      size: Base units per unit of Gate's sizes.
    """
    return replace(self.trade, qty=self.trade.qty * size)

  def exchange_trade(self, size: Decimal) -> ExchangeTrade:
    """The fill in base units, with its market."""
    return ExchangeTrade(**vars(self.scaled(size)), market_id=self.market_id)


def client_order_id(row: SpotTrade | SpotEvent | PerpEvent | MyFuturesTradeTimeRange):
  """The client order ID of a fill. Other texts say where the order came from."""
  if (text := row.get('text')) is not None and text.startswith('t-'):
    return text


def spot_fee(row: SpotTrade | SpotEvent) -> Trade.Fee | None:
  """What a fill on a pair paid: in its currency, or else in GT or in points.

  `None` when Gate does not name the currency.
  """
  charges: list[tuple[Decimal | None, str | None]] = [
    (row.get('fee'), row.get('fee_currency')),
    (row.get('gt_fee'), 'GT'),
    (row.get('point_fee'), 'POINT'),
  ]
  amount, asset = next((charge for charge in charges if charge[0]), charges[0])
  if amount is not None and asset:
    return Trade.Fee(amount=amount, asset=asset)


def spot_fill(row: SpotTrade | SpotEvent) -> Fill:
  """A fill on a pair, from the history or the stream.

  Raises:
    MissingData: Gate leaves out a field.
  """
  pair = present(row.get('currency_pair'), 'a spot fill', 'currency_pair')
  amount = present(row.get('amount'), pair, 'amount')
  time = present(row.get('create_time_ms'), pair, 'create_time_ms')
  return Fill(
    market_id=pair,
    time=time,
    trade=Trade(
      id=str(present(row.get('id'), pair, 'id')),
      order_id=row.get('order_id'),
      client_order_id=client_order_id(row),
      price=present(row.get('price'), pair, 'price'),
      qty=amount if present(row.get('side'), pair, 'side') == 'buy' else -amount,
      time=time,
      maker=present(row.get('role'), pair, 'role') == 'maker',
      fee=spot_fee(row),
      details=row,
    ),
  )


def perp_fill(
  row: MyFuturesTradeTimeRange | PerpEvent, *, id: str | None, time: datetime | None
) -> Fill:
  """A fill on a contract, in contracts. `point_fee`, in points, is only in `details`.

  Args:
    id: Its ID, which the history and the stream name differently.
    time: Its time, likewise.

  Raises:
    MissingData: Gate leaves out a field.
  """
  contract = present(row.get('contract'), 'a perpetual fill', 'contract')
  fee, time = row.get('fee'), present(time, contract, 'create_time')
  return Fill(
    market_id=contract,
    time=time,
    trade=Trade(
      id=present(id, contract, 'id'),
      order_id=row.get('order_id'),
      client_order_id=client_order_id(row),
      price=present(row.get('price'), contract, 'price'),
      qty=present(row.get('size'), contract, 'size'),
      time=time,
      maker=present(row.get('role'), contract, 'role') == 'maker',
      fee=None if fee is None else Trade.Fee(amount=fee, asset='USDT'),
      details=row,
    ),
  )
