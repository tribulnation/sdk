"""`Margin`: what an account can order on a market, sized locally from one snapshot."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_DOWN, ROUND_UP, Decimal, localcontext
from typing_extensions import Literal

from .collateral import Hold
from .position import RemainingPositionLimit

ZERO = Decimal(0)


@dataclass(frozen=True, slots=True, kw_only=True)
class Funds:
  """A collateral as a snapshot saw it: `Collateral`, immutable and with its ID."""

  collateral_id: str
  """What `TradingMarkets.collateral` resolves."""
  equity: Decimal
  """Total value, in the collateral's own units."""
  free_collateral: Decimal
  """What new orders can still use, in the collateral's own units."""


@dataclass(frozen=True, kw_only=True)
class Margin(ABC):
  """What an account could order on a market when it was read.

  Its methods only compute: one snapshot sizes any number of orders without a request.
  Both take the position to size from, signed and in the market's base units, which may
  have changed since, e.g. after a fill. Prices, fills of other markets, transfers and new
  orders since `as_of` are not known: take a new snapshot for them. The venue has the last
  word on every order.
  """

  as_of: datetime
  """When the oldest request behind the snapshot was sent, by the local clock (a gateway's
  own, through a gateway), timezone-aware UTC. What a venue reuses for a time of its own
  does not count: a listing, or position limits that are slow to read."""

  @abstractmethod
  def available_qty(
    self, side: Literal['buy', 'sell'], price: Decimal, position: Decimal
  ) -> Decimal:
    """The most one order can buy or sell at `price`, in base units, never negative.

    Fees are not included, and neither is the market's quantity step. `hold` prices any
    quantity up to it that opens something within the free collateral.

    Args:
      side: `'buy'` or `'sell'`.
      price: Order price, in quote units per base unit.
      position: Your signed position in the market, in base units. If other orders of
        yours already rest to close part of it, and this one is against it too, leave that
        part out: they use it up. Keep in what an order closes that this one replaces.

    Raises:
      ValueError: `price` is not positive.
    """

  @abstractmethod
  def hold(self, qty: Decimal, price: Decimal, position: Decimal) -> Hold:
    """What an order of signed `qty` at `price` can take of the free collateral.

    The holds of orders placed together add up. An order that closes can hold more than is
    free: that is what other orders must leave, not a reason to refuse it.

    Args:
      qty: Signed order size in base units: positive buys, negative sells.
      price: Order price, in quote units per base unit.
      position: Your signed position in the market, in base units, as for `available_qty`.
    """


@dataclass(frozen=True, kw_only=True)
class CashMargin(Margin):
  """A spot market's: orders spend the balances of its two assets."""

  base: Funds
  """The base asset: what a sell spends."""
  quote: Funds
  """The quote asset: what a buy spends."""

  def available_qty(
    self, side: Literal['buy', 'sell'], price: Decimal, position: Decimal
  ) -> Decimal:
    """What the free quote buys, or what a sell can take of both the free base and
    `position` (nothing when that is negative)."""
    check_price(price)
    if side == 'buy':
      return divide(max(self.quote.free_collateral, ZERO), price)
    else:
      return max(min(self.base.free_collateral, position), ZERO)

  def hold(self, qty: Decimal, price: Decimal, position: Decimal) -> Hold:
    """`qty * price` of the quote for a buy, `|qty|` of the base for a sell."""
    if qty > 0:
      return Hold(collateral_id=self.quote.collateral_id, amount=qty * price)
    else:
      return Hold(collateral_id=self.base.collateral_id, amount=abs(qty))


