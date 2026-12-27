"""Gate's market data as SDK types, in base units. No I/O."""

from datetime import datetime, timedelta
from decimal import Decimal

from typing_extensions import Iterable
from typed_gate.futures.candlesticks import FuturesCandlestick
from typed_gate.futures.schemas import Contract
from typed_gate.futures.tickers import FuturesTicker
from typed_gate.spot.tickers import Ticker as SpotTicker
from tribulnation.sdk.market import Book, Candle, NextFunding, PerpStats, Ticker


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
