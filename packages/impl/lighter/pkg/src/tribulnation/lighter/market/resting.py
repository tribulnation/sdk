"""What resting orders leave of the account's cross margin, for `margin()`.

Lighter counts resting orders only when it checks a new one, and reports the sum nowhere:
https://docs.lighter.xyz/trading/order-types-and-matching#order-margin
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from typed_lighter.api.account.get import DetailedAccount
from typed_lighter.api.markets.order_book_details import PerpsOrderBookDetail
from typed_lighter.schemas import AccountPosition, Order
from tribulnation.sdk.core import MissingData, NotSupported
from tribulnation.sdk.market import RemainingPositionLimit

from ..core import USDC, Shared, percent
from . import stats
from .account import (
  FRACTION_UNITS,
  balance_of,
  cross_free,
  margin_mode,
  open_orders,
  perp_position,
  position_of,
)

ZERO = Decimal(0)


@dataclass(frozen=True, slots=True, kw_only=True)
class Sides:
  """The margin that a market's resting orders use, in USDC. Lighter counts each side apart."""

  buys: Decimal = ZERO
  sells: Decimal = ZERO


@dataclass(frozen=True, slots=True, kw_only=True)
class MarginRoom:
  """What the account's resting orders leave for a new one on a market, in USDC."""

  room: Decimal
  """Free cross margin, less what spot orders lock and the other markets' orders use."""
  used: Sides
  """What the market's own orders use."""

  @property
  def free(self) -> Decimal:
    """What the side with more room has: `limits` holds the other one back."""
    return max(self.room - min(self.used.buys, self.used.sells), ZERO)

  def limits(
    self, limits: RemainingPositionLimit, *, leverage: Decimal
  ) -> RemainingPositionLimit:
    """`limits` less what each side's orders use, times the leverage, and on the side that
    uses more margin no more than what it has left opens."""
    buys, sells = self.used.buys, self.used.sells
    long = None if limits.long is None else limits.long - buys * leverage
    short = None if limits.short is None else limits.short - sells * leverage
    if buys > sells:
      left = (self.room - buys) * leverage
      long = left if long is None else min(long, left)
    elif sells > buys:
      left = (self.room - sells) * leverage
      short = left if short is None else min(short, left)
    return RemainingPositionLimit(
      long=None if long is None else max(long, ZERO),
      short=None if short is None else max(short, ZERO),
    )


async def margin_room(
  shared: Shared, market_id: int, acct: DetailedAccount, *, ttl: timedelta | None
) -> MarginRoom:
  """What the account's resting orders leave for a new one on a market, within a `margin()`.

  Args:
    shared: The client's shared state.
    market_id: The market of the new order.
    acct: The account, read after the orders: a fill in between then counts twice, never
      not at all.
    ttl: The snapshot's, so that the orders are those it read first.

  Raises:
    NotSupported: The orders cannot be read or one is for a binary option, or those of other
      markets or on the side that closes the position use more than is free, so Lighter may
      refuse an order that closes.
    MissingData: The answers lack an order, or the leverage or mark price of its market.
  """
  used: dict[int, Sides] = {}
  if open_orders(acct) > 0:
    for market, rows in (
      await orders_by_market(shared, market_id, acct, ttl=ttl)
    ).items():
      if (detail := shared.perps.get(market)) is not None:
        row = await stats.perp_row(shared, market, ttl=ttl)
        used[market] = market_margin(acct, detail, rows, mark=row['mark_price'])
      elif market not in shared.spots:
        raise NotSupported(
          f'No Lighter margin snapshot of market {market_id}: an open order is for market '
          f'{market}, neither a perpetual nor a spot pair (a binary option)'
        )
  own = used.pop(market_id, Sides())
  usdc = balance_of(acct, USDC)
  locked = usdc['locked_balance'] if usdc is not None else ZERO
  others = sum((max(s.buys, s.sells) for s in used.values()), ZERO)
  room = cross_free(acct) - locked - others
  size = perp_position(acct, market_id).size
  closing = own.sells if size > 0 else own.buys if size < 0 else ZERO
  if room < closing:
    raise NotSupported(
      f'No Lighter margin snapshot of market {market_id}: open orders use more margin than '
      'is free'
    )
  return MarginRoom(room=room, used=own)


async def orders_by_market(
  shared: Shared, market_id: int, acct: DetailedAccount, *, ttl: timedelta | None
) -> dict[int, list[Order]]:
  """Every order that the account counts, per market.

  Raises:
    NotSupported: The client has neither an API key nor an auth token to read them.
    MissingData: The answer has another page, or lists fewer, e.g. as one was placed since.
  """
  if shared.client.account_index is None:
    raise NotSupported(
      f'No Lighter margin snapshot of market {market_id}: reading what open orders use '
      'needs an API key or an auth token'
    )
  answer = await shared.resting_orders(ttl=ttl)
  if answer.get('next_cursor') or len(answer['orders']) < open_orders(acct):
    raise MissingData(
      'Lighter did not list every open order of the account: one may be new',
      market_id=str(market_id),
      field='orders',
    )
  markets: dict[int, list[Order]] = {}
  for order in answer['orders']:
    markets.setdefault(order['market_index'], []).append(order)
  return markets


def market_margin(
  acct: DetailedAccount,
  detail: PerpsOrderBookDetail,
  orders: Sequence[Order],
  *,
  mark: Decimal,
) -> Sides:
  """The margin that a market's resting orders use per side. The side against a cross
  position closes it first, with the margin that the position already has.

  Raises:
    MissingData: The account lacks the market's leverage.
  """
  market_id = detail['market_id']
  p = position_of(acct, market_id)
  if p is None or p['initial_margin_fraction'] <= 0:
    raise MissingData(
      'Lighter reports no leverage for a market with open orders',
      market_id=str(market_id),
      field='initial_margin_fraction',
    )
  fraction = max(
    percent(p['initial_margin_fraction']),
    Decimal(detail['min_initial_margin_fraction']) / FRACTION_UNITS,
  )
  cross = margin_mode(acct, market_id, detail) == 'cross'

  def side(*, is_ask: bool) -> Decimal:
    """One side's margin."""
    rows = [o for o in orders if o['is_ask'] == is_ask]
    closes = p['position'] if cross and (p['sign'] > 0) == is_ask else ZERO
    closing = min(sum((order_size(o, p) for o in rows), ZERO), closes)
    opening = sum(
      (order_margin(o, p, mark=mark, fraction=fraction) for o in rows), ZERO
    )
    return opening - closing * mark * fraction

  return Sides(buys=side(is_ask=False), sells=side(is_ask=True))


def order_size(o: Order, p: AccountPosition) -> Decimal:
  """An order's size as placed, whatever has filled: Lighter does not say which it counts,
  nor whether a modify that raises the size changes it. A stop or take-profit of size 0 is
  for the whole position."""
  return max(o['initial_base_amount'], o['remaining_base_amount']) or p['position']


def order_margin(
  o: Order, p: AccountPosition, *, mark: Decimal, fraction: Decimal
) -> Decimal:
  """What an order uses at the higher of its price and the mark. One on the book also uses
  what it loses if it fills beyond the mark, as in `LeveragedMargin.cost`; Lighter's formula
  has no such part, so it is left out where the price is only the worst accepted one."""
  price = o['price']
  beyond = mark - price if o['is_ask'] else price - mark
  on_book = o['type'] == 'limit' and o['status'] != 'pending'
  loss = max(beyond, ZERO) if on_book else ZERO
  return order_size(o, p) * (max(price, mark) * fraction + loss)
