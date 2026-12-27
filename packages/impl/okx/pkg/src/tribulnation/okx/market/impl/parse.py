"""OKX's market data, orders and fills as SDK types, in base units. No I/O."""

from datetime import datetime, timedelta
from decimal import Decimal

from typing_extensions import Iterable, Literal
from typed_okx.account.schemas import AccountBill
from typed_okx.schemas import Candle as CandleRow
from typed_okx.schemas import FundingRate as FundingRow
from typed_okx.schemas import Ticker as TickerRow
from typed_okx.streams.trade.orders import OrderUpdate
from typed_okx.trade.schemas import Fill
from typed_okx.trade.schemas import Order as OrderRow
from tribulnation.sdk.core import ApiError
from tribulnation.sdk.market import (
  Book,
  Candle,
  ExchangeTrade,
  NextFunding,
  OrderState,
  Ticker,
  Trade,
)

from tribulnation.okx.core import number, present, signed
from .instruments import Instrument, scaled

ZERO = Decimal(0)
ACTIVE = frozenset({'live', 'partially_filled'})
"""The states of an order that can still fill."""


def book(
  *,
  bids: Iterable[tuple[Decimal, Decimal, object, int]],
  asks: Iterable[tuple[Decimal, Decimal, object, int]],
  time: datetime,
  size: Decimal,
) -> Book:
  """A book, or the levels that change in one.

  Args:
    size: Base units per unit of OKX's sizes.
  """
  return Book(
    bids=[Book.Entry(price, qty * size) for price, qty, _, _ in bids],
    asks=[Book.Entry(price, qty * size) for price, qty, _, _ in asks],
    time=time,
  )


def ticker(row: TickerRow, instrument: Instrument) -> Ticker:
  """A ticker. A side without a price has no size either.

  OKX has no quote volume of contracts, and its `volCcy24h` is wrong for some.
  """
  size = instrument.size
  bid, ask = number(row['bidPx']), number(row['askPx'])
  return Ticker(
    last=number(row['last']),
    bid=bid,
    ask=ask,
    bid_qty=None if bid is None else scaled(row['bidSz'], size),
    ask_qty=None if ask is None else scaled(row['askSz'], size),
    base_volume_24h=scaled(row['vol24h'], size),
    quote_volume_24h=number(row['volCcy24h']) if instrument.kind == 'spot' else None,
  )


def candle(row: CandleRow, size: Decimal) -> Candle:
  """A candle, its volume from contracts."""
  time, open, high, low, close, volume, _, quote_volume, _ = row
  return Candle(
    time=time,
    open=open,
    high=high,
    low=low,
    close=close,
    volume=volume * size,
    quote_volume=quote_volume,
  )


def funding_interval(row: FundingRow) -> timedelta | None:
  """The time between the next settlement and the one after it."""
  if row['fundingTime'] != '' and row['nextFundingTime'] != '':
    return row['nextFundingTime'] - row['fundingTime']


def next_funding(row: FundingRow) -> NextFunding:
  """The settlement at `fundingTime`: OKX's `nextFundingTime` is the one after it.

  Raises:
    MissingData: OKX sends no rate or no times.
  """
  id = row['instId']
  time = present(row['fundingTime'], id, 'fundingTime')
  return NextFunding(
    rate=present(row['fundingRate'], id, 'fundingRate'),
    time=time,
    interval=present(row['nextFundingTime'], id, 'nextFundingTime') - time,
    premium=number(row['premium']),
  )


def funding_amount(row: AccountBill) -> Decimal:
  """What a funding bill paid, positive when received.

  Raises:
    ApiError: The sign disagrees with the bill's subtype: `173` pays, `174` receives.
    MissingData: OKX sends no amount.
  """
  amount = present(row['pnl'], row['instId'], 'pnl')
  subtype = row['subType']
  if (subtype == '173' and amount <= 0) or (subtype == '174' and amount >= 0):
    return amount
  raise ApiError(
    f'OKX funding bill of {row["instId"]} has an amount whose sign does not match its '
    f'subtype {subtype}'
  )


def order_state(row: OrderRow, size: Decimal) -> OrderState:
  """An order. A market order placed elsewhere has no price, given as 0.

  The size of a market order counted in the quote currency is what it filled.
  """
  filled = row['accFillSz']
  qty = filled if row['tgtCcy'] == 'quote_ccy' else row['sz']
  return OrderState(
    id=row['ordId'],
    price=ZERO if row['px'] == '' else row['px'],
    qty=signed(row['side'], qty * size),
    filled_qty=signed(row['side'], filled * size),
    active=row['state'] in ACTIVE,
    details=row,
  )


def fee(amount: Decimal | Literal[''], asset: str) -> Trade.Fee | None:
  """A fee as the SDK signs it, positive when paid. OKX's is negative."""
  if amount != '':
    return Trade.Fee(amount=-amount, asset=asset)


def trade(row: Fill, size: Decimal) -> Trade:
  """One of the account's fills."""
  return Trade(
    id=row['tradeId'],
    order_id=row['ordId'] or None,
    client_order_id=row['clOrdId'] or None,
    price=row['fillPx'],
    qty=signed(row['side'], row['fillSz'] * size),
    time=row['fillTime'],
    maker=row['execType'] == 'M',
    fee=fee(row['fee'], row['feeCcy']),
    details=row,
  )


def exchange_trade(row: Fill, size: Decimal) -> ExchangeTrade:
  """One of the account's fills, with its market."""
  return ExchangeTrade(**vars(trade(row, size)), market_id=row['instId'])


def is_fill(row: OrderUpdate) -> bool:
  """Whether an order event reports a fill, and not another change of the order."""
  return row['tradeId'] != '' and row['fillSz'] != '' and row['fillSz'] > 0


def event_trade(row: OrderUpdate, size: Decimal) -> Trade:
  """The fill of an order event, with its own fee and not the order's total.

  Raises:
    MissingData: OKX sends no price, size or time.
  """
  id = row['instId']
  return Trade(
    id=row['tradeId'],
    order_id=row['ordId'],
    client_order_id=row['clOrdId'] or None,
    price=present(row['fillPx'], id, 'fillPx'),
    qty=signed(row['side'], present(row['fillSz'], id, 'fillSz') * size),
    time=present(row['fillTime'], id, 'fillTime'),
    maker=row['execType'] == 'M',
    fee=fee(row['fillFee'], row['fillFeeCcy']),
    details=row,
  )
