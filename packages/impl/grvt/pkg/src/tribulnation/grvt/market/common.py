"""Shared base object, venue settings and the venue-row parsers the market objects share."""

from dataclasses import dataclass
from decimal import Decimal

from typing_extensions import AsyncContextManager, Iterable, Literal, TypedDict
from typed_grvt.schemas import (
  Candlestick,
  Fill,
  InstrumentDisplay,
  Kind,
  Order as GrvtOrder,
)
from tribulnation.sdk import SDK
from tribulnation.sdk.market import Candle, OrderState, Trade

from ..core import Shared, VenueId


class Settings(TypedDict, total=False):
  """GRVT order settings, under `settings['grvt']`."""

  time_in_force: Literal['IMMEDIATE_OR_CANCEL']
  """Send a `LIMIT` order immediate-or-cancel instead of good-till-time: it fills what
  it can at the limit price or better and the venue cancels the rest. One that found
  nothing ends `REJECTED`, reason `IOC_CANCEL` (mainnet, 2026-11-16). `POST_ONLY` and
  `MARKET` orders raise `ValueError` when it is set."""


ACTIVE_STATUSES = frozenset({'PENDING', 'OPEN'})
"""Statuses of an order still live: accepted but not yet processed, or resting."""

FINAL_STATUSES = frozenset({'FILLED', 'CANCELLED', 'REJECTED'})
"""Statuses proving an order done. An order with no `state`, or with status
`UNSPECIFIED`, is neither live nor proven done: confirmation keeps polling it."""


@dataclass(frozen=True, kw_only=True)
class Public(SDK):
  """Share one resource owner across venue, exchange and market objects."""

  shared: Shared

  @property
  def venue_id(self) -> VenueId:
    """The deployment's venue ID: `'grvt'`, or `'grvt_testnet'`."""
    return self.shared.venue_id

  @property
  def account_id(self) -> str:
    """Root SDK account key this object was opened under, else `venue_id`."""
    return self.shared.account_id or self.shared.venue_id

  def resources(self) -> Iterable[AsyncContextManager[object]]:
    """Enter the shared owner through the SDK lifecycle."""
    yield self.shared


def scope(instrument: InstrumentDisplay) -> tuple[list[Kind], list[str], list[str]]:
  """The kind, base and quote filters naming one instrument: GRVT filters orders,
  fills and positions by them, never by name. It lists one instrument per kind, base
  and quote, but a spot instrument can share its base and quote with a perpetual
  (`GRVT_USDT_SpotSwap`, `GRVT_USDT_Perp`), so the kind is part of the filter."""
  return [instrument['kind']], [instrument['base']], [instrument['quote']]


def parse_order(o: GrvtOrder) -> OrderState:
  """A single-leg order's state; the SDK id is its client order id, sells are negative.

  A market order carries no limit price, so its `price` is `0`.
  """
  leg = o['legs'][0]
  sign = 1 if leg['is_buying_asset'] else -1
  state = o.get('state')
  traded = (state['traded_size'] if state is not None else None) or [Decimal(0)]
  return OrderState(
    id=o['metadata']['client_order_id'],
    price=leg.get('limit_price', Decimal(0)),
    qty=sign * leg['size'],
    filled_qty=sign * traded[0],
    active=state is not None and state['status'] in ACTIVE_STATUSES,
    details=o,
  )


def parse_fill(f: Fill) -> Trade:
  """The account's fill, signed by side.

  The fee is in `fee_currency`: the quote on a perpetual; on spot, the base on a buy
  and the quote on a sell (GRVT's exchange contract, `_executeSpotOrder`).

  `order_id` and `client_order_id` are both the order's client order id, the SDK order
  id. The fee is the venue's `fee` in `fee_currency` (negative for a maker rebate); a
  builder fee is a separate `builder_fee`, not added.
  """
  client_order_id = f['client_order_id'] or None
  return Trade(
    id=f['trade_id'],
    order_id=client_order_id,
    client_order_id=client_order_id,
    price=f['price'],
    qty=f['size'] if f['is_buyer'] else -f['size'],
    time=f['event_time'],
    maker=not f['is_taker'],
    fee=Trade.Fee(amount=f['fee'], asset=f['fee_currency']),
    details=f,
  )


def parse_candle(c: Candlestick) -> Candle:
  """A trade candle, with base and quote volumes and the trade count."""
  return Candle(
    time=c['open_time'],
    open=c['open'],
    high=c['high'],
    low=c['low'],
    close=c['close'],
    volume=c['volume_b'],
    quote_volume=c['volume_q'],
    trades=c['trades'],
  )
