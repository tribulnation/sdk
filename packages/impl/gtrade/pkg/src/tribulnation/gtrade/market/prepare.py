"""Choosing what an order does, and preparing it so that it cannot fill worse than asked."""

from decimal import ROUND_CEILING, ROUND_DOWN, Decimal
from uuid import uuid4
import asyncio
import logging

from eth_abi.abi import decode
from eth_abi.exceptions import DecodingError
from typing_extensions import Literal, Sequence
from typed_gtrade.trading.orders.create import MarketOrderRequest
from typed_gtrade.trading.schemas import Order as VenueOrder, Position, PreparedOrder
from tribulnation.sdk.core import (
  ApiError,
  AuthError,
  BadRequest,
  Error,
  OrderRejected,
  RateLimited,
)

from ..core import COLLATERAL, COLLATERAL_INDEX, Shared, error_code
from ..sender import Placement, Sent
from .account import leverage
from .common import listed
from .lookup import latest_orders

log = logging.getLogger(__name__)

CLOSE_SLIPPAGE = Decimal(1)
"""The contracts' closing slippage, in percent, for a position that stores none."""
CLOSE_MARGIN = Decimal('0.1')
"""Percent left for the mark to move before the venue prices a close."""
SLIPPAGE_STEP = Decimal('0.001')
MAX_SLIPPAGE = Decimal('65.535')
"""The largest slippage the contracts can hold, in percent."""
DELEGATED = bytes.fromhex('737b84cd')
"""`delegatedTradingAction(address,bytes)`: a call the agent makes for the trader."""
MULTICALL = bytes.fromhex('ac9650d8')
"""`multicall(bytes[])`: a close with a slippage stores it on the trade first."""
WHOLE_CLOSE = bytes.fromhex('36ce736b')
"""`closeTradeMarket(uint32,uint64)`: it closes the whole trade, whatever its size."""
PARTIAL_CLOSE = bytes.fromhex('a7cac572')
"""`decreasePositionSize(uint32,uint120,uint24,uint64)`"""
CLOSE_ARGUMENTS = {
  WHOLE_CLOSE: ['uint32', 'uint64'],
  PARTIAL_CLOSE: ['uint32', 'uint120', 'uint24', 'uint64'],
}
"""The last one is the expected price."""


def random_client_order_id() -> str:
  """A fresh client order id: 32 hexadecimal digits."""
  return uuid4().hex


def on_grid(value: Decimal, decimals: int, name: str):
  """Check `value` has at most `decimals` decimals.

  Raises:
    ValueError: It has more.
  """
  if value % Decimal(1).scaleb(-decimals) != 0:
    raise ValueError(f'gTrade takes at most {decimals} decimals in {name}: {value}')


def slippage_to(price: Decimal, *, mark: Decimal, buys: bool) -> Decimal:
  """The slippage from `mark` to `price` in percent, rounded towards `mark`.

  Raises:
    OrderRejected: The mark is already worse than `price`.
  """
  distance = price / mark - 1 if buys else 1 - price / mark
  slippage = (distance * 100).quantize(SLIPPAGE_STEP, rounding=ROUND_DOWN)
  if slippage < SLIPPAGE_STEP:
    raise OrderRejected(f'gTrade would fill at about {mark}, not within {price}')
  return min(slippage, MAX_SLIPPAGE)


