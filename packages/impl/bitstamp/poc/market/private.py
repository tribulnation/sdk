# %% [markdown]
# # bitstamp `market` PoC: account and orders
#
# Maps `typed_bitstamp` onto the private half of the SDK `market` surface, for spot and perpetuals. Public data is in `public.py`. The rules, and how a typed-client issue is reported in `typed-client-issues.md`, are in `.agents/skills/sdk-poc/SKILL.md`.
#
# **No cell here has run.** Every one needs a signed client. The requests of some spot cells did run on a real account on 2026-12-27; Coverage has what they answered, and what is still to settle.
#
# A market's ID is its name (`BTC/USD`, `BTC/USD-PERP`), which replies also carry. Requests and channels take its symbol (`btcusd`), read from the same `market.markets` row. Asset IDs are upper case.

# %%
# not executed: no signed call allowed yet
import logging
import asyncio
from contextlib import suppress
from datetime import datetime, timedelta, timezone
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from secrets import token_hex

from dotenv import load_dotenv
from typed_bitstamp import Bitstamp
from typed_bitstamp.market.markets import MarketInfo
from typed_bitstamp.orders.cancel_order import CanceledOrder
from typed_bitstamp.orders.order_status import OrderStatus
from typed_bitstamp.schemas import (
  CanceledOrders,
  DerivativesTrade,
  LeverageSetting,
  OpenOrder,
)
from typed_bitstamp.streams.public.live_trades import LiveTrade
from typed_core import PaginatedResponse, exceptions
from typing_extensions import AsyncIterator, Callable, Hashable, Mapping, TypeVar

from tribulnation.sdk.core import (
  ApiError,
  LeverageNotSet,
  MissingData,
  OrderNotFound,
  OrderRejected,
  ValidationError,
)
from tribulnation.sdk.market import (
  Balance,
  ExchangeFundingPayment,
  Fees,
  Order,
  OrderResponse,
  OrderState,
  PerpCollateral,
  PerpPosition,
  SpotBalances,
  Trade,
)
from tribulnation.sdk.util.confirm import wait_final

T = TypeVar('T')

load_dotenv()
logger = logging.getLogger(__name__)

client = Bitstamp.new()

SPOT = 'BTC/USD'
PERP = 'BTC/USD-PERP'
MARKETS = [SPOT, PERP]

end = datetime.now(timezone.utc)
start = end - timedelta(days=7)

# %% [markdown]
# ## Surface
#
# The endpoints the mapping below uses.

# %%
# not executed: no signed call allowed yet
from sdk_dev.surface import surface

print(
  surface(
    'typed_bitstamp',
    'Bitstamp',
    grep=r'^market\.markets$|^account\.(fees\.trading_fee|balances\.account_balances|transactions\.market_user_transactions_paged)$|^derivatives\.(open_positions|margin_info|leverage_settings|update_leverage_settings|market_trade_history|position_settlement_transactions_paged)$|^orders\.(buy_limit|sell_limit|order_status|market_open_orders|account_order_data|cancel_order|cancel_market_orders)$|^streams\.(private\.my_trades|public\.live_trades)$',
  )
)

# %% [markdown]
# ## Shared reading
#
# The market rows, and the conversions that several cells need. A side that is neither buy nor sell raises, and so does a missing amount: neither is ever guessed.

# %%
# not executed: no signed call allowed yet
listed = {row['name']: row for row in await client.market.markets()}


def signed(amount: Decimal, side: str) -> Decimal:
  """An unsigned amount with the sign of its side, however the endpoint spells it."""
  match side.lower():
    case 'buy' | '0':
      return amount
    case 'sell' | '1':
      return -amount
    case _:
      raise ValidationError(f'Unexpected Bitstamp side: {side!r}')


def amount_of(row: Mapping[str, object], field: str) -> Decimal:
  """A field named after a currency or a market, which the client leaves unparsed."""
  if (value := row.get(field)) is None:
    raise ValidationError(f'Bitstamp row without {field!r}')
  return Decimal(str(value))


