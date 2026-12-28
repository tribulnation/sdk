"""Shared base object and the venue-row parsers the market objects share."""

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from typing_extensions import AsyncContextManager, Iterable, Literal
from typed_backpack.futures.mark_prices import MarkPrice
from typed_backpack.order.fills import OrderFill
from typed_backpack.position.list import FuturesPosition
from typed_backpack.schemas import Market, Side
from typed_backpack.streams.private.order_update import OrderUpdate
from tribulnation.sdk import SDK
from tribulnation.sdk.core import MissingData
from tribulnation.sdk.market import NextFunding, PerpPosition, Trade

from ..core import Shared


@dataclass(frozen=True, kw_only=True)
class Public(SDK):
  """Share one resource owner across venue, exchange and market objects."""

  shared: Shared

  @property
  def venue_id(self) -> Literal['backpack']:
    """Backpack's venue ID."""
    return 'backpack'

  @property
  def account_id(self) -> str:
    """Root SDK account key this object was opened under, else `venue_id`."""
    return self.shared.account_id or self.venue_id

  def resources(self) -> Iterable[AsyncContextManager[object]]:
    """Enter the shared owner through the SDK lifecycle."""
    yield self.shared


def signed(quantity: Decimal, side: Side) -> Decimal:
  """An unsigned quantity, negative for `Ask` (a sell)."""
  return -quantity if side == 'Ask' else quantity


def parse_fill(f: OrderFill) -> Trade:
  """A fill of the account's history."""
  trade_id = f.get('tradeId')
  return Trade(
    id=None if trade_id is None else str(trade_id),
    order_id=f['orderId'],
    client_order_id=f.get('clientId'),
    price=f['price'],
    qty=signed(f['quantity'], f['side']),
    time=f['timestamp'],
    maker=f['isMaker'],
    fee=Trade.Fee(amount=f['fee'], asset=f['feeSymbol']),
    details=f,
  )


def parse_fill_event(event: OrderUpdate) -> Trade:
  """The fill of an `orderFill` event.

  Raises:
    MissingData: The event lacks a field of its fill.
  """
  if (
    'L' not in event
    or 'l' not in event
    or 'N' not in event
    or 'n' not in event
    or 'm' not in event
  ):
    raise MissingData(
      'Backpack sent a fill without its price, quantity, fee or role',
      market_id=event['s'],
      field='L/l/N/n/m',
    )
  client_id = event.get('c')
  return Trade(
    id=None if event['t'] is None else str(event['t']),
    order_id=event['i'],
    client_order_id=None if client_id is None else str(client_id),
    price=event['L'],
    qty=signed(event['l'], event['S']),
    time=event['T'],
    maker=event['m'],
    fee=Trade.Fee(amount=event['n'], asset=event['N']),
    details=event,
  )


def parse_position(p: FuturesPosition) -> PerpPosition:
  """An open position. Backpack writes no liquidation price as 0."""
  return PerpPosition(
    size=p['netQuantity'],
    entry_price=p['entryPrice'],
    liquidation_price=p['estLiquidationPrice'] or None,
  )


def funding_interval(market: Market) -> timedelta | None:
  """The time between funding payments."""
  if (interval := market.get('fundingInterval')) is not None:
    return timedelta(milliseconds=interval)


def parse_next_funding(price: MarkPrice, market: Market) -> NextFunding:
  """The estimate for the running interval, paid at its end.

  Raises:
    MissingData: Backpack sent no rate, time or interval.
  """
  rate, time = price.get('fundingRate'), price.get('nextFundingTimestamp')
  interval = funding_interval(market)
  if rate is None or time is None or interval is None:
    raise MissingData(
      'Backpack sent no funding for the market',
      market_id=price['symbol'],
      field='fundingRate/nextFundingTimestamp/fundingInterval',
    )
  return NextFunding(rate=rate, time=time, interval=interval)