def closable(
  shared: Shared,
  symbol: str,
  positions: Sequence[Position],
  elsewhere: Sequence[VenueOrder],
  *,
  qty: Decimal,
) -> Position | None:
  """The largest position an order of `qty` closes; `None` when it opens one.

  Args:
    positions: The trader's positions on the market.
    elsewhere: The orders on it that positions may not show, and were not sent here.

  Raises:
    ApiError: The order would close a position twice, or could open a hedge.
  """
  side = 'long' if qty < 0 else 'short'
  opposite = [row for row in positions if row['side'] == side]
  closing = {
    sent.placement.closes: sent
    for sent in shared.sender.placed(symbol)
    if sent.placement is not None
  }
  free = [
    row
    for row in opposite
    if row['collateralSymbol'] == COLLATERAL and row['id'] not in closing
  ]
  closes = [row for row in elsewhere if row['reduceOnly']]
  opens = opening(shared, symbol, elsewhere, side=side)
  if opposite and closes:
    raise ApiError(
      f'gTrade {symbol}: {describe(closes[0])} may be closing the {side} position '
      'already. Nothing was sent'
    )
  elif free:
    return max(free, key=lambda row: row['size'])
  elif opposite and opposite[0]['id'] in closing:
    sent = closing[opposite[0]['id']]
    raise ApiError(
      f'gTrade {symbol}: {describe(sent.order, sent)} may still close the {side} '
      f'position {opposite[0]["id"]}. This order was not sent'
    )
  elif opposite:
    raise ApiError(
      f'gTrade {symbol}: the {side} position {opposite[0]["id"]} is in '
      f'{opposite[0]["collateralSymbol"]}, and this order would hedge it. Nothing was sent'
    )
  elif opens:
    raise ApiError(
      f'gTrade {symbol}: {opens[0]} may still open a {side} position, which '
      'this order would hedge. Nothing was sent'
    )


def opening(
  shared: Shared,
  symbol: str,
  elsewhere: Sequence[VenueOrder],
  *,
  side: Literal['long', 'short'],
) -> Sequence[str]:
  """The unresolved orders that open or grow a position on `side`, described for an error:
  those sent here, then the others."""
  ours = [
    describe(sent.order, sent)
    for sent in shared.sender.placed(symbol)
    if sent.placement is not None
    and sent.placement.closes is None
    and (sent.placement.qty > 0) == (side == 'long')
  ]
  others = [
    describe(row) for row in elsewhere if row['side'] == side and not row['reduceOnly']
  ]
  return [*ours, *others]


def describe(order: VenueOrder, sent: Sent | None = None) -> str:
  """An unresolved order for an error, with the way out when there is one; `sent` when
  this client placed it."""
  placement = None if sent is None else sent.placement
  if sent and placement and not (sent.accepted or sent.landed):
    return (
      f'{sent}, which is sent again by placing it with client_order_id '
      f'{placement.client_id}, for {placement.qty} at {placement.price},'
    )
  elif order['status'] == 'timed_out':
    return f'order {order["id"]}, which timed out and cancel_order ends,'
  elif order['status'] == 'filled':
    return f'order {order["id"]}, which has just filled,'
  else:
    return f'order {order["id"]}'


async def prepare_open(
  shared: Shared, placement: Placement, *, named: bool
) -> PreparedOrder:
  """Prepare an open whose slippage band ends at the order's price. When a client order id
  was asked for before, the same request is sent again: the venue then answers the order
  it prepared, instead of refusing another one under that id.

  Args:
    named: Whether the caller chose the client order id: another process may have used it.

  Raises:
    ValueError: The size has too many decimals, or the client order id is another order's,
      or the same one's at another leverage.
    LeverageNotSet: No leverage was set.
    OrderRejected: The market takes no new positions, the venue refused the order, or it
      was withdrawn before.
    BadRequest: The venue has another order under the client order id.
    AuthError: The agent may not place the order.
    RateLimited: Too many requests: nothing was prepared.
    ApiError: The venue has no price, or answered an error that has no code of its own;
      or the order under the client order id may have been sent by another process.
  """
  client_id, requested = placement.client_id, shared.sender.requested
  request = requested.get(client_id)
  fresh = request is None
  if request is None:
    if named:
      for row in await latest_orders(shared):
        if row['clientId'] == client_id:
          raise sent_elsewhere(row)
    request = requested[client_id] = await open_request(shared, placement)
  elif (
    request['market'],
    request['side'],
    request['size'],
    request['leverage'],
  ) != (
    placement.symbol,
    'long' if placement.qty > 0 else 'short',
    abs(placement.qty),
    placement.leverage,
  ):
    raise ValueError(
      f'The client_order_id {client_id} was first used for another order, or for this one '
      f'at leverage {request["leverage"]}'
    )
  try:
    prepared = await shared.call(lambda: shared.client.trading.orders.create(request))
  except (AuthError, BadRequest, RateLimited) as exc:
    if error_code(exc) in (None, 'IDEMPOTENCY_CONFLICT'):
      raise
    if fresh:
      # Nothing exists under the id: a retry asks anew, at the price and leverage of then.
      del requested[client_id]
    if isinstance(exc, BadRequest):
      raise OrderRejected(*exc.args) from exc
    raise
  order = prepared['order']
  if order['status'] != 'prepared' or order['txHash'] is not None:
    if order['id'] in shared.sender.withdrawn and order['txHash'] is None:
      raise OrderRejected(
        f'gTrade order {order["id"]} ({order["status"]}) was never sent: use a new '
        'client_order_id'
      )
    raise sent_elsewhere(order)
  await check_bound(
    shared, placement, order, expected=order['price'], tolerance=order['slippage']
  )
  return prepared