async def newest_first(
  pages: PaginatedResponse[T, int],
  *,
  key: Callable[[T], Hashable],
  time: Callable[[T], datetime],
) -> list[T]:
  """The rows between `start` and `end` of a newest-first walk by offset.

  New rows shift the walk, so repeated ones are dropped. Bitstamp's offset ends at
  200,000: reaching it raises, since the rest would be missing.
  """
  rows: dict[Hashable, T] = {}
  read = 0
  async for page in pages:
    rows.update((key(row), row) for row in page)
    read += len(page)
    if time(page[-1]) < start:
      break
    if read > 200_000:
      raise ApiError('Bitstamp serves no rows past offset 200,000')
  return [row for row in rows.values() if start <= time(row) <= end]


# %% [markdown]
# ## `fees`
#
# `account.fees.trading_fee`: one maker and one taker rate, documented in percent. They are percentages: a real account at `0.400` paid 0.4%.


# %%
# not executed: no signed call allowed yet
async def fees(market_id: str) -> Fees:
  """The account's rates in one market."""
  raw = await client.account.fees.trading_fee(listed[market_id]['market_symbol'])
  rates = raw['fees']
  return Fees.symmetric(maker=rates['maker'] / 100, taker=rates['taker'] / 100)


{m: await fees(m) for m in MARKETS}

# %% [markdown]
# ## `balances`, `SpotExchange.balance` and spot `delta`
#
# `account.balances.account_balances`: `total` is available plus reserved. A currency without a row is zero. `delta` is the base total, the SDK default. To confirm: whether zeros are listed, and whether `total` includes staked or lent funds.


# %%
# not executed: no signed call allowed yet
async def account_balances() -> dict[str, Balance]:
  """Every balance by asset."""
  return {
    row['currency'].upper(): Balance(total=row['total'], free=row['available'])
    for row in await client.account.balances.account_balances()
  }


async def balances(market_id: str) -> SpotBalances:
  """The balances of a pair's two assets."""
  held = await account_balances()
  none = Balance(total=Decimal(0), free=Decimal(0))
  row = listed[market_id]
  return SpotBalances(
    base=held.get(row['base_currency'], none),
    quote=held.get(row['counter_currency'], none),
  )


await account_balances(), await balances(SPOT)

# %% [markdown]
# ## `perp_position`, `position` and perpetual `delta`
#
# `derivatives.open_positions`. No row is a flat position. A cross and an isolated position in one market raise, because one entry price cannot describe both. A liquidation price of `0` or `null` is no price. To confirm, with an open position: that `size` is unsigned and in base units.


# %%
# not executed: no signed call allowed yet
async def perp_position(market_id: str) -> PerpPosition:
  """The position in one perpetual."""
  positions = await client.derivatives.open_positions()
  rows = [row for row in positions if row['market'] == market_id]
  if len(rows) > 1:
    raise NotImplementedError(f'Several Bitstamp positions in {market_id}')
  elif rows:
    row = rows[0]
    if row['size'] < 0:
      raise ValidationError(f'Negative Bitstamp position size in {market_id}')
    return PerpPosition(
      size=row['size'] if row['side'] == 'LONG' else -row['size'],
      entry_price=row['entry_price'],
      liquidation_price=row.get('estimated_liquidation_price') or None,
    )
  else:
    return PerpPosition()


await perp_position(PERP)

# %% [markdown]
# ## `perp_collateral`, `collateral` and `collateral_id`
#
# One cross-margin pool for every perpetual, with the ID `<account>:perp`: `derivatives.margin_info` has its value, and the margins are the sums of the cross positions' own figures. Positions that settle in another currency than the pool's raise, since their margins could not be added up. To confirm, with an open position: whether `account_margin` includes unrealized profit and haircuts, and what `account_margin_available` leaves out.


