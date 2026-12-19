"""Placing and reading this market's orders."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

from tribulnation.sdk.market import Order, OrderResponse, OrderState
from tribulnation.sdk.market._confirm import wait_final

from .mixin import MarketMixin
from .parse import order_request, parse_order

FIRST_POLL = timedelta(milliseconds=100)
MAX_POLL = timedelta(seconds=1)
"""`confirm`'s poll timing: a read can take two requests (live, then history); Bybit
allows tens a second per account on each, so this stays far below the limit."""


async def open_orders(self: MarketMixin) -> list[OrderState]:
  """Fetch every resting order on this market, one cursor page at a time."""
  out: list[OrderState] = []
  cursor: str | None = None
  while True:
    page = await self.call_bybit(
      lambda: self.client.trade.open_orders(
        self.category, symbol=self.symbol, cursor=cursor, validate=self.validate
      )
    )
    out.extend(parse_order(o) for o in page['list'])
    cursor = page.get('nextPageCursor')
    if not cursor:
      break
  return out


async def query_order(self: MarketMixin, id: str) -> OrderState | None:
  """Read one order by `orderId`, active or finished; `None` while Bybit shows none.

  `/v5/order/realtime` answers live orders at once; a finished order may be gone
  from it, so `/v5/order/history` is read next. History lags placement slightly
  and keeps unfilled cancelled orders for 24 hours, so an order neither shows yet
  reads as `None`, which confirmation treats as not final.
  """
  live = await self.call_bybit(
    lambda: self.client.trade.open_orders(
      self.category, symbol=self.symbol, order_id=id, validate=self.validate
    )
  )
  if rows := [o for o in live['list'] if o['orderId'] == id]:
    return parse_order(rows[0])
  history = await self.call_bybit(
    lambda: self.client.trade.order_history(
      self.category, symbol=self.symbol, order_id=id, validate=self.validate
    )
  )
  if rows := [o for o in history['list'] if o['orderId'] == id]:
    return parse_order(rows[0])
  return None


async def place_order(
  self: MarketMixin, order: Order, *, confirm: timedelta | None = None
) -> OrderResponse:
  """Send one order; the reply only acknowledges it, so `filled_qty` stays unset.

  `confirm` as in `Market.place_order`: the order is final once `query_order` reads
  it inactive.

  A `MARKET` order reads the symbol's tick size (from the cached catalogue) to
  round its protective limit price.
  """
  tick_size: Decimal | None = None
  if order['type'] == 'MARKET':
    tick_size = await self.tick_size()
  request = order_request(self.category, self.symbol, order, tick_size=tick_size)
  response = await self.call_bybit(
    lambda: self.client.trade.create_order(request, validate=self.validate)
  )
  placed = OrderResponse(id=response['orderId'], details=response)
  if confirm is None:
    return placed

  async def read() -> Decimal | None:
    state = await query_order(self, placed.id)
    return abs(state.filled_qty) if state is not None and not state.active else None

  fill = await wait_final(placed.id, read, confirm, first=FIRST_POLL, cap=MAX_POLL)
  return replace(placed, filled_qty=fill)