async def open_request(shared: Shared, placement: Placement) -> MarketOrderRequest:
  """What to ask the venue for: a band centred on the mark, which ends at the price.

  Raises:
    ValueError: The size has too many decimals.
    LeverageNotSet: No leverage was set.
    OrderRejected: The market takes no new positions, or the mark is worse than the price.
    ApiError: The venue has no price.
  """
  symbol, qty = placement.symbol, placement.qty
  market = await shared.market(symbol)
  on_grid(qty, market['sizePrecision'], 'sizes')
  multiplier = leverage(shared, symbol)
  if not listed(market):
    raise OrderRejected(f'gTrade {symbol} takes no new positions now')
  row = (await shared.prices(ttl=None)).get(symbol)
  if row is None:
    raise ApiError(f'gTrade has no price of {symbol} now. Nothing was sent')
  return {
    'market': symbol,
    'side': 'long' if qty > 0 else 'short',
    'type': 'market',
    'size': abs(qty),
    'price': row['mark'],
    'slippage': slippage_to(placement.price, mark=row['mark'], buys=qty > 0),
    'leverage': multiplier,
    'collateral': COLLATERAL,
    'clientId': placement.client_id,
  }


def sent_elsewhere(order: VenueOrder) -> ApiError:
  """The error for an order that has the client order id and was not signed here: signing
  it could place it twice."""
  return ApiError(
    f'gTrade order {order["id"]} ({order["status"]}) already has this client_order_id and '
    'was not signed by this process: it may have been sent. Look it up before placing '
    'another'
  )


async def prepare_close(
  shared: Shared, placement: Placement, position: Position
) -> PreparedOrder:
  """Prepare the close of a position, or of the part the order covers.

  The contracts may bound a close by the slippage stored on the position instead of the
  one sent, so the order's price has to leave room for the largest of them. The close of
  a position that may be growing is never of all of it.

  A whole close names its size too, rounded up to the market's decimals. Without one the
  venue takes the size it shows, which can have more decimals than it accepts. It cuts a
  larger size down to the position.

  Raises:
    ValueError: The size of a partial close has too many decimals.
    OrderRejected: The venue refused the close, or it could fill worse than the price.
    ApiError: The venue answered an error that has no code of its own.
  """
  symbol, qty = placement.symbol, abs(placement.qty)
  decimals = (await shared.market(symbol))['sizePrecision']
  step = Decimal(1).scaleb(-decimals)
  covering = position['size'].quantize(step, rounding=ROUND_CEILING)
  if placement.growing:
    whole, size = False, min(qty, covering - step)
    if size == 0:
      raise ApiError(f'gTrade {symbol}: the position is too small to close in part')
  elif qty > position['size'] - step:
    whole, size = True, covering.normalize()
  else:
    whole, size = False, qty
  on_grid(size, decimals, 'sizes')
  prices, stored = await asyncio.gather(
    shared.prices(ttl=None), stored_slippage(shared, position)
  )
  row = prices.get(symbol)
  slippage = None
  if row is not None:
    wanted = slippage_to(placement.price, mark=row['mark'], buys=placement.qty > 0)
    slippage = max(CLOSE_SLIPPAGE, wanted - CLOSE_MARGIN)
  try:
    prepared = await shared.call(
      lambda: shared.client.trading.positions.close(
        position['id'], size=size, slippage=slippage
      )
    )
  except BadRequest as exc:
    if error_code(exc) is None:
      raise
    raise OrderRejected(*exc.args) from exc
  order = prepared['order']
  tolerance = max(CLOSE_SLIPPAGE, stored, order['slippage'])
  expected = expected_price(prepared, WHOLE_CLOSE if whole else PARTIAL_CLOSE)
  await check_bound(shared, placement, order, expected=expected, tolerance=tolerance)
  return prepared


