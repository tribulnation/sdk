"""Choosing what an order does, and building its call so that it cannot fill worse than
asked."""

from decimal import ROUND_CEILING, ROUND_DOWN, Decimal
from uuid import uuid4
import logging

from typed_gtrade import LogicError as ClientLogicError, OpenTrade, TraderState
from typed_gtrade.trading.schemas import Market, TransactionRequest
from tribulnation.sdk.core import ApiError, Error, OrderRejected

from ..core import COLLATERAL_INDEX, MARKETS_TTL, Shared
from ..sent import Placement, Sent, reference_of
from .account import leverage
from .common import listed

log = logging.getLogger(__name__)

BAND = Decimal(1)
"""How far from the expected price the contract lets an order fill, in percent. The
expected price is set so that the band ends at the order's price."""
PRICE_STEP = Decimal(1).scaleb(-10)
"""The precision of a price in the contract."""
UNITS = 10**6
"""USDC's smallest units in one."""
DUST = Decimal('0.01')
"""The largest part of a position that is closed with the rest though not asked for."""


def random_client_order_id() -> str:
  """A fresh client order id: 32 hexadecimal digits."""
  return uuid4().hex


def expected_price(limit: Decimal, *, buys: bool) -> Decimal:
  """The price around which the contract may fill, for it never to pass `limit`."""
  if buys:
    return (limit / (1 + BAND / 100)).quantize(PRICE_STEP, rounding=ROUND_DOWN)
  else:
    return (limit / (1 - BAND / 100)).quantize(PRICE_STEP, rounding=ROUND_CEILING)


async def pair_of(shared: Shared, symbol: str) -> Market:
  """The market, as first read: its number and its size step stay, and a close does not
  depend on the API.

  Raises:
    ValueError: gTrade has no such market.
  """
  if symbol in shared.pairs:
    return shared.pairs[symbol]
  else:
    return await shared.market(symbol)


def closable(
  shared: Shared, symbol: str, state: TraderState, *, pair: int, qty: Decimal
) -> OpenTrade | None:
  """The largest position an order of `qty` closes; `None` when it opens one.

  Raises:
    ApiError: The order would close a position twice, or could open a hedge.
  """
  long = qty < 0
  side = 'long' if long else 'short'
  waiting = [sent for sent in shared.sender.placed(symbol) if sent.order is None]
  pending = [row for row in state.pending if row.pair_index == pair]
  busy = {
    row.trade_index: f'order {row.index}' for row in pending if row.kind != 'open'
  }
  for sent in waiting:
    if sent.placement is not None and sent.placement.closes is not None:
      busy[sent.placement.closes] = describe(sent)
  opens = [
    f'order {row.index}'
    for row in pending
    if row.kind in ('open', 'increase') and row.long == long
  ]
  opens += [
    describe(sent)
    for sent in waiting
    if sent.placement is not None
    and sent.placement.closes is None
    and (sent.placement.qty > 0) == long
  ]
  opposite = [
    row
    for row in state.trades
    if row.kind == 'position' and row.pair_index == pair and row.long == long
  ]
  free = [
    row
    for row in opposite
    if row.collateral_index == COLLATERAL_INDEX and row.index not in busy
  ]
  if free:
    return max(free, key=lambda row: row.size)
  for row in opposite:
    if row.index in busy:
      raise ApiError(
        f'gTrade {symbol}: {busy[row.index]} may still change the {side} position '
        f'{row.index}. This order was not sent'
      )
  if opposite:
    raise ApiError(
      f'gTrade {symbol}: the {side} position {opposite[0].index} is not in USDC, and '
      'this order would hedge it. Nothing was sent'
    )
  elif opens:
    raise ApiError(
      f'gTrade {symbol}: {opens[0]} may still open a {side} position, which this order '
      'would hedge. Nothing was sent'
    )


def describe(sent: Sent) -> str:
  """An order that did not land yet, for an error, with the way out when there is one."""
  placement = sent.placement
  if placement is None:
    return str(sent)
  else:
    return (
      f'{sent}, which is sent again by placing it with client_order_id '
      f'{placement.client_id}, for {placement.qty} at {placement.price},'
    )