@dataclass(frozen=True, kw_only=True)
class LeveragedMargin(Margin):
  """A margin or perpetual market's: orders open on borrowed money, backed by a pool."""

  funding: Funds
  """The pool that funds new orders, in its own units."""
  rate: Decimal
  """Units of `funding` per quote unit; 1 where they are the same."""
  leverage: Decimal
  """What the account opens at here, as `MarginMarket.leverage`."""
  counted_position: Decimal
  """The signed position that the venue counted in `funding` and `limits`, in base units. Not
  the caller's exposure: it only adjusts the figures for the position the caller gives."""
  limits: RemainingPositionLimit
  """How much more position the venue allows from `counted_position`, per direction, in quote
  units at `mark`. Can be older than `as_of`."""
  mark: Decimal
  """The price the venue margins and limits positions at, in quote units."""
  turns_around: bool
  """Whether one order may close a position and open the other side. If not, an order against
  a position only closes it."""
  maintenance_ratio: Decimal
  """Maintenance margin over equity of the bucket that backs the position, which need not be
  `funding`: liquidation at 1 or more, infinite without equity. For information only: no
  method applies it."""

  def available_qty(
    self, side: Literal['buy', 'sell'], price: Decimal, position: Decimal
  ) -> Decimal:
    """What closes `position`, plus what the free collateral and the limits let open.

    What opens costs what `hold` says. A `position` that differs from `counted_position` counts
    as if it had changed at `mark`: one that grew since has used margin and room, one that
    shrank gives nothing back until the next snapshot. Turning around counts the same way:
    what closing frees does not fund the other side, and what closing holds is taken off it.
    """
    check_price(price)
    sign = 1 if side == 'buy' else -1
    limit = self.limits.long if side == 'buy' else self.limits.short
    grown = max(abs(position) - abs(self.counted_position), ZERO)
    closing = max(-sign * position, ZERO)
    with localcontext() as ctx:
      ctx.rounding = ROUND_UP
      held = closing * self.closing_cost(sign, price)
    free = max(add(self.funding.free_collateral, -held), ZERO)
    opening = divide(free, self.cost(sign, price)) - grown
    if limit is not None:
      used = abs(position - self.counted_position)
      opening = min(opening, divide(limit, max(price, self.mark)) - used)
    if closing > 0 and not self.turns_around:
      return closing
    else:
      return add(closing, max(opening, ZERO))

  def hold(self, qty: Decimal, price: Decimal, position: Decimal) -> Hold:
    """What the order can take of the pool, in its units. A venue may hold less.

    A unit that opens holds `max(price, mark) / leverage`, since venues margin at one or the
    other, plus what it loses at once if it fills beyond the mark. One that closes holds the
    same less its margin at the mark, which the position has already: nothing at the mark.
    """
    opening = opening_qty(qty, position)
    with localcontext() as ctx:
      ctx.rounding = ROUND_UP
      closing = abs(qty) - opening
      return Hold(
        collateral_id=self.funding.collateral_id,
        amount=opening * self.cost(qty, price)
        + closing * self.closing_cost(qty, price),
      )

  def cost(self, side: Decimal | int, price: Decimal) -> Decimal:
    """What opening a unit at `price` takes of `funding`, in its units, never rounded down.

    Args:
      side: Positive to buy, negative to sell.
    """
    with localcontext() as ctx:
      ctx.rounding = ROUND_UP
      return (
        max(price, self.mark) / self.leverage + self.loss(side, price)
      ) * self.rate

  def closing_cost(self, side: Decimal | int, price: Decimal) -> Decimal:
    """What closing a unit at `price` can take of `funding`, in its units, never rounded down:
    `cost` less the margin at the mark.

    Args:
      side: Positive to buy, negative to sell.
    """
    with localcontext() as ctx:
      ctx.rounding = ROUND_UP
      above = max(price - self.mark, ZERO) / self.leverage
      return (above + self.loss(side, price)) * self.rate

  def loss(self, side: Decimal | int, price: Decimal) -> Decimal:
    """What a unit loses at once if it fills at `price`, beyond the mark, in quote units."""
    return max(price - self.mark if side > 0 else self.mark - price, ZERO)


def opening_qty(qty: Decimal, position: Decimal) -> Decimal:
  """What of a signed order exceeds closing a signed position, unsigned."""
  closing = abs(position) if position * qty < 0 else ZERO
  return max(abs(qty) - closing, ZERO)


def check_price(price: Decimal):
  """Refuse a price that sizes nothing.

  Raises:
    ValueError: `price` is not positive.
  """
  if price <= 0:
    raise ValueError(f'price must be positive, got {price}')


def divide(amount: Decimal, price: Decimal) -> Decimal:
  """`amount / price`, never rounded up."""
  with localcontext() as ctx:
    ctx.rounding = ROUND_DOWN
    return amount / price


def add(a: Decimal, b: Decimal) -> Decimal:
  """`a + b`, never rounded up."""
  with localcontext() as ctx:
    ctx.rounding = ROUND_DOWN
    return a + b