# %%
# not executed: no signed call allowed yet
async def perp_collateral(market_id: str | None = None) -> PerpCollateral:
  """The cross-margin pool."""
  pool = await client.derivatives.margin_info()
  cross = Decimal(0)
  initial = Decimal(0)
  maintenance = Decimal(0)
  for row in await client.derivatives.open_positions():
    if row['margin_mode'] == 'CROSS':
      if row['settlement_currency'].upper() != pool['account_margin_currency'].upper():
        raise NotImplementedError(f'{row["market"]} settles outside the pool currency')
      if row['maintenance_margin'] is None:
        raise MissingData(
          'Bitstamp position without a maintenance margin',
          market_id=row['market'],
          field='maintenance_margin',
        )
      cross += abs(row['current_value'])
      initial += row['initial_margin']
      maintenance += row['maintenance_margin']
    elif row['market'] == market_id:
      raise NotImplementedError(f'The Bitstamp position in {market_id} is isolated')
  return PerpCollateral(
    equity=pool['account_margin'],
    free_collateral=pool['account_margin_available'],
    initial_margin=initial,
    maintenance_margin=maintenance,
    leverage=cross / pool['account_margin'] if cross else Decimal(0),
    margin_mode='cross',
  )


await perp_collateral(PERP)

# %% [markdown]
# ## `leverage` and `available_notional`
#
# `derivatives.leverage_settings`, the cross row of the market. Without one, the leverage is not known and is not replaced by the market's maximum. `available_notional` is the SDK default, free collateral times leverage; `orders.max_order_amount` can check it live. To confirm: whether every market is listed, or only those already set.


# %%
# not executed: no signed call allowed yet
def current_leverage(market_id: str, settings: list[LeverageSetting]) -> Decimal:
  """The cross leverage of one market among the account's settings."""
  for row in settings:
    if row['market'] == market_id and row['margin_mode'] == 'CROSS':
      if (value := row.get('leverage_current')) is not None:
        return value
  raise LeverageNotSet(f'No cross leverage set on {market_id}')


leverages: dict[str, Decimal] = {}
"""The last known cross leverage by market: orders must carry it."""
leverage_lock = asyncio.Lock()
"""Keeps a slow read from storing the leverage of before a change."""


async def leverage(market_id: str) -> Decimal:
  """The account's cross leverage on one market, read afresh."""
  async with leverage_lock:
    settings = await client.derivatives.leverage_settings(
      market_id, margin_mode='CROSS'
    )
    leverages[market_id] = current_leverage(market_id, settings)
    return leverages[market_id]


async def available_notional(market_id: str) -> Decimal:
  """What the free collateral can still open."""
  pool = await perp_collateral(market_id)
  return pool.free_collateral * await leverage(market_id)


await leverage(PERP), await available_notional(PERP)

# %% [markdown]
# ## `set_leverage`
#
# `derivatives.update_leverage_settings`, always with the leverage, which the client leaves optional. The highest leverage comes from the market row. To confirm: whether it changes open positions, and whether fractions are accepted.


# %%
# not executed: no signed call allowed yet
# Changes the account: never run from a PoC.
async def set_leverage(market_id: str, leverage: Decimal):
  """Set the cross leverage of one market."""
  if (highest := listed[market_id].get('max_leverage')) is None:
    raise MissingData(
      'Bitstamp market without a highest leverage',
      market_id=market_id,
      field='max_leverage',
    )
  if not 1 <= leverage <= highest:
    raise ValueError(f'{market_id} leverage must be from 1 to {highest}')
  async with leverage_lock:
    leverages.pop(market_id, None)  # The next order reads what Bitstamp made of it.
    await client.derivatives.update_leverage_settings(
      market_id, margin_mode='CROSS', leverage=leverage
    )


await set_leverage(PERP, Decimal(1))

# %% [markdown]
# ## `open_orders`
#
# `orders.market_open_orders`. The reply can be 10 seconds old, so it only lists: no other mapping takes the state of an order from it. A triggered market order may have no price, which reads as zero.


# %%
# not executed: no signed call allowed yet
def parse_open(row: OpenOrder) -> OrderState:
  """A resting order; `amount` is what is left of it."""
  return OrderState(
    id=row['id'],
    price=row.get('price') or Decimal(0),
    qty=signed(row['amount_at_create'], row['type']),
    filled_qty=signed(row['amount_at_create'] - row['amount'], row['type']),
    active=True,
    details=row,
  )


async def open_orders(market_id: str) -> list[OrderState]:
  """The resting orders of one market."""
  symbol = listed[market_id]['market_symbol']
  return [parse_open(row) for row in await client.orders.market_open_orders(symbol)]