def expected_price(close: PreparedOrder, function: bytes) -> Decimal | None:
  """The price around which a close may fill, read from its transaction: the order has
  none. `None` when the transaction does not call `function`, the close asked for."""
  if close['transaction'] is None:
    return None
  data = bytes.fromhex(close['transaction']['data'].removeprefix('0x'))
  try:
    if data[:4] == DELEGATED:
      _, data = decode(['address', 'bytes'], data[4:])
    if data[:4] == MULTICALL:
      (calls,) = decode(['bytes[]'], data[4:])
      data = calls[-1]
    if data[:4] == function:
      return Decimal(decode(CLOSE_ARGUMENTS[function], data[4:])[-1]).scaleb(-10)
  except (DecodingError, IndexError):
    log.warning('gTrade order %s cannot be read', close['order']['id'], exc_info=True)


async def stored_slippage(shared: Shared, position: Position) -> Decimal:
  """The largest closing slippage stored on the trader's trades of the position's market
  and side, in percent: the backend does not name positions as the Trading API does."""
  trader = shared.require_address()
  rows = await shared.call(lambda: shared.client.backend.trades.by_trader(trader))
  stored = [
    row['tradeInfo']['maxSlippageP']
    for row in rows
    if row['trade']['tradeType'] == '0'
    and row['trade']['pairIndex'] == position['pairIndex']
    and row['trade']['long'] == (position['side'] == 'long')
    and row['trade']['collateralIndex'] == COLLATERAL_INDEX
  ]
  return max(stored, default=0) * SLIPPAGE_STEP


async def check_bound(
  shared: Shared,
  placement: Placement,
  order: VenueOrder,
  *,
  expected: Decimal | None,
  tolerance: Decimal,
):
  """Withdraw a prepared order that could fill worse than the caller's price.

  Args:
    expected: The price it fills around, or `None` when that is not known.
    tolerance: How far from it the order may fill, in percent.

  Raises:
    OrderRejected: It could, or the venue does not say around which price it fills.
  """
  limit = placement.price
  if expected is not None:
    if placement.qty > 0:
      fits = expected * (1 + tolerance / 100) <= limit
    else:
      fits = expected * (1 - tolerance / 100) >= limit
  else:
    fits = False
  if not fits:
    await withdraw(shared, order)
    if expected is None:
      raise OrderRejected(
        f'gTrade did not say around which price order {order["id"]} fills, or prepared '
        f'another close than the one asked for: it can be worse than {limit}. Nothing was '
        'sent'
      )
    raise OrderRejected(
      f'gTrade could fill order {order["id"]} up to {tolerance}% away from {expected}, '
      f'which is worse than {limit}. Nothing was sent'
    )


async def withdraw(shared: Shared, order: VenueOrder):
  """Withdraw a prepared order that was not sent. It expires anyway, so a failure is only
  logged."""
  shared.sender.withdrawn.add(order['id'])
  try:
    await shared.call(lambda: shared.client.trading.orders.cancel(order['id']))
  except Error:
    log.warning('gTrade order %s was not withdrawn', order['id'], exc_info=True)
