"""`Depth`: an estimate of a market's order book, combining several of its feeds."""

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal


@dataclass(kw_only=True, frozen=True)
class Depth:
  """An estimate of what trading a size would cost now, and how old that answer is.

  Not an observed book: that is `Book`. The best levels come from the market's freshest
  feed as observed; deeper ones may come from older feeds, at their own prices or moved
  along with the best price, and then need not be on the tick size nor hold any order.
  Fees are not included.
  """

  @dataclass(frozen=True, slots=True)
  class Level:
    """One price level of an estimate, and the message it comes from."""

    price: Decimal
    qty: Decimal
    """Quantity in the market's base units, as `Book.Entry.qty`. On a market trading a
    multiple of its asset (`kPEPE`), units of that multiple: nothing is converted."""
    as_of: datetime
    """When the message that gave this level was current, timezone-aware UTC: its
    exchange time or, from a feed that sends none, the local time it arrived."""
    observed_price: Decimal
    """The price the venue sent: `price`, unless this level was moved. An order of yours
    resting there has this price."""

    def scaled(self, m: Decimal) -> 'Depth.Level':
      """Both prices divided by `m`, the quantity multiplied."""
      return Depth.Level(
        self.price / m, self.qty * m, self.as_of, self.observed_price / m
      )

  @dataclass(frozen=True, slots=True)
  class Quote:
    """The answer for one size: its price, and how old what it rests on is."""

    price: Decimal
    """Average price of the whole size."""
    as_of: datetime
    """`Level.as_of` of the oldest level the size uses."""

    @property
    def age(self) -> float:
      """Seconds since `as_of` by the local clock, growing as the quote is held."""
      return (datetime.now(timezone.utc) - self.as_of).total_seconds()

  bids: tuple[Level, ...]
  """Estimated bids, best first."""
  asks: tuple[Level, ...]
  """Estimated asks, best first."""

  def buy_quote(self, *, qty: Decimal) -> Quote | None:
    """What buying `qty` costs, walking `asks`; None if they don't hold it all."""
    return quote(self.asks, qty)

  def sell_quote(self, *, qty: Decimal) -> Quote | None:
    """What selling `qty` gives, walking `bids`; None if they don't hold it all."""
    return quote(self.bids, qty)

  def scaled(self, multiplier: Decimal) -> 'Depth':
    """The estimate in units of `multiplier` base units each; itself if that is 1.

    E.g. 1000 converts a `kPEPE` estimate (1 contract = 1000 PEPE) to PEPE: prices are
    divided by `multiplier` and quantities multiplied by it, so every level's notional
    is preserved. Every `as_of` is kept; the estimate itself is not modified.

    Args:
      multiplier: Base units per new unit; must be positive.

    Raises:
      ValueError: If `multiplier` is not positive.
    """
    if multiplier <= 0:
      raise ValueError(f'multiplier must be positive, got {multiplier}')
    if multiplier == 1:
      return self
    else:
      return Depth(
        bids=tuple(e.scaled(multiplier) for e in self.bids),
        asks=tuple(e.scaled(multiplier) for e in self.asks),
      )


def quote(levels: tuple[Depth.Level, ...], qty: Decimal) -> Depth.Quote | None:
  """Fill the whole of `qty` from `levels`; None if they don't hold it all.

  Raises:
    ValueError: `qty` is not positive.
  """
  if qty <= 0:
    raise ValueError(f'qty must be positive, got {qty}')
  left, cost = qty, Decimal(0)
  for i, level in enumerate(levels):
    if level.qty >= left:
      return Depth.Quote(
        price=(cost + left * level.price) / qty,
        as_of=min(e.as_of for e in levels[: i + 1]),
      )
    left -= level.qty
    cost += level.qty * level.price