{m: await open_orders(m) for m in MARKETS}

# %% [markdown]
# ## `query_order`
#
# `orders.order_status` has the state and the executions, but not the order's price or size. Those come from the open orders or, once closed, from the `order_created` event of `orders.account_order_data`, which covers the last 24 hours. Later events do not serve: their price can be that of an execution. When neither has the order, `MissingData`; also when the executions of an order and what remains do not add up to its size. An implementation would first remember the orders it placed.
#
# Seen on a real account: an unknown order is HTTP 200 with code `404.002`, an execution names its amounts after the currencies (`btc`, `usd`), and an order canceled without a fill keeps its whole size in `amount_remaining`. To confirm: whether executions can arrive after the state, and what `amount_remaining` is on a partly filled order that was canceled: if it is `0`, the check refuses it.


# %%
# not executed: no signed call allowed yet
FINAL = {'Finished', 'Expired', 'Canceled'}
MARKET_SUBTYPES = {1, 2, 7}
"""Market orders, whose created event has no real price."""


def not_found(error: exceptions.ApiError) -> bool:
  """Whether Bitstamp says that the order does not exist. Not seen live: the text covers a
  reply without the code."""
  return error.code == '404.002' or 'order not found' in str(error).lower()


def executed(status: OrderStatus) -> Decimal:
  """The unsigned base amount of an order's executions."""
  if 'transactions' not in status:
    raise ValidationError(f'Bitstamp order {status["id"]} without executions')
  base = listed[status['market']]['base_currency'].lower()
  return sum(
    (abs(amount_of(row, base)) for row in status['transactions'] if row['type'] == 2),
    Decimal(0),
  )


async def price_and_qty(market_id: str, id: str) -> tuple[Decimal, Decimal]:
  """The price and signed size that an order was placed with."""
  for order in await open_orders(market_id):
    if order.id == id:
      return order.price, order.qty
  events = await client.orders.account_order_data(
    market=market_id, order_source='orderbook'
  )
  for event in events:
    data = event['data']
    if (
      event['event'] == 'order_created'
      and data['id_str'] == id
      and data.get('order_subtype') not in MARKET_SUBTYPES
    ):
      side = str(data['order_type'])
      return data['price_str'], signed(data['amount_at_create'], side)
  raise MissingData(
    f'Bitstamp no longer reports the price of order {id}',
    market_id=market_id,
    field='price',
  )


async def query_order(market_id: str, id: str) -> OrderState | None:
  """One order of this market, open or closed."""
  try:
    status = await client.orders.order_status({'id': id})
  except exceptions.ApiError as e:
    if not not_found(e):
      raise
  else:
    if status['market'] == market_id:
      price, qty = await price_and_qty(market_id, id)
      filled, final = executed(status), status['status'] in FINAL
      if filled + status['amount_remaining'] != abs(qty):
        raise MissingData(
          f'The executions of Bitstamp order {id} do not add up',
          market_id=market_id,
          field='filled_qty',
        )
      return OrderState(
        id=id,
        price=price,
        qty=qty,
        filled_qty=signed(filled, status['type']),
        active=not final,
        details=status,
      )


{m: await query_order(m, '<order id>') for m in MARKETS}

# %% [markdown]
# ## `place_order` and `place_orders`
#
# `orders.buy_limit` and `orders.sell_limit`:
#
# - `POST_ONLY` is `moc_order`. `MARKET` is `ioc_order` at the caller's price, rounded to the tick in the caller's favour. Bitstamp's own market orders take no price.
# - A perpetual order must carry a margin mode and a leverage: cross, and the account's own leverage, so that an order does not change the setting.
# - A `client_order_id` always goes along. A caller must never use one twice: the lookup could take the older order for the new one. A `BadRequest` with Bitstamp's own code is `OrderRejected`; without one, the client raised it before sending, and it stands. Any other error that leaves the outcome open is looked up once by that ID, and the order is never sent again. If the lookup does not find it, the ID is logged and the original error stands.
# - The settings are `{'bitstamp': {'reduce_only': True}}`, for perpetuals only. Any other one, and any on spot, raises before anything is sent.
# - The account's leverage is read once and kept until `set_leverage`, not before each order. A change made elsewhere is not seen: an order would then carry the old one.
# - Code `400.019` says that the `client_order_id` exists already. It is not `OrderRejected`, because the first order may be open.
# - `confirm` reads the order until it is final. The fill counts only when executions plus `amount_remaining` equal the amount sent; otherwise `filled_qty` stays `None`.
#
# `place_orders` is the SDK default, one request per order. To confirm: whether an order's leverage changes the setting, how a post-only order that would cross is refused, whether a repeated `client_order_id` is, and what `amount_remaining` is on a partly filled order that was canceled.


