"""Placing orders.

An order is signed here and given to GMX, which puts it on the chain and pays the gas from
the order's fee. A keeper then executes or cancels it, seconds later.
"""

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

from typed_gmx.api.orders.txns.submit import SignedOrder
from typed_gmx.indexer.trade_action import TradeAction
from tribulnation.sdk.core import (
  ApiError,
  AuthError,
  BadRequest,
  Error,
  MissingData,
  NetworkError,
  OrderRejected,
  RateLimited,
  ValidationError,
)
from tribulnation.sdk.market import Order, OrderResponse
from tribulnation.sdk.util import to_decimal, wait_final

from ..core import Shared
from ..network import Listing
from ..sent import LIFETIME, Placement, Sent
from . import lookup, prepare
from .common import Settings
from .fee import check_fee, quote_fee

log = logging.getLogger(__name__)

CREATE_WAIT = 20.0
"""Seconds an order may take to show on the chain."""


def random_client_order_id() -> str:
  """A fresh client order ID: 32 hexadecimal digits."""
  return uuid4().hex


def placement_of(symbol: str, order: Order, settings: Settings) -> Placement:
  """What the caller asks for, checked.

  Raises:
    NotImplementedError: The order is not a `MARKET` one.
    ValueError: The order or its settings are malformed.
  """
  if order['type'] != 'MARKET':
    raise NotImplementedError(
      'GMX takes MARKET orders only: a limit order there waits for the oracle price, not '
      'in a book'
    )
  if unknown := set(settings) - Settings.__optional_keys__:
    raise ValueError(f'GMX has no order settings {sorted(unknown)}')
  qty, price = to_decimal(order['qty']), to_decimal(order['price'])
  id = order.get('client_order_id')
  if not qty.is_finite() or not price.is_finite() or qty == 0 or price <= 0:
    raise ValueError(f'GMX orders need a size and a positive price: {order}')
  return Placement(
    symbol=symbol,
    qty=qty,
    price=price,
    reduce_only=settings.get('reduce_only', False),
    client_id=random_client_order_id() if id is None else id,
  )


async def place_order(
  shared: Shared,
  symbol: str,
  order: Order,
  *,
  settings: Settings,
  confirm: timedelta | None,
) -> OrderResponse:
  """Sign a market order, send it, and wait until it is on the chain: a close of the
  opposite position if there is one, else an open.

  A `client_order_id` used before is a retry: its order is looked for, and the bytes signed
  for it are sent again while they can still execute. After an `OrderRejected` a new ID
  is needed: GMX can keep the refused order under the old one. An order without an ID gets a
  random one, which the errors name. They are those of `GMXPerpMarket.place_order`.
  """
  placement = placement_of(symbol, order, settings)
  shared.require_key()
  named = order.get('client_order_id') is not None
  async with shared.locks[symbol]:
    try:
      listing = await shared.market(symbol)
      sent = await lookup.find_sent(shared, placement) if named else None
    except Error as error:
      if named:
        raise unknown(placement, error) from error
      raise ApiError(f'{error}. Nothing was sent') from error
    if sent is None:
      sent = await sign_unless_sent(shared, listing, placement, named=named)
    key = await deliver(shared, sent)

  async def filled() -> Decimal | None:
    """The tokens filled, once the order ended."""
    await lookup.refresh(shared, sent)
    if sent.end is not None:
      return filled_of(sent.end, listing)

  response = OrderResponse(
    id=key,
    details={'client_order_id': placement.client_id, 'request_id': sent.request_id},
    filled_qty=None if sent.end is None else filled_of(sent.end, listing),
  )
  if response.filled_qty is None:
    response = await wait_final(response, filled, confirm)
  if sent.end is not None and (error := lookup.rejection_of(sent, sent.end)):
    raise error
  return response


def unknown(placement: Placement, error: Error) -> NetworkError:
  """The error for a retry that could not look for the first order."""
  return NetworkError(
    f'Whether an earlier call placed the order of client_order_id {placement.client_id} '
    f'is unknown, and it may still execute: {error}. This one sent nothing. Place it '
    'again with the same client_order_id to look for it'
  )


async def sign_unless_sent(
  shared: Shared, listing: Listing, placement: Placement, *, named: bool
) -> Sent:
  """Sign an order and keep it, unless the one of an earlier call shows up meanwhile: GMX
  would execute both. That one is returned also when it left no room for this one."""
  try:
    signed = await sign(shared, listing, placement)
  except OrderRejected as error:
    signed = error
  except (MissingData, NetworkError, ValidationError) as error:
    raise ApiError(f'{error}. Nothing was sent') from error
  if named:
    try:
      first = await lookup.find_sent(shared, placement)
    except Error as error:
      raise unknown(placement, error) from error
    if first is not None:
      return first
  if isinstance(signed, OrderRejected):
    raise signed
  lookup.track(shared, signed)
  return signed


