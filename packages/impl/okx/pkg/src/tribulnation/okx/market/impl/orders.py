"""SDK orders in OKX's terms: settings, validation on the grid and the request. No I/O."""

from dataclasses import dataclass
from decimal import Decimal
from uuid import uuid4

from typing_extensions import Literal, Mapping
from typed_okx.trade.schemas import LimitOrder
from tribulnation.sdk.market import Order, Rules, Settings
from tribulnation.sdk.util import to_decimal

from tribulnation.okx.core import OkxSettings
from .instruments import ExchangeId, Instrument, perp_rules, spot_rules

ORDER_TYPES: Mapping[
  Literal['LIMIT', 'POST_ONLY', 'MARKET'], Literal['limit', 'post_only', 'ioc']
] = {'LIMIT': 'limit', 'POST_ONLY': 'post_only', 'MARKET': 'ioc'}
"""OKX's type of each SDK order. Its own `market` is not used: it takes no price bound."""


@dataclass(frozen=True, kw_only=True)
class NativeOrder:
  """An order ready to send, with the ID that finds it if the reply is lost."""

  client_order_id: str
  request: LimitOrder


def random_client_order_id() -> str:
  """32 random hexadecimal digits, the longest ID that OKX takes."""
  return uuid4().hex


def okx_settings(settings: Settings, *, kind: ExchangeId) -> OkxSettings:
  """The `okx` entry of `settings`, checked. Other venues' keys are ignored.

  Raises:
    ValueError: It is not a mapping, names an unknown setting or any on spot, or
      `reduce_only` is not a boolean.
  """
  venue = settings.get('okx', {})
  if not isinstance(venue, Mapping):
    raise ValueError(f'OKX settings must be a mapping, not {venue!r}')
  known = OkxSettings.__optional_keys__ if kind == 'perp' else frozenset[str]()
  if unknown := set(venue) - known:
    raise ValueError(f'Unsupported OKX {kind} order settings: {sorted(unknown)}')
  reduce_only = venue.get('reduce_only', False)
  if not isinstance(reduce_only, bool):
    raise ValueError(f'OKX reduce_only must be a bool, not {reduce_only!r}')
  return venue


def protective(price: Decimal, rules: Rules, *, buy: bool) -> Decimal:
  """`price` on the tick, moved only to the side that protects: a buy down, a sell up."""
  return rules.trunc_price(price) if buy else rules.ceil_price(price)


def native_order(
  order: Order, instrument: Instrument, settings: OkxSettings = {}
) -> NativeOrder:
  """Validate an order against the instrument's rules and build its request.

  A `MARKET` order is an immediate-or-cancel limit, whose price moves to the tick on the
  safe side, and which OKX may improve to its own price limit. Nothing else is rounded.

  Args:
    order: The SDK order, in base units.
    instrument: The instrument as it is now.
    settings: What `okx_settings` checked.

  Raises:
    ValueError: The size is not finite, zero, off the step, below the minimum or above
      the maximum; or the price is not finite, not positive or off the tick.
  """
  spot = instrument.kind == 'spot'
  rules = spot_rules(instrument) if spot else perp_rules(instrument)
  qty = to_decimal(order['qty'])
  price = to_decimal(order['price'])
  if not qty.is_finite() or qty == 0:
    raise ValueError(f'Order size must be finite and not zero, not {qty}')
  if not price.is_finite() or price <= 0:
    raise ValueError(f'Order price must be finite and positive, not {price}')
  size = abs(qty)
  market = order['type'] == 'MARKET'
  if market:
    price = protective(price, rules, buy=qty > 0)
  if price == 0:
    raise ValueError(f'Order price is below one tick of {rules.tick_size}')
  if not rules.valid_price(price):
    raise ValueError(f'Price {price} is not a multiple of the tick {rules.tick_size}')
  if size % rules.step_size != 0:
    raise ValueError(f'Size {size} is not a multiple of the step {rules.step_size}')
  if rules.fixed_min_qty is not None and size < rules.fixed_min_qty:
    raise ValueError(f'Size {size} is below the minimum {rules.fixed_min_qty}')
  if rules.max_qty is not None and size > rules.max_qty:
    raise ValueError(f'Size {size} is above the maximum {rules.max_qty}')
  client_order_id = order.get('client_order_id') or random_client_order_id()
  request = LimitOrder(
    instId=instrument.id,
    tdMode='cash' if spot else 'cross',
    side='buy' if qty > 0 else 'sell',
    ordType=ORDER_TYPES[order['type']],
    sz=size / instrument.size,
    px=price,
    clOrdId=client_order_id,
  )
  if market:
    request['pxAmendType'] = '1'
  if settings.get('reduce_only'):
    request['reduceOnly'] = True
  return NativeOrder(client_order_id=client_order_id, request=request)