async def mark_of(shared: Shared, placement: Placement) -> Decimal | None:
  """The mark price; `None` when the venue has none now.

  Raises:
    OrderRejected: It is already worse than the order's price.
  """
  try:
    row = (await shared.prices(ttl=None)).get(placement.symbol)
  except Error:
    log.warning('gTrade prices were not read', exc_info=True)
  else:
    if row is not None:
      mark = row['mark']
      if (mark > placement.price) if placement.qty > 0 else (mark < placement.price):
        raise OrderRejected(
          f'gTrade would fill at about {mark}, not within {placement.price}'
        )
      return mark


async def build(
  shared: Shared,
  placement: Placement,
  *,
  market: Market,
  state: TraderState,
  position: OpenTrade | None,
) -> TransactionRequest:
  """The call that opens a position, or closes `position` or the part the order covers.

  Raises:
    LeverageNotSet: The order opens, and no leverage was set.
    OrderRejected: The price is already worse than the order's, the order passes a limit
      of the account's, or gTrade upgraded its contract and it can no longer be placed.
    ApiError: The order opens, and the venue has no price now.
  """
  try:
    if position is None:
      return await build_open(shared, placement, state=state)
    else:
      return build_close(
        shared, placement, market=market, state=state, position=position
      )
  except ClientLogicError as error:
    raise OrderRejected(*error.args) from error


async def build_open(
  shared: Shared, placement: Placement, *, state: TraderState
) -> TransactionRequest:
  """The call that opens a position of the order's size at the mark price. The contract
  takes collateral and computes the size when it fills, so the two differ slightly."""
  symbol, qty = placement.symbol, placement.qty
  multiple = leverage(shared, symbol)
  market = await shared.market(symbol)
  if not listed(market):
    raise OrderRejected(f'gTrade {symbol} takes no new positions now')
  mark = await mark_of(shared, placement)
  if mark is None:
    raise ApiError(f'gTrade has no price of {symbol} now. Nothing was sent')
  notional = abs(qty) * mark
  if shared.max_order_usd is not None and notional > shared.max_order_usd:
    raise OrderRejected(
      f'The order is for {notional:.2f} USD, over the account max_order_usd of '
      f'{shared.max_order_usd}'
    )
  if shared.max_leverage is not None and multiple > shared.max_leverage:
    raise OrderRejected(
      f'The leverage of {multiple} is over the account max_leverage of '
      f'{shared.max_leverage}'
    )
  prices = (await shared.collateral(ttl=MARKETS_TTL))['prices']
  usdc = Decimal(str(prices['collateralPriceUsd']))
  return shared.client.contract.open_trade(
    state,
    pair_index=market['pairIndex'],
    long=qty > 0,
    collateral=int(notional / multiple / usdc * UNITS),
    leverage=multiple,
    expected_price=expected_price(placement.price, buys=qty > 0),
    max_slippage=BAND,
    collateral_index=COLLATERAL_INDEX,
    reference=reference_of(placement),
  )


def build_close(
  shared: Shared,
  placement: Placement,
  *,
  market: Market,
  state: TraderState,
  position: OpenTrade,
) -> TransactionRequest:
  """The call that closes a position, or the part of it that the order covers, never more.
  At most `DUST` of it, under the market's size step, would be left: that is closed too.
  The API is not asked for the price: the contract holds the order to its own."""
  contract, qty = shared.client.contract, abs(placement.qty)
  price = expected_price(placement.price, buys=placement.qty > 0)
  reference = reference_of(placement)
  left = position.size - qty
  if (
    left < Decimal(1).scaleb(-market['sizePrecision']) and left <= position.size * DUST
  ):
    return contract.close_trade(
      state,
      index=position.index,
      expected_price=price,
      max_slippage=BAND,
      reference=reference,
    )
  else:
    return contract.decrease_position(
      state,
      index=position.index,
      collateral=int(position.collateral * qty / position.size),
      expected_price=price,
      max_slippage=BAND,
      reference=reference,
    )