# %%
# not executed: no signed call allowed yet
# Changes the account: never run from a PoC.
async def lookup(
  market_id: str, *, qty: Decimal, client_order_id: str, since: datetime
) -> OrderStatus | None:
  """The order sent, if one lookup finds it. An older order with the same ID is not it."""
  with suppress(exceptions.Error):
    status = await client.orders.order_status({'client_order_id': client_order_id})
    if (
      status['market'] == market_id
      and (status['type'] == '0') == (qty > 0)
      and status['datetime'] >= since
    ):
      return status


DUPLICATE_ID = '400.019'
"""The code for a `client_order_id` that exists already."""


def reduce_only(settings: Mapping[str, Mapping[str, object]], *, perp: bool) -> bool:
  """The one setting supported; anything else raises, before an order is sent."""
  bitstamp = settings.get('bitstamp', {})
  if unknown := bitstamp.keys() - ({'reduce_only'} if perp else set()):
    raise ValueError(f'Bitstamp settings not supported here: {sorted(unknown)}')
  value = bitstamp.get('reduce_only', False)
  if not isinstance(value, bool):
    raise ValueError(f'reduce_only must be a bool, got {value!r}')
  return value


def qty_and_price(row: MarketInfo, order: Order) -> tuple[Decimal, Decimal]:
  """The signed size and the price to send, checked."""
  qty, price = Decimal(order['qty']), Decimal(order['price'])
  if not qty.is_finite() or qty == 0:
    raise ValueError(f'Invalid order quantity: {qty}')
  if not price.is_finite() or price <= 0:
    raise ValueError(f'Invalid order price: {price}')
  if order['type'] == 'MARKET':
    tick = row.get('tick_size', Decimal(1).scaleb(-row['counter_decimals']))
    rounding = ROUND_FLOOR if qty > 0 else ROUND_CEILING
    price = (price / tick).to_integral_value(rounding) * tick
  return qty, price


async def place_order(
  market_id: str,
  order: Order,
  *,
  settings: Mapping[str, Mapping[str, object]] = {},
  confirm: timedelta | None = None,
) -> OrderResponse:
  """Place one order."""
  row = listed[market_id]
  perp = row['market_type'] == 'PERPETUAL'
  reduce = reduce_only(settings, perp=perp)
  qty, price = qty_and_price(row, order)
  order_leverage = None
  if perp:
    order_leverage = leverages.get(market_id) or await leverage(market_id)
  client_order_id = order.get('client_order_id') or token_hex(16)
  # Bitstamp's clock may differ, and it dates orders in whole seconds.
  since = datetime.now(timezone.utc) - timedelta(minutes=1)
  send = client.orders.buy_limit if qty > 0 else client.orders.sell_limit
  try:
    placed = await send(
      market_symbol=row['market_symbol'],
      price=price,
      amount=abs(qty),
      client_order_id=client_order_id,
      ioc_order=True if order['type'] == 'MARKET' else None,
      moc_order=True if order['type'] == 'POST_ONLY' else None,
      margin_mode='CROSS' if perp else None,
      leverage=order_leverage,
      reduce_only=reduce or None,
    )
    response = OrderResponse(id=placed['id'], details=placed)
  except exceptions.BadRequest as e:
    if e.code is None or e.code == DUPLICATE_ID:
      raise  # Refused by the client before sending, or an earlier order has the ID.
    raise OrderRejected(*e.args) from e
  except (exceptions.AuthError, exceptions.RateLimited):
    raise
  except exceptions.Error as e:
    if isinstance(e, exceptions.NetworkError) and e.sent is False:
      raise
    status = await lookup(
      market_id, qty=qty, client_order_id=client_order_id, since=since
    )
    if status is None:
      logger.warning('Order %s on %s may exist', client_order_id, market_id)
      raise
    response = OrderResponse(id=str(status['id']), details=status)

  async def fill() -> Decimal | None:
    """The total fill, once the order is final and its executions add up."""
    status = await client.orders.order_status({'id': response.id})
    if status['status'] in FINAL:
      filled = executed(status)
      if filled + status['amount_remaining'] == abs(qty):
        return filled

  return await wait_final(response, fill, confirm)


