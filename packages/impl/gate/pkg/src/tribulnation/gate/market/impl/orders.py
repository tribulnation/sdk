"""SDK orders in Gate's terms: settings, validation on the grid and the requests. No I/O."""

from dataclasses import dataclass
from decimal import Decimal
from uuid import uuid4
import re

from typing_extensions import Literal, Mapping
from typed_gate.futures.create_order import Order as PerpRequest
from typed_gate.spot.create_order import LimitOrder as SpotRequest
from tribulnation.sdk.market import Order, Rules, Settings
from tribulnation.sdk.util import to_decimal

from tribulnation.gate.core import GateSettings

TIFS: Mapping[Literal['LIMIT', 'POST_ONLY', 'MARKET'], Literal['gtc', 'poc', 'ioc']] = {
  'LIMIT': 'gtc',
  'POST_ONLY': 'poc',
  'MARKET': 'ioc',
}
"""Gate's time in force of each SDK order. Its own market orders take no price bound."""
CLIENT_ORDER_ID = re.compile(r't-[0-9A-Za-z_.-]{1,28}')
"""What Gate takes as `text`."""


@dataclass(frozen=True, kw_only=True)
class NativeOrder:
  """A valid order, in base units."""

  client_order_id: str
  buy: bool
  size: Decimal
  """Unsigned."""
  price: Decimal
  tif: Literal['gtc', 'poc', 'ioc']


def random_client_order_id() -> str:
  """`t-` and 28 random hexadecimal digits, the longest ID that Gate takes."""
  return f't-{uuid4().hex[:28]}'


def gate_settings(settings: Settings, *, kind: Literal['spot', 'perp']) -> GateSettings:
  """The `gate` entry of `settings`, checked. Other venues' keys are ignored.

  Raises:
    ValueError: It is not a mapping, names an unknown setting or any on spot, or
      `reduce_only` is not a boolean.
  """
  venue = settings.get('gate', {})
  if not isinstance(venue, Mapping):
    raise ValueError(f'Gate settings must be a mapping, not {venue!r}')
  known = GateSettings.__optional_keys__ if kind == 'perp' else frozenset[str]()
  if unknown := set(venue) - known:
    raise ValueError(f'Unsupported Gate {kind} order settings: {sorted(unknown)}')
  reduce_only = venue.get('reduce_only', False)
  if not isinstance(reduce_only, bool):
    raise ValueError(f'Gate reduce_only must be a bool, not {reduce_only!r}')
  return venue


def native_order(
  order: Order, rules: Rules, *, max_value: Decimal | None = None
) -> NativeOrder:
  """Validate an order against the market's rules.

  A `MARKET` order is an immediate-or-cancel limit, whose price moves to the tick on the
  safe side: a buy down, a sell up. Nothing else is rounded.

  Args:
    order: The SDK order, in base units.
    rules: The market's rules, in base units.
    max_value: The most that an order can be worth, in quote units.

  Raises:
    ValueError: The size is not finite, zero, off the step or out of its bounds; the price
      is not finite, not positive or off the tick; or the client order ID is not in Gate's
      form.
  """
  qty, price = to_decimal(order['qty']), to_decimal(order['price'])
  if not qty.is_finite() or qty == 0:
    raise ValueError(f'Order size must be finite and not zero, not {qty}')
  if not price.is_finite() or price <= 0:
    raise ValueError(f'Order price must be finite and positive, not {price}')
  size = abs(qty)
  if order['type'] == 'MARKET':
    price = rules.trunc_price(price) if qty > 0 else rules.ceil_price(price)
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
  value = size * price
  if rules.min_value is not None and value < rules.min_value:
    raise ValueError(f'Order value {value} is below the minimum {rules.min_value}')
  if max_value is not None and value > max_value:
    raise ValueError(f'Order value {value} is above the maximum {max_value}')
  client_order_id = order.get('client_order_id')
  if client_order_id is None:
    client_order_id = random_client_order_id()
  elif not CLIENT_ORDER_ID.fullmatch(client_order_id):
    raise ValueError(
      f'Gate takes client order IDs of "t-" and 1 to 28 letters, digits, "_", "-" or ".", '
      f'not {client_order_id!r}'
    )
  return NativeOrder(
    client_order_id=client_order_id,
    buy=qty > 0,
    size=size,
    price=price,
    tif=TIFS[order['type']],
  )


def spot_request(order: NativeOrder, pair: str) -> SpotRequest:
  """An order on a pair. It never asks for a loan."""
  return SpotRequest(
    currency_pair=pair,
    type='limit',
    side='buy' if order.buy else 'sell',
    amount=order.size,
    price=order.price,
    time_in_force=order.tif,
    text=order.client_order_id,
  )


def perp_request(
  order: NativeOrder, contract: str, *, size: Decimal, settings: GateSettings
) -> PerpRequest:
  """An order on a contract, in contracts.

  Args:
    size: Base units per contract.
  """
  contracts = order.size / size
  request = PerpRequest(
    contract=contract,
    size=contracts if order.buy else -contracts,
    price=order.price,
    tif=order.tif,
    text=order.client_order_id,
  )
  if settings.get('reduce_only'):
    request['reduce_only'] = True
  return request
