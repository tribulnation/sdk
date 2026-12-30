"""Shared base object, venue settings and the venue-row parsers perp and spot share."""

from dataclasses import dataclass
from decimal import Decimal
import logging

from typing_extensions import (
  AsyncContextManager,
  Callable,
  Iterable,
  Literal,
  TypedDict,
)
from typed_lighter.schemas import (
  Candle as CandleRow,
  Order as OrderRow,
  Trade as TradeRow,
)
from tribulnation.sdk import SDK
from tribulnation.sdk.market import Candle, OrderState, Trade

from ..core import FEE_TICK, DepthSource, Shared


class Settings(TypedDict, total=False):
  """Lighter order and depth settings, under `settings['lighter']`."""

  reduce_only: bool
  """Only ever reduce the position. Defaults to false."""
  time_in_force: Literal['immediate-or-cancel']
  """Send a `LIMIT` order immediate-or-cancel instead of good-till-time: it fills what
  it can at the limit price or better and cancels the rest, with no expiry. `POST_ONLY`
  and `MARKET` orders raise `ValueError` when it is set."""
  replaces: str
  """Id of a resting order of the market to move to this order's price and size with one
  `L2ModifyOrder`, instead of placing a new order: one transaction where cancelling and
  placing again takes two. The order keeps its id, side, time-in-force and reduce-only
  flag, so `MARKET` orders, `time_in_force` and `reduce_only` raise `ValueError` beside
  it. Lighter doesn't document whether a partly filled order's new size counts from its
  original size or from what's left: modify unfilled orders only."""
  price_protection: bool
  """`False` skips Lighter's fat-finger check on a new perpetual order (`21733`, `order
  price flagged as an accidental price`), which refuses an ask below `max(mark, best bid)
  x 0.95` and a bid above `min(mark, best ask) x 1.05`, even when the book really trades
  there. The mark-price filter (`21734`) still applies. Unset or `True` keeps the venue's
  default for an order sent alone; an order batched with others (`sendTxBatch`) is never
  checked. Not with `replaces`: a modify takes no such field."""
  depth_source: DepthSource
  """Which channel `depth_stream`/`depth` read. Unset, `depth_stream(levels=1)` reads
  `'bbo'` and everything else `'order_book'`.

  - `'order_book'`: the full book, from the `order_book` snapshot and its 50 ms deltas.
  - `'bbo'`: the `ticker` channel, the best bid and ask with sizes, pushed on every
    order book nonce.

  The sources are different channels and need not agree tick-for-tick. REST `depth`
  has no top-of-book endpoint: `'bbo'` reads the same resting-order snapshot, trimmed
  to 1 level per side.
  """


log = logging.getLogger(__name__)

ACTIVE_STATUSES = frozenset({'in-progress', 'pending', 'open'})
"""Order statuses of an order still live on the book (or awaiting its trigger)."""


@dataclass(frozen=True, kw_only=True)
class Public(SDK):
  """Share one resource owner across venue, exchange and market objects."""

  shared: Shared

  @property
  def venue_id(self) -> Literal['lighter', 'lighter_testnet']:
    """The deployment's venue ID: `'lighter'`, or `'lighter_testnet'` on testnets."""
    return self.shared.venue_id

  @property
  def account_id(self) -> str:
    """Root SDK account key this object was opened under, else `venue_id`."""
    return self.shared.account_id or self.shared.venue_id

  def resources(self) -> Iterable[AsyncContextManager[object]]:
    """Enter the shared owner through the SDK lifecycle."""
    yield self.shared


def parse_order(o: OrderRow) -> OrderState:
  """An order's state; the SDK id is the `client_order_index`, sells are negative."""
  sign = -1 if o['is_ask'] else 1
  return OrderState(
    id=o['client_order_id'],
    price=o['price'],
    qty=o['initial_base_amount'] * sign,
    filled_qty=o['filled_base_amount'] * sign,
    active=o['status'] in ACTIVE_STATUSES,
    details=o,
  )


Side = Literal['ask', 'bid']
"""A side of a trade: `'ask'` sold, `'bid'` bought."""

Fee = Callable[[TradeRow, Side], Trade.Fee]
"""A market kind's fee rule: the fee of one side of a trade, in its asset."""


def sides(t: TradeRow, account: int) -> list[Side]:
  """The sides of a trade that `account` holds: both on a self-trade."""
  held: list[Side] = []
  if t['ask_account_id'] == account:
    held.append('ask')
  if t['bid_account_id'] == account:
    held.append('bid')
  return held


def role(t: TradeRow, side: Side) -> tuple[bool, Decimal]:
  """Whether `side` was the maker, and its fee rate."""
  maker = t['is_maker_ask'] == (side == 'ask')
  tick = t.get('maker_fee', 0) if maker else t.get('taker_fee', 0)
  return maker, tick * FEE_TICK


def parse_trades(t: TradeRow, account: int, fee: Fee) -> list[Trade]:
  """The account's fills in a trade: two on a self-trade.

  `time` is the trade's block timestamp, the venue's own sort key.

  A self-trade (`account` is both the ask and the bid: an order crossing the account's
  own resting order) is two fills that net to zero, a sell and a buy, each with its
  order, maker flag and fee. Their ids are the trade id suffixed with `:ask` and `:bid`,
  so both survive deduplication by id. Any other trade is one fill with the trade id.
  A row where the account is on neither side has no fill and logs a warning: it is not
  expected on the account's feeds, and a fill dropped silently is never accounted for.

  `order_id` is the client order index of the fill's side, the SDK order id; orders
  placed without one (in the app, or liquidations) carry index 0 and give `None`. The
  venue has no free field for a caller's client order id, so `client_order_id` stays
  `None`.
  """
  held = sides(t, account)
  if not held:
    log.warning(
      'Lighter trade %s on market %s has ask account %s and bid account %s, '
      'neither of them account %s: no fill reported',
      t['trade_id_str'],
      t['market_id'],
      t['ask_account_id'],
      t['bid_account_id'],
      account,
    )
  self_trade = len(held) == 2
  return [parse_side(t, side, fee, self_trade=self_trade) for side in held]


def parse_side(t: TradeRow, side: Side, fee: Fee, *, self_trade: bool) -> Trade:
  """One side of a trade as a fill: a sell for `'ask'`, a buy for `'bid'`.

  Args:
    t: The trade row.
    side: The account's side.
    fee: The market kind's fee rule.
    self_trade: The account holds both sides; the id gets the side as a suffix.
  """
  is_ask = side == 'ask'
  fill_id = f'{t["trade_id_str"]}:{side}' if self_trade else t['trade_id_str']
  client_index = t['ask_client_id_str'] if is_ask else t['bid_client_id_str']
  maker, _ = role(t, side)
  return Trade(
    id=fill_id,
    order_id=client_index if client_index != '0' else None,
    price=t['price'],
    qty=-t['size'] if is_ask else t['size'],
    time=t['timestamp'],
    maker=maker,
    fee=fee(t, side),
    details=t,
  )


def parse_candle(c: CandleRow) -> Candle:
  """A candle; the venue omits zero fields, and `i` is the last trade id, not a count."""
  return Candle(
    time=c['t'],
    open=Decimal(str(c.get('o', 0))),
    high=Decimal(str(c.get('h', 0))),
    low=Decimal(str(c.get('l', 0))),
    close=Decimal(str(c.get('c', 0))),
    volume=Decimal(str(c.get('v', 0))),
    quote_volume=Decimal(str(c.get('V', 0))),
  )