await place_order(SPOT, {'type': 'POST_ONLY', 'qty': '0.001', 'price': '10000'})

# %% [markdown]
# ## `cancel_order` and `cancel_orders`
#
# `orders.cancel_order`. `Cancel pending` is an answer and not an error, but the order may still fill. `cancel_orders` is the SDK default, one request per order. To confirm: how canceling an unknown order is refused.


# %%
# not executed: no signed call allowed yet
# Changes the account: never run from a PoC.
async def cancel_order(id: str) -> CanceledOrder:
  """Cancel one order. Bitstamp takes no market here."""
  try:
    return await client.orders.cancel_order({'id': id})
  except exceptions.ApiError as e:
    if not_found(e):
      raise OrderNotFound(*e.args) from e
    raise


await cancel_order('<order id>')

# %% [markdown]
# ## `replace_order` and `replace_orders`
#
# Cancel, then place. A pending cancel raises before placing, or both orders could rest. `orders.replace_order` does it in one step, but three things must be known first: whether its amount counts what was already executed, whether post-only is kept, and whether the old order survives a refusal. `replace_orders` is the SDK default.


# %%
# not executed: no signed call allowed yet
# Changes the account: never run from a PoC.
async def replace_order(
  market_id: str,
  id: str,
  order: Order,
  *,
  settings: Mapping[str, Mapping[str, object]] = {},
) -> OrderResponse:
  """Replace one resting order."""
  # Before cancelling: what is refused here must leave the old order in place.
  row = listed[market_id]
  perp = row['market_type'] == 'PERPETUAL'
  reduce_only(settings, perp=perp)
  qty_and_price(row, order)
  if perp and market_id not in leverages:
    await leverage(market_id)
  with suppress(OrderNotFound):
    canceled = await cancel_order(id)
    if canceled['status'] != 'Canceled':
      raise ApiError(f'Bitstamp has not cancelled order {id}: {canceled["status"]}')
  return await place_order(market_id, order, settings=settings)


await replace_order(
  SPOT, '<order id>', {'type': 'POST_ONLY', 'qty': '0.001', 'price': '10000'}
)

# %% [markdown]
# ## `cancel_open_orders`
#
# `orders.cancel_market_orders`. The SDK default would list the open orders first, and that list can miss new ones. To confirm: the reply when nothing is open.


# %%
# not executed: no signed call allowed yet
# Changes the account: never run from a PoC.
async def cancel_open_orders(market_id: str) -> CanceledOrders:
  """Cancel every order of one market."""
  symbol = listed[market_id]['market_symbol']
  result = await client.orders.cancel_market_orders(symbol)
  if not result['success']:
    raise ApiError('Bitstamp left orders open', result)
  return result


{m: await cancel_open_orders(m) for m in MARKETS}

# %% [markdown]
# ## `trades_history`
#
# Not mapped to `Trade` yet: no documented field, and none in the spot fills of a real account, says whether a fill was maker or taker, and `Trade.maker` is required. The cell reads the fills with every other field, to compare them with a real one:
#
# - Spot: `account.transactions.market_user_transactions_paged`, type `2`. Amounts are named after the currencies and signed; the price is named after the market. Time filters only reach 30 days back, so none is sent. The fee's currency is not named. A fill against oneself raises, as below.
# - Perpetuals: `derivatives.market_trade_history`, oldest first, continued with `after_id`. A fill against oneself has the side `SELF`, which does not say its direction: it raises.
#
# The client keeps undeclared fields of spot rows, but drops those of perpetual fills.


