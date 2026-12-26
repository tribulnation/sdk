"""The indicative book, made from the venue's quotes (ADR 0089).

Variational has no order book: one liquidity provider quotes a price for a whole order.
Its public statistics have a bid and an ask for orders of 1,000, 100,000 and sometimes
1,000,000 USDC. Each is the average price of the whole order, so a level holds what a
size adds to the one before it, at the price that makes the average right. Buying
100,000 USDC in the book then costs what the venue quoted for it, or slightly more.
"""

from datetime import datetime, timedelta, timezone
from decimal import ROUND_CEILING, Context, Decimal

from typing_extensions import Literal, Sequence
from typed_variational.schemas import Quotes
from tribulnation.sdk.core import MissingData
from tribulnation.sdk.market import Book

from ..core import Listing

MAX_QUOTE_AGE = timedelta(minutes=3)
"""Older quotes are refused. The venue renews them about every 75 seconds, and says they
can be up to 10 minutes old."""

trim = Context(prec=18).plus
"""Round to 18 digits, which drops what divisions leave in the last ones."""
trim_up = Context(prec=18, rounding=ROUND_CEILING).plus
"""`trim`, never down: a level must hold all of the size it was quoted for."""


def levels(
  sizes: Sequence[tuple[Decimal, Decimal]], *, sign: Literal[1, -1]
) -> list[Book.Entry]:
  """One side's levels, best first. They stop at a size without a usable price: one that
  is not positive, or so far off that the order would trade no more than the size before.

  Args:
    sizes: Each size in USDC with its average price, smallest first.
    sign: `1` for asks, `-1` for bids.
  """
  levels: list[Book.Entry] = []
  value = qty = Decimal(0)
  for total, average in sizes:
    if average <= 0 or total / average <= qty:
      break
    price = trim((total - value) / (total / average - qty))
    added = (total - value) / price
    # No worse than the level before: more of that one, whose price stays.
    if levels and sign * (price - levels[-1].price) <= 0:
      added = (total - value) / levels[-1].price
      levels[-1].qty = trim_up(levels[-1].qty + added)
    else:
      levels.append(Book.Entry(price, trim_up(added)))
    value, qty = total, qty + added
  return levels


def book_of(quotes: Quotes) -> Book:
  """The book of one market's quotes, whatever their age. The quote for the smallest order
  is left out, since it comes without its size."""
  sizes = [
    (Decimal(size), quote)
    for size, quote in (
      (1_000, quotes.get('size_1k')),
      (100_000, quotes.get('size_100k')),
      (1_000_000, quotes.get('size_1m')),
    )
    if quote is not None
  ]
  return Book(
    asks=levels([(size, quote['ask']) for size, quote in sizes], sign=1),
    bids=levels([(size, quote['bid']) for size, quote in sizes], sign=-1),
    time=quotes['updated_at'],
  )


def is_fresh(quotes: Quotes) -> bool:
  """Whether the quotes are recent enough to use."""
  return datetime.now(timezone.utc) - quotes['updated_at'] <= MAX_QUOTE_AGE


def depth(row: Listing) -> Book:
  """The book of one market now.

  Raises:
    MissingData: The market has no quotes, or they are too old.
  """
  symbol, quotes = row['ticker'], row.get('quotes')
  book = Book() if quotes is None else book_of(quotes)
  if quotes is None or not (book.asks or book.bids):
    problem = f'Variational has no quotes for {symbol} now: its market may be closed'
  elif not is_fresh(quotes):
    problem = (
      f'Variational last quoted {symbol} at {quotes["updated_at"]:%Y-%m-%d %H:%M:%S} UTC, '
      'too long ago to use'
    )
  else:
    return book
  raise MissingData(problem, market_id=symbol, field='depth')
