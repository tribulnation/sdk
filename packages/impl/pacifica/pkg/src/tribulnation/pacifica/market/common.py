"""Shared base object and the venue-row parsers the market objects share."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from typing_extensions import AsyncContextManager, Iterable
from typed_pacifica.account.positions import Position as PositionRow
from typed_pacifica.account.trade_history import AccountTrade as TradeRow
from typed_pacifica.schemas import MarketPrices, OrderSide, TradeSide
from typed_pacifica.streams.account_trades import AccountTrade as StreamTrade
from tribulnation.sdk import SDK
from tribulnation.sdk.market import NextFunding, PerpPosition, Trade

from ..core import COLLATERAL, FUNDING_INTERVAL, Shared, VenueId


@dataclass(frozen=True, kw_only=True)
class Public(SDK):
  """Share one resource owner across venue, exchange and market objects."""

  shared: Shared

  @property
  def venue_id(self) -> VenueId:
    """The deployment's venue ID: `'pacifica'`, or `'pacifica_testnet'`."""
    return self.shared.venue_id

  @property
  def account_id(self) -> str:
    """Root SDK account key this object was opened under, else `venue_id`."""
    return self.shared.account_id or self.shared.venue_id

  def resources(self) -> Iterable[AsyncContextManager[object]]:
    """Enter the shared owner through the SDK lifecycle."""
    yield self.shared


def signed(amount: Decimal, side: OrderSide) -> Decimal:
  """An unsigned order or position amount, negative for `ask` (a sell or a short)."""
  return -amount if side == 'ask' else amount


def signed_fill(amount: Decimal, side: TradeSide) -> Decimal:
  """An unsigned fill amount, negative when it sold: opening a short or closing a long.
  Spot buys are `open_long` and spot sells `open_short`."""
  return -amount if side in ('open_short', 'close_long') else amount


def parse_trade(t: TradeRow, base: str | None) -> Trade:
  """A fill from the account's history, its fee negative for a rebate.

  `order_id` is `None` for a fill no order made, as in a settlement.

  Args:
    t: The fill.
    base: The base asset of a spot market, which its buys pay their fee in; `None` for a
      perpetual.
  """
  fee = Trade.Fee(amount=t['fee'], asset=COLLATERAL)
  if base is not None and t['spot_fee'] is not None:
    fee = Trade.Fee(amount=t['spot_fee'], asset=base)
  return Trade(
    id=str(t['history_id']),
    order_id=None if t['order_id'] is None else str(t['order_id']),
    client_order_id=t['client_order_id'],
    price=t['price'],
    qty=signed_fill(t['amount'], t['side']),
    time=t['created_at'],
    maker=t['event_type'] == 'fulfill_maker',
    fee=fee,
    details=t,
  )


def parse_stream_trade(t: StreamTrade, base: str | None) -> Trade:
  """A fill from the account's stream, as `parse_trade` reads one from its history.

  The stream sends the fee in USD only, so a spot buy's is divided by the price: within
  1e-8 SOL of what the history says (mainnet, 2026-12-25).
  """
  qty = signed_fill(t['a'], t['ts'])
  fee = Trade.Fee(amount=t['f'], asset=COLLATERAL)
  if base is not None and qty > 0:
    fee = Trade.Fee(amount=t['f'] / t['p'], asset=base)
  return Trade(
    id=str(t['h']),
    order_id=None if t['i'] is None else str(t['i']),
    client_order_id=t['I'],
    price=t['p'],
    qty=qty,
    time=t['t'],
    maker=t['te'] == 'fulfill_maker',
    fee=fee,
    details=t,
  )


def parse_position(p: PositionRow) -> PerpPosition:
  """An open position. The liquidation price is `None` where Pacifica names none, or a
  negative one: the account's margin covers any move."""
  price = p['liquidation_price']
  return PerpPosition(
    size=signed(p['amount'], p['side']),
    entry_price=p['entry_price'],
    liquidation_price=price if price is not None and price > 0 else None,
  )


def funding_time(time: datetime) -> datetime:
  """The first full hour after `time`, when funding is next settled."""
  return time.replace(minute=0, second=0, microsecond=0) + FUNDING_INTERVAL


def parse_next_funding(p: MarketPrices) -> NextFunding:
  """The estimate for the current hour, paid at its end."""
  return NextFunding(
    rate=p['next_funding'],
    time=funding_time(p['timestamp']),
    interval=FUNDING_INTERVAL,
  )
