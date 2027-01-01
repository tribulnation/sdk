"""Placing orders.

An order is signed here and given to GMX, which puts it on the chain and pays the gas from
the order's fee; or it is a transaction of the wallet: see `transactions`. A keeper then
executes or cancels it, seconds later.
"""

import asyncio
import logging
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

from typing_extensions import Mapping
from typed_gmx.api.markets.tickers import MarketTicker
from typed_gmx.api.orders.txns.submit import SignedOrder
from typed_gmx.indexer.trade_action import TradeAction
from typed_gmx.schemas import PriceRange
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
from ..network import Pool
from ..sent import LIFETIME, Placement, Sent
from . import chain, lookup, prepare, transactions
from .common import Route, Settings
from .fee import check_fee, quote_fee

log = logging.getLogger(__name__)

CREATE_WAIT = 20.0
"""Seconds an order may take to show on the chain."""


def random_client_order_id() -> str:
  """A fresh client order ID: 32 hexadecimal digits."""
  return uuid4().hex


def route_of(settings: Settings) -> Route:
  """Who puts an order or a cancel on the chain.

  Raises:
    ValueError: It is neither `api` nor `rpc`, or there are other settings than GMX's.
  """
  if unknown := set(settings) - Settings.__optional_keys__:
    raise ValueError(f'GMX has no order settings {sorted(unknown)}')
  route = settings.get('route', 'api')
  if route not in ('api', 'rpc'):
    raise ValueError(f"GMX's route is 'api' or 'rpc', not {route!r}")
  return route


def placement_of(market_token: str, order: Order, settings: Settings) -> Placement:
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
  qty, price = to_decimal(order['qty']), to_decimal(order['price'])
  id = order.get('client_order_id')
  if not qty.is_finite() or not price.is_finite() or qty == 0 or price <= 0:
    raise ValueError(f'GMX orders need a size and a positive price: {order}')
  return Placement(
    market_token=market_token,
    qty=qty,
    price=price,
    reduce_only=settings.get('reduce_only', False),
    client_id=random_client_order_id() if id is None else id,
    named=id is not None,
  )