def filled_of(end: TradeAction, listing: Listing) -> Decimal:
  """The unsigned size an order filled, all at once or nothing."""
  executed = end['eventName'] == 'OrderExecuted'
  return listing.qty((end['sizeDeltaInTokens'] or 0) if executed else 0)


async def sign(shared: Shared, listing: Listing, placement: Placement) -> Sent:
  """Check an order against the market, the position and the wallet, and sign it.

  Raises:
    LeverageNotSet: The order opens, and no leverage was set.
    OrderRejected: GMX would cancel it, its fee is over the cap, the wallet cannot pay, or
      there is nothing to reduce.
    ApiError: An earlier order is unresolved, or GMX's prices disagree.
    MissingData, NetworkError, ValidationError: A read failed.
  """
  client, name = shared.client, shared.market_id(placement.symbol)
  # Before the quote, which gets old while an earlier order is waited for.
  await lookup.settled_position(shared, listing)
  tickers = await shared.tickers(ttl=None)
  fee, prices = await asyncio.gather(quote_fee(shared, tickers), shared.prices())
  # Read last: a close of the whole position has to name its exact size.
  position = await lookup.settled_position(shared, listing)
  buys = placement.qty > 0
  same_side = position is None or position['flags']['isLong'] == buys
  await prepare.check_session(shared, listing, closes=not same_side)
  if position is not None and not same_side:
    change = prepare.close(listing, position, placement)
    order_fee = fee.for_close()
  elif placement.reduce_only:
    raise OrderRejected(f'{name} has no position to reduce. Nothing was sent')
  else:
    ticker = tickers.get(listing.address)
    change = prepare.open_change(shared, listing, prices, ticker, placement)
    order_fee = fee
  # An open too: else it could fill, and its close be refused.
  weth = prices.get(shared.network.weth)
  check_fee(shared, fee.for_close(), order='a close', weth=weth)
  acceptable = prepare.acceptable_price(listing, placement.price, buys=buys)
  await prepare.check_price(
    shared, listing, prices, position=position, change=change, acceptable=acceptable
  )
  await prepare.check_funds(shared, change=change, fee=order_fee)
  request_id = placement.request_id(shared.require_key())
  deadline = datetime.now(timezone.utc) + LIFETIME
  signed = client.sign(
    {
      'createOrderParamsList': [
        prepare.order_params(
          shared, listing, change, acceptable=acceptable, fee=order_fee
        )
      ]
    },
    fee=order_fee.signed(shared),
    oracle_tokens=[shared.network.collateral_address, shared.network.weth],
    delayed=False,
    request_id=request_id,
    deadline=deadline,
  )
  return Sent(
    placement=placement, request_id=request_id, signed=signed, deadline=deadline
  )


async def deliver(shared: Shared, sent: Sent) -> str:
  """Send an order until GMX has it, wait until it is on the chain, and return its key.
  The same bytes can be sent again: they execute once.

  Raises:
    OrderRejected: GMX refused it at the first attempt.
    AuthError, RateLimited: The same, for another reason than the order.
    NetworkError: It is not on the chain as far as GMX shows, and may still get there.
  """
  loop = asyncio.get_running_loop()
  end = loop.time() + CREATE_WAIT
  problem = 'GMX does not show it'
  while True:
    now = datetime.now(timezone.utc)
    if sent.signed is not None and not sent.accepted and now < sent.deadline:
      await attempt(shared, sent, sent.signed)
    try:
      await lookup.refresh(shared, sent)
    except Error as error:  # Not raised: the order may be there.
      log.warning('%s was not looked up, trying again: %s', sent, error)
      problem = str(error)
    if sent.key is not None:
      shared.forget_account()
      return sent.key
    if sent.failure is not None:
      problem = f'GMX could not put it on the chain: {sent.failure}'
    if sent.settled:
      raise NetworkError(
        f'{sent} is not on the chain as far as GMX shows ({problem}), and can no longer '
        'get there. Check the position, then order again with a new client_order_id'
      )
    if sent.failure is not None or loop.time() > end:
      raise NetworkError(
        f'Whether {sent} was placed is unknown, and it may still execute: {problem}. '
        'Place it again with the same client_order_id to look for it'
      )
    await asyncio.sleep(lookup.POLL)


async def attempt(shared: Shared, sent: Sent, signed: SignedOrder):
  """Send an order's bytes once. Only the first answer can refuse it: a later one says
  nothing about the attempts before.

  Raises:
    OrderRejected, AuthError, RateLimited: GMX refused the first attempt.
  """
  first, sent.tried = not sent.tried, True
  try:
    await shared.submit(signed)
  except (BadRequest, AuthError, RateLimited) as error:
    if not first:
      log.warning('GMX refused %s when it was sent again: %s', sent, error)
    else:
      del shared.sent[sent.placement.client_id]
      if isinstance(error, BadRequest):
        raise OrderRejected(f'GMX refused the order: {error}') from error
      raise
  except Error as error:
    log.warning('Whether GMX has %s is unknown: %s', sent, error)
  else:
    sent.accepted = True
