"""dYdX order parameters from SDK orders: flags, time-in-force and expiry."""

from typed_dydx.node.orders.types import (
  ConditionalOrderParams,
  Flags,
  LongTermOrderParams,
  OrderParams,
  ShortTermOrderParams,
  TimeInForce,
)
from tribulnation.sdk.core import ValidationError
from tribulnation.sdk.market import Order
from tribulnation.sdk.util import to_decimal
from .mixin import MarketMixin, Settings


def _default_tif(order: Order) -> TimeInForce:
  if order['type'] == 'POST_ONLY':
    return 'POST_ONLY'
  if order['type'] == 'MARKET':
    return 'IMMEDIATE_OR_CANCEL'
  else:
    return 'GOOD_TIL_TIME'


def _time_in_force(order: Order, settings: Settings) -> TimeInForce:
  return settings.get('tif', _default_tif(order))


def _default_flags(order: Order) -> Flags:
  if order['type'] == 'MARKET':
    return 'SHORT_TERM'
  else:
    return 'LONG_TERM'


def _flags(order: Order, settings: Settings) -> Flags:
  return settings.get('flags', _default_flags(order))


def export_order(order: Order, settings: Settings) -> OrderParams:
  """Convert an SDK order into dYdX ergonomic order parameters."""
  signed_qty = to_decimal(order['qty'])
  side = 'BUY' if signed_qty >= 0 else 'SELL'
  price = to_decimal(order['price'])
  size = abs(signed_qty)
  time_in_force = _time_in_force(order, settings)
  reduce_only = settings.get('reduce_only', False)
  match _flags(order, settings):
    case 'SHORT_TERM':
      return ShortTermOrderParams(
        side=side,
        price=price,
        size=size,
        time_in_force=time_in_force,
        reduce_only=reduce_only,
        flags='SHORT_TERM',
      )
    case 'LONG_TERM':
      return LongTermOrderParams(
        side=side,
        price=price,
        size=size,
        time_in_force=time_in_force,
        reduce_only=reduce_only,
        flags='LONG_TERM',
      )
    case 'CONDITIONAL':
      return ConditionalOrderParams(
        side=side,
        price=price,
        size=size,
        time_in_force=time_in_force,
        reduce_only=reduce_only,
        flags='CONDITIONAL',
      )


def check_expiry(flags: Flags, settings: Settings):
  """Reject expiry settings that conflict or do not apply to the order's flags.

  Raises:
    ValueError: An absolute expiry is set with its delta counterpart, or on the wrong
      order kind.
  """
  if 'good_til_block' in settings and 'short_term_gtb' in settings:
    raise ValueError('dYdX settings: set good_til_block or short_term_gtb, not both')
  if 'good_til_block_time' in settings and 'long_term_gtbt' in settings:
    raise ValueError(
      'dYdX settings: set good_til_block_time or long_term_gtbt, not both'
    )
  if 'good_til_block' in settings and flags != 'SHORT_TERM':
    raise ValueError(
      f'dYdX settings: good_til_block applies to SHORT_TERM orders, not {flags}'
    )
  if 'good_til_block_time' in settings and flags == 'SHORT_TERM':
    raise ValueError(
      'dYdX settings: good_til_block_time applies to LONG_TERM and CONDITIONAL '
      'orders, not SHORT_TERM'
    )


async def with_expiry(
  self: MarketMixin, params: OrderParams, settings: Settings
) -> OrderParams:
  """Apply SDK-configured dYdX order expiry.

  Absolute `good_til_block` / `good_til_block_time` are sent as is, without reading the
  chain tip; the `short_term_gtb` / `long_term_gtbt` deltas are added to the latest block.
  """
  check_expiry(params['flags'], settings)
  if (
    params['flags'] == 'SHORT_TERM'
    and (gtb := settings.get('good_til_block')) is not None
  ):
    updated = params.copy()
    updated['good_til_block'] = gtb
    return updated
  if (
    params['flags'] != 'SHORT_TERM'
    and (gtbt := settings.get('good_til_block_time')) is not None
  ):
    updated = params.copy()
    updated['good_til_block_time'] = int(gtbt.timestamp())
    return updated
  if (
    params['flags'] == 'SHORT_TERM'
    and (delta := settings.get('short_term_gtb')) is not None
  ):
    latest = await self.client.chain.tendermint.get_latest_block()
    block = latest.block
    if block is None or block.header is None:
      raise ValidationError('Latest dYdX block response did not include a header')
    updated = params.copy()
    updated['good_til_block'] = block.header.height + delta
    return updated
  if (
    params['flags'] in {'LONG_TERM', 'CONDITIONAL'}
    and (delta := settings.get('long_term_gtbt')) is not None
  ):
    latest = await self.client.chain.tendermint.get_latest_block()
    block = latest.block
    if block is None or block.header is None or block.header.time is None:
      raise ValidationError('Latest dYdX block response did not include a timestamp')
    good_til_block_time = int(block.header.time.timestamp()) + delta
    if params['flags'] == 'LONG_TERM':
      updated = params.copy()
      updated['good_til_block_time'] = good_til_block_time
      return updated
    if params['flags'] == 'CONDITIONAL':
      updated = params.copy()
      updated['good_til_block_time'] = good_til_block_time
      return updated
  return params