async def place_order(
  shared: Shared,
  market_token: str,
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
  placement = placement_of(market_token, order, settings)
  shared.require_key()
  own = route_of(settings) == 'rpc'
  # Another transaction of the wallet would take the number of this one.
  async with shared.locks[market_token], shared.sending if own else nullcontext():
    try:
      pool = await (shared.chain_pool if own else shared.market)(market_token)
      # Before the position is read: an order mined later leaves no room for this one.
      slot = await chain.next_slot(shared) if own else None
      sent = (
        await lookup.find_sent(shared, placement, slot=slot)
        if placement.named
        else None
      )
    except Error as error:
      if placement.named:
        raise unknown(placement, error) from error
      raise ApiError(f'{error}. Nothing was sent') from error
    if sent is None:
      sent = await sign_unless_sent(shared, pool, placement, slot=slot)
    if sent.transaction is None:
      key = await deliver(shared, sent)
    else:
      key = await transactions.deliver(shared, sent, sent.transaction)

  async def filled() -> Decimal | None:
    """The tokens filled, once the order ended."""
    await lookup.refresh(shared, sent)
    if sent.end is not None:
      return filled_of(sent.end, pool)

  response = OrderResponse(
    id=key,
    details={'client_order_id': placement.client_id, 'request_id': sent.request_id},
    filled_qty=None if sent.end is None else filled_of(sent.end, pool),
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
  shared: Shared,
  pool: Pool,
  placement: Placement,
  *,
  slot: chain.Slot | None,
) -> Sent:
  """Sign an order and keep it, unless the one of an earlier call shows up meanwhile: GMX
  would execute both. That one is returned also when it left no room for this one."""
  try:
    signed = await sign(shared, pool, placement, slot=slot)
  except OrderRejected as error:
    signed = error
  except (MissingData, NetworkError, ValidationError) as error:
    raise ApiError(f'{error}. Nothing was sent') from error
  if placement.named:
    try:
      first = await lookup.find_sent(shared, placement, slot=slot)
      if first is None and slot is not None and isinstance(signed, OrderRejected):
        # Nothing takes the number of an earlier one, which can still be mined.
        await chain.check_none_waits(shared, slot)
    except Error as error:
      raise unknown(placement, error) from error
    if first is not None:
      return first
  if isinstance(signed, OrderRejected):
    raise signed
  lookup.track(shared, signed)
  return signed


def filled_of(end: TradeAction, pool: Pool) -> Decimal:
  """The unsigned size an order filled, all at once or nothing."""
  executed = end['eventName'] == 'OrderExecuted'
  return pool.qty((end['sizeDeltaInTokens'] or 0) if executed else 0)


async def sign(
  shared: Shared, pool: Pool, placement: Placement, *, slot: chain.Slot | None
) -> Sent:
  """Check an order against the market, the position and the wallet, and sign it: for GMX's
  API, or as the transaction that takes `slot`.

  Raises:
    LeverageNotSet: The order opens, and no leverage was set.
    OrderRejected: GMX would cancel it, its fee is over the cap, the wallet cannot pay, or
      there is nothing to reduce.
    ApiError: An earlier order is unresolved, or GMX's prices disagree.
    MissingData, NetworkError, ValidationError: A read failed.
  """
  if slot is None:
    return await sign_for_api(shared, pool, placement)
  # Before the prices, which get old while an earlier order is waited for.
  await lookup.settled_position(shared, pool, slot=slot)
  execution, prices = await asyncio.gather(
    transactions.execution_fee(shared), shared.prices()
  )
  change, acceptable = await plan(shared, pool, placement, prices, None, slot=slot)
  if change.type == prepare.INCREASE:
    await prepare.check_funds(shared, change=change, fee=None)
  return await transactions.sign_order(
    shared,
    pool,
    placement,
    change,
    acceptable=acceptable,
    execution=execution,
    slot=slot,
    prices=prices,
  )


async def sign_for_api(shared: Shared, pool: Pool, placement: Placement) -> Sent:
  """Check an order and sign it for GMX's API, with the fee that GMX quotes. The errors are
  those of `sign`."""
  # Before the quote, which gets old while an earlier order is waited for.
  await lookup.settled_position(shared, pool, slot=None)
  tickers = await shared.tickers(ttl=None)
  fee, prices = await asyncio.gather(quote_fee(shared, tickers), shared.prices())
  change, acceptable = await plan(shared, pool, placement, prices, tickers, slot=None)
  order_fee = fee if change.type == prepare.INCREASE else fee.for_close()
  # An open too: else it could fill, and its close be refused.
  weth = prices.get(shared.network.weth)
  check_fee(shared, fee.for_close(), order='a close', weth=weth)
  await prepare.check_funds(shared, change=change, fee=order_fee)
  request_id = placement.request_id(shared.require_key())
  deadline = datetime.now(timezone.utc) + LIFETIME
  params = prepare.order_params(
    shared, pool, change, acceptable=acceptable, execution=order_fee.execution
  )
  signed = shared.client.sign(
    {'createOrderParamsList': [params]},
    fee=order_fee.signed(shared),
    oracle_tokens=[shared.network.collateral_address, shared.network.weth],
    delayed=False,
    request_id=request_id,
    deadline=deadline,
  )
  return Sent(
    placement=placement, request_id=request_id, signed=signed, deadline=deadline
  )


async def plan(
  shared: Shared,
  pool: Pool,
  placement: Placement,
  prices: Mapping[str, PriceRange],
  tickers: Mapping[str, MarketTicker] | None,
  *,
  slot: chain.Slot | None,
) -> tuple[prepare.Change, int]:
  """What an order does to the position, and the worst price it takes, once GMX would
  execute it now. `tickers` are only for an open, and read then when they are `None`. The
  errors are those of `sign`."""
  # Read last: a close of the whole position has to name its exact size.
  position = await lookup.settled_position(shared, pool, slot=slot)
  buys = placement.qty > 0
  same_side = position is None or position['flags']['isLong'] == buys
  await prepare.check_session(shared, pool, closes=not same_side)
  if position is not None and not same_side:
    change = prepare.close(pool, position, placement)
  elif placement.reduce_only:
    name = shared.market_id(placement.market_token)
    raise OrderRejected(f'{name} has no position to reduce. Nothing was sent')
  else:
    listing = await shared.market(placement.market_token)
    if tickers is None:
      tickers = await shared.tickers(ttl=None)
    ticker = tickers.get(listing.address)
    change = prepare.open_change(shared, listing, prices, ticker, placement)
  acceptable = prepare.acceptable_price(pool, placement.price, buys=buys)
  await prepare.check_price(
    shared, pool, prices, position=position, change=change, acceptable=acceptable
  )
  return change, acceptable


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