# %%
# not executed: no signed call allowed yet
async def spot_fills(market_id: str) -> list[dict[str, object]]:
  """Spot fills from `start` to `end`, as the fields of `Trade` without `maker`."""
  row = listed[market_id]
  base, quote = row['base_currency'].lower(), row['counter_currency'].lower()
  pages = client.account.transactions.market_user_transactions_paged(
    row['market_symbol'], limit=1000
  )
  fills = await newest_first(
    pages, key=lambda fill: fill['id'], time=lambda fill: fill['datetime']
  )
  fills = [fill for fill in fills if fill['type'] == '2']
  if own := [fill['id'] for fill in fills if fill.get('self_trade')]:
    raise NotImplementedError(f'Bitstamp fills against oneself: {own}')
  return [
    {
      'id': str(fill['id']),
      'order_id': str(order_id) if (order_id := fill.get('order_id')) else None,
      'price': amount_of(fill, f'{base}_{quote}'),
      'qty': amount_of(fill, base),
      'time': fill['datetime'],
      'details': fill,
    }
    for fill in fills
  ]


async def perp_fills(market_id: str) -> list[dict[str, object]]:
  """Perpetual fills from `start` to `end`, as the fields of `Trade` without `maker`."""
  symbol = listed[market_id]['market_symbol']
  rows: dict[str, DerivativesTrade] = {}
  page = await client.derivatives.market_trade_history(
    market_symbol=symbol, since_timestamp=start, sort='asc', limit=1000
  )
  while new := {row['trade_id']: row for row in page if row['trade_id'] not in rows}:
    rows.update(new)
    page = await client.derivatives.market_trade_history(
      market_symbol=symbol, after_id=page[-1]['trade_id'], sort='asc', limit=1000
    )
  return [
    {
      'id': fill['trade_id'],
      'order_id': fill['order_id'],
      'price': fill['price'],
      'qty': signed(fill['amount'], fill['side']),
      'time': fill['datetime'],
      'fee': Trade.Fee(
        amount=fill['fee'] + fill.get('liquidation_fee', Decimal(0)),
        asset=fill['fee_currency'].upper(),
      ),
      'details': fill,
    }
    for fill in rows.values()
    if start <= fill['datetime'] <= end
  ]


await spot_fills(SPOT), await perp_fills(PERP)

# %% [markdown]
# ## `trades_stream`
#
# `streams.private.my_trades` does not say maker or taker either, but the public `live_trades` has the taker's side: a fill was maker when its own side is the other one. The public channel opens first and keeps its trades until the private one asks for them. A fill without its public trade after 10 seconds raises. The channel does not name the fee's currency, so the fee stays in `details`.
#
# To confirm: that both channels use the same trade ID, and whether fills against oneself reach `my_trades`.


# %%
# not executed: no signed call allowed yet
async def trades_stream(market_id: str) -> AsyncIterator[Trade]:
  """The account's fills in one market, as they happen."""
  symbol = listed[market_id]['market_symbol']
  async with (
    client.streams.public.live_trades(symbol) as public,
    client.streams.private.my_trades(symbol) as private,
  ):
    messages = aiter(public)
    trades: dict[int, LiveTrade] = {}
    async for message in private:
      fill = message['data']
      async with asyncio.timeout(10):
        while fill['id'] not in trades:
          trade = (await anext(messages))['data']
          trades[trade['id']] = trade
      qty = signed(fill['amount'], fill['side'])
      taker_buys = trades.pop(fill['id'])['type'] == 0
      yield Trade(
        id=str(fill['id']),
        order_id=str(fill['order_id']),
        client_order_id=fill.get('client_order_id'),
        price=fill['price'],
        qty=qty,
        time=fill['microtimestamp'],
        maker=taker_buys != (qty > 0),
        details=fill,
      )


async for trade in trades_stream(SPOT):
  print(trade)
  break

# %% [markdown]
# ## `funding_payments`
#
# `derivatives.position_settlement_transactions_paged`, the `pnl_component_funding` of each settlement. A payment is therefore what one settlement paid, which may add up several funding charges; what has accrued since the last one is not there. One transaction may settle several positions, so a row is identified by both IDs. To confirm, with a position held through a settlement: the sign, and how often positions settle.


