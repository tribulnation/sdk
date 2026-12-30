"""`Depth`: an estimate of a market's order book, combining several of its feeds."""

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal


@dataclass(kw_only=True, frozen=True)
class Depth:
  """An estimate of what trading a size would cost now, and how old that answer is.

  Not an observed book: that is `Book`. The best levels come from the market's freshest
  feed as observed; deeper ones may come from an older feed, moved to meet the freshest
  best price, so their prices need not be on the tick size nor hold any order. Fees are
  not included.
  """

  @dataclass(frozen=True, slots=True)
  class Level:
    price: Decimal
    qty: Decimal
    """Quantity in the market's base units, as `Book.Entry.qty`. On a market trading a
    multiple of its asset (`kPEPE`), units of that multiple: nothing is converted."""

  bids: tuple[Level, ...]
  """Estimated bids, best first."""
  asks: tuple[Level, ...]
  """Estimated asks, best first."""
  as_of: datetime
  """When the oldest message behind the estimate was current, timezone-aware UTC: its
  exchange time or, from a feed that sends none, the local time it arrived."""

  @property
  def age(self) -> float:
    """Seconds since `as_of` by the local clock, growing as the estimate is held."""
    return (datetime.now(timezone.utc) - self.as_of).total_seconds()

  def buy_price(self, *, qty: Decimal) -> Decimal | None:
    """Average price to buy `qty` walking `asks`; None if they don't hold it all."""
    return fill_price(self.asks, qty)

  def sell_price(self, *, qty: Decimal) -> Decimal | None:
    """Average price to sell `qty` walking `bids`; None if they don't hold it all."""
    return fill_price(self.bids, qty)

  def scaled(self, multiplier: Decimal) -> 'Depth':
    """The estimate in units of `multiplier` base units each; itself if that is 1.

    E.g. 1000 converts a `kPEPE` estimate (1 contract = 1000 PEPE) to PEPE: prices are
    divided by `multiplier` and quantities multiplied by it, so every level's notional
    is preserved. `as_of` is kept; the estimate itself is not modified.

    Args:
      multiplier: Base units per new unit; must be positive.

    Raises:
      ValueError: If `multiplier` is not positive.
    """
    if multiplier <= 0:
      raise ValueError(f'multiplier must be positive, got {multiplier}')
    m = multiplier
    if m == 1:
      return self
    else:
      return Depth(
        bids=tuple(Depth.Level(e.price / m, e.qty * m) for e in self.bids),
        asks=tuple(Depth.Level(e.price / m, e.qty * m) for e in self.asks),
        as_of=self.as_of,
      )


def fill_price(levels: tuple[Depth.Level, ...], qty: Decimal) -> Decimal | None:
  """Average price of filling the whole of `qty`; None if `levels` don't hold it all.

  Raises:
    ValueError: `qty` is not positive.
  """
  if qty <= 0:
    raise ValueError(f'qty must be positive, got {qty}')
  left, cost = qty, Decimal(0)
  for level in levels:
    if level.qty >= left:
      return (cost + left * level.price) / qty
    left -= level.qty
    cost += level.qty * level.price