# %%
# not executed: no signed call allowed yet
async def funding_payments(market_id: str | None) -> list[ExchangeFundingPayment]:
  """Funding settled from `start` to `end`, in one market or in all."""
  settlements = await newest_first(
    client.derivatives.position_settlement_transactions_paged(limit=1000),
    key=lambda row: (row['transaction_id'], row['position_id']),
    time=lambda row: row['settlement_time'],
  )
  payments: list[ExchangeFundingPayment] = []
  for row in settlements:
    market = row['market']
    if market_id in (None, market) and row['pnl_component_funding']:
      if row['pnl_currency'].upper() != listed[market]['counter_currency']:
        raise NotImplementedError(f'{market} settles outside its quote currency')
      payments.append(
        ExchangeFundingPayment(
          amount=row['pnl_component_funding'],
          time=row['settlement_time'],
          market_id=market,
        )
      )
  return payments


await funding_payments(PERP), await funding_payments(None)

# %% [markdown]
# ## Coverage
#
# Status is one of `verified` (executed live, real data), `empty` (executed live, nothing to show on this account), `blocked` (a typed-client issue in `typed-client-issues.md`), `not supported` (the venue has no such data) or `not attempted`.
#
# | method | status | note |
# |---|---|---|
# | `fees` | not attempted | the request ran on spot: percentages |
# | `balances`, `SpotExchange.balance` | not attempted | the request ran: codes in lower case; still open is what `total` includes |
# | `delta`, `position`, `collateral` | not attempted | SDK defaults over `balances`, `perp_position` and `perp_collateral` |
# | `hold`, `SpotMarket.collateral_ids` | not attempted | SDK defaults; on spot they need `rules`, see `public.py` |
# | `perp_position` | not attempted | needs an open position: unit and sign of `size` |
# | `perp_collateral` | not attempted | needs an open position: what the margin figures include |
# | `collateral_id` | not attempted | `<account>:perp`; comes with `perp_collateral` |
# | `leverage`, `available_notional` | not attempted | no signed call yet; are unset markets listed? |
# | `set_leverage` | not attempted | changes the account |
# | `remaining_position_limit` | not attempted | SDK default, unknown: Bitstamp publishes margin tiers, but not that it refuses a larger position |
# | `open_orders` | not attempted | the request ran on spot, with no order resting |
# | `query_order` | not attempted | the requests ran on spot: an unknown order is code `404.002` with HTTP status 200, and amounts are named after the currencies in lower case. The events of an order were missing in the second it was placed |
# | `place_order`, `place_orders` | not attempted | changes the account; perpetuals also carry a leverage. Post-only and immediate-or-cancel orders ran on spot |
# | `cancel_order`, `cancel_orders`, `cancel_open_orders` | not attempted | changes the account |
# | `replace_order`, `replace_orders` | not attempted | changes the account; cancel then place |
# | `trades_history` | not attempted | no field for `Trade.maker`, documented or seen on spot |
# | `trades_stream` | not attempted | subscribing was accepted, no message seen; needs a fill, and the same trade ID in both channels |
# | `funding_payments` | not attempted | needs a position held through a settlement: the sign |
# | `volume_quota` | not attempted | SDK default, `None`: Bitstamp's request limits do not grow with volume |
# | `Exchange.trades_history` without a market | not supported | `derivatives.trade_history` documents an error without a market or an order |
# | `cancel_all_after` | not supported | no cancel-all timer |
# | `interest_payments` | not supported | no borrow interest |

# %% [markdown]
# ## Catalogue
#
# Every asset the balances returned, minus what the catalogue translates for this platform; `public.py` does the markets. Anything listed is a catalogue addition to make, not something to rename here: the SDK emits venue-native IDs and the catalogue maps them.

# %%
# not executed: no signed call allowed yet
from sdk_dev.catalogue import Ids, gap, load_catalogue

ids = Ids(assets=set(await account_balances()))
gap('bitstamp', ids, load_catalogue())
