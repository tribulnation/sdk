# %% [markdown]
# # Phoenix `market` PoC: account reads
#
# The account half of the SDK `market` surface over `typed_phoenix`, one method per cell. The rules, and how a typed-client issue is reported in `typed-client-issues.md`, are in `.agents/skills/sdk-poc/SKILL.md`.
#
# Phoenix serves any wallet's account without a login, so the cells read three public traders: `HOLDER` holds positions and resting orders, `BOT` trades often, and `MAKER` puts its own ids on its orders. Their addresses come from the environment: `PHOENIX_HOLDER`, `PHOENIX_BOT`, `PHOENIX_MAKER` and, for the stream, `PHOENIX_STREAMED`.
#
# A wallet has one trader account with subaccounts: 0 is cross margin, each other one is an isolated position with its own money. This surface is subaccount 0 only, which is also the only one the orders go to; the report lists them all.

# %%
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing_extensions import (
  AsyncGenerator,
  AsyncIterable,
  Awaitable,
  Callable,
  Mapping,
  Sequence,
  TypeVar,
)
import asyncio
import os
import re

from solders.keypair import Keypair

from tribulnation.sdk.market import (
  Fees,
  OrderState,
  PerpCollateral,
  PerpPosition,
  Trade,
)
from tribulnation.sdk.market.types.funding import ExchangeFundingPayment
from tribulnation.sdk.market.types.trades import ExchangeTrade
from typed_phoenix import BadRequest, Phoenix, RateLimited
from typed_phoenix.schemas import (
  ExchangeMarket,
  OrderV2,
  SubaccountState,
  Trade as TradeRow,
)
from typed_phoenix.streams.trader_state import TraderFill

client = Phoenix.new(public=True)
"""Public: reads no credentials."""

HOLDER = os.environ['PHOENIX_HOLDER']
BOT = os.environ['PHOENIX_BOT']
MAKER = os.environ['PHOENIX_MAKER']
NOBODY = str(Keypair().pubkey())
"""A wallet that never used Phoenix."""

T = TypeVar('T')


async def patient(read: Callable[[], Awaitable[T]]) -> T:
  """One read, waiting as long as Phoenix asks each time it answers 429."""
  while True:
    try:
      return await read()
    except RateLimited as exc:
      await asyncio.sleep((exc.args[-1] or 1) + 1)


def never_seen(exc: BadRequest) -> bool:
  """Whether the histories refused a wallet because Phoenix does not know it."""
  return exc.args[0] == 404


end = datetime.now(timezone.utc)

# %% [markdown]
# ## Surface
#
# Every endpoint the mapping uses.

# %%
from sdk_dev.surface import surface

print(
  surface(
    'typed_phoenix',
    'Phoenix',
    grep=r'^trader\.(state|trades_v2|orders_v2|order_history|funding_history)(\(|$)|^streams\.trader_state|^exchange\.(get|latest_stats)\(',
  )
)

# %% [markdown]
# ## Order ids
#
# Phoenix has no single order id. What names a resting order, and cancels it, is its price together with its sequence number, so the id is `<price>:<sequence>`. An order that never rested has no sequence number: its id is the signature of its transaction.
#
# The sequence number comes in two forms. `state`, the events of a transaction and the cancel instruction use the book's own number, which counts down from 2**64 for a bid. `trades_v2`, `orders_v2` and `order_history` turn it round, so the same bid has a small number there. The id keeps the book's, and the histories are converted: a cancel with the other number would match nothing.
#
# An id is parsed whole and has to be written exactly as it was made. Anything else raises, so no id can widen a cancel.

# %%
BOOK = 2**64 - 1
RESTING = re.compile(r'(\d+(?:\.\d+)?):(\d{1,20})')


def order_id(price: Decimal, sequence: int) -> str:
  """The id of an order that rests or rested, from the book's sequence number."""
  return f'{price.normalize():f}:{sequence}'


def book_sequence(number: int, *, buy: bool) -> int:
  """The book's sequence number, from the one the histories give."""
  return BOOK - number if buy else number


def parse_id(id: str) -> tuple[Decimal, int]:
  """The price and sequence number of a resting order's id.

  Raises:
    ValueError: The id is not one `order_id` writes.
  """
  if match := RESTING.fullmatch(id):
    price, sequence = Decimal(match[1]), int(match[2])
    if price > 0 and 0 < sequence <= BOOK and order_id(price, sequence) == id:
      return price, sequence
  raise ValueError(f'{id!r} is not the id of a resting Phoenix order')


bad = [
  '',
  '0',
  ':',
  '10',
  '10:',
  ':5',
  '10:0',
  '0:5',
  '010:5',
  '10.0:5',
  '10:5 ',
  '-1:5',
]
bad += ['1e1:5', '10:05', f'10:{2**64}', '10:5:6', '*', 'NaN:1', '10:٥']
refused = 0
for id in bad:
  try:
    parse_id(id)
  except ValueError:
    refused += 1
(
  parse_id(order_id(Decimal('138.50'), 18446744073709462004)),
  f'{refused} of {len(bad)} malformed ids refused',
)

# %% [markdown]
# ## The account
#
# One call, `trader.state`, serves `open_orders`, `position`, `perp_position`, `fees`, `leverage`, `collateral` and `available_notional`, so the package reads it once for all of them. A wallet that Phoenix does not know answers an empty state.

# %%
listed: dict[str, ExchangeMarket] = {
  row['symbol']: row for row in (await patient(client.exchange.get))['markets']
}
stats = {
  row['symbol']: row for row in (await patient(client.exchange.latest_stats))['markets']
}


def step_size(symbol: str) -> Decimal:
  """The size step of a market."""
  return Decimal(1).scaleb(-listed[symbol]['baseLotsDecimals'])


async def cross(wallet: str) -> SubaccountState | None:
  """The cross-margin account of a wallet; `None` when it has none."""
  state = await patient(lambda: client.trader.state(wallet))
  for account in state['snapshot']['subaccounts']:
    if account['subaccountIndex'] == 0:
      return account


holder, bot, nobody = await cross(HOLDER), await cross(BOT), await cross(NOBODY)
{
  'positions': [len((a or {}).get('positions', [])) for a in (holder, bot, nobody)],
  'orders in': [len((a or {}).get('orders', [])) for a in (holder, bot, nobody)],
  'margin error': [(a or {}).get('marginError') for a in (holder, bot, nobody)],
}

# %% [markdown]
# ## `open_orders`
#
# From the state. The orders of one market come in several groups, so all are read. It has no client order id. Conditional orders (stop losses and take profits) are not resting and are left out.
#
# When an order fills in part on arrival and the rest goes to the book, the state describes the rest alone. So `arrived` adds what this process saw the order fill on arrival, in the receipt (`trading.py`). For an order of another process that part is not in the state, and `qty` and `filled_qty` are those of the rest, until the order ends.


# %%
def open_orders_of(
  account: SubaccountState | None, symbol: str, arrived: Mapping[str, Decimal] = {}
) -> list[OrderState]:
  """The resting orders of an account in a market.

  Args:
    account: The cross account.
    symbol: The market.
    arrived: The unsigned fill on arrival of the orders where it is known, by id.
  """
  step, orders = step_size(symbol), list[OrderState]()
  for group in (account or {}).get('orders', []):
    if group['symbol'] == symbol:
      for row in group['orders']:
        if not row.get('isConditionalOrder') and not row.get('isStopLoss'):
          sign = 1 if row['side'] == 'bid' else -1
          id = order_id(row['priceUsd'], int(row['orderSequenceNumber']))
          size = row['initialSizeLots'] * step + arrived.get(id, Decimal(0))
          left = row['sizeRemainingLots'] * step
          orders.append(
            OrderState(
              id=id,
              price=row['priceUsd'],
              qty=sign * size,
              filled_qty=sign * (size - left),
              active=True,
              details=row,
            )
          )
  return orders


async def open_orders(
  wallet: str, market_id: str, /, *, arrived: Mapping[str, Decimal] = {}
) -> Sequence[OrderState]:
  """The resting orders in a market."""
  return open_orders_of(await cross(wallet), market_id, arrived)


for symbol in ('SPCX', 'BTC', 'QQQ'):
  for order in (await open_orders(HOLDER, symbol))[:3]:
    print(symbol, order.id, order.price, order.qty, order.filled_qty)

# %% [markdown]
# ## `query_order`
#
# The state first: what rests is only there. Then `orders_v2`, which lists the orders that ended, with what was asked, what filled on arrival and what filled while resting. The total fill is the sum of both. `order_history` is not used: its sizes are those of the part that rested, so an order for 20,000 that filled 14,374 on arrival is one for 5,626 there. In this order an order that ends between both reads is not missed.
#
# An order whose id is a signature never rested; for that one the receipt answers, which needs a node (see `trading.py`). An order that has just ended can be missing for a moment while Phoenix indexes it.


# %%
def rested_id(order: OrderV2) -> str | None:
  """The id of an order that rested; `None` for one that did not."""
  if placed := order.get('placedOrder'):
    number = book_sequence(placed['orderSequenceNumber'], buy=placed['side'] == 'buy')
    return order_id(placed['price'], number)


def ended_order(id: str, row: OrderV2) -> OrderState | None:
  """An order that rested, whole; `None` while Phoenix does not say what became of it."""
  if rest := row.get('currentOrderState'):
    first = row.get('fillBeforePlacement')
    filled = rest['filledBaseQty'] + (first['totalBaseQtyFilled'] if first else 0)
    sign = 1 if rest['side'] == 'buy' else -1
    return OrderState(
      id=id,
      price=rest['price'],
      qty=sign * row['intended']['baseQty'],
      filled_qty=sign * filled,
      active=rest['orderStatus'] == 'active',
      details=row,
    )


async def query_order(
  wallet: str, market_id: str, /, id: str, *, arrived: Mapping[str, Decimal] = {}
) -> OrderState | None:
  """An order that rests or rested."""
  parse_id(id)
  for order in await open_orders(wallet, market_id, arrived=arrived):
    if order.id == id:
      return order
  cursor = None
  while True:
    page = await patient(
      lambda: client.trader.orders_v2(
        user_pubkey=wallet, market_symbol=market_id, limit=100, cursor=cursor
      )
    )
    for row in page['data']:
      if rested_id(row) == id:
        return ended_order(id, row)
    if (cursor := page.get('nextCursor')) is None:
      return


resting = (await open_orders(HOLDER, 'SPCX'))[0]
ended = [
  await query_order(HOLDER, symbol, order_id(Decimal(price), sequence))
  for symbol, price, sequence in (
    ('ANSEM', '0.01365', 192228),
    ('SPCX', '133', 348516),
    ('QQQ', '673.9', 2804),
    ('BTC', '47180', book_sequence(76227294, buy=True)),
    ('QQQ', '674', 9),
  )
]
print(await query_order(HOLDER, 'SPCX', resting.id))
print(await query_order(HOLDER, 'SPCX', resting.id, arrived={resting.id: Decimal(2)}))
[order and (order.id, order.qty, order.filled_qty, order.active) for order in ended]

# %% [markdown]
# ## The two sequence numbers
#
# A bid of `MAKER` in both forms: what the state shows now, and what `order_history` shows of its last bids. `MAKER` replaces its orders all the time, so both are close once converted.

# %%
resting_bids = {
  (group['symbol'], int(row['orderSequenceNumber']))
  for group in (await cross(MAKER) or {}).get('orders', [])
  for row in group['orders']
  if row['side'] == 'bid'
}
symbol, number = next(iter(resting_bids))
past = await patient(
  lambda: client.trader.order_history(authority=MAKER, market_symbol=symbol, limit=20)
)
numbers = [row['orderSequenceNumber'] for row in past['data'] if row['side'] == 'bid']
{'state': number, 'converted': BOOK - number, 'history': numbers[:2]}

# %% [markdown]
# ## `trades_history`
#
# `trader.trades_v2`: every fill, newest first, with a cursor and no time filter, so it is read back to `start`. `baseLotsDelta` is in units of the asset and already signed; `subaccount_index=0` leaves the isolated accounts out.
#
# Which order a fill belongs to depends on the side:
#
# 1. A maker fill names its own order: `orderSequenceNumber`, with its price.
# 2. A taker fill can carry an `orderSequenceNumber` too, but it is the counterparty's. Using it would name somebody else's order.
#
# The price of a fill has rounding noise in its last digits (`676.1500000000001` on an order at 676.15), so it is rounded to 12 digits. Without that, more than half of the maker fills of `HOLDER` get the id of an order that does not exist. A price that is an average of several fills stays off the tick, as it should.
#
# A taker fill is looked up in `orders_v2`, by slot, transaction and instruction: that row says whether the rest of the order went to the book, and has the client order id. An order still resting is not in `orders_v2`, and then the ids stay `None`. That list is sorted by when an order ended, never before its last fill, so reading both lists back together misses none.


# %%
def clean(price: Decimal) -> Decimal:
  """A price of a fill without its rounding noise, such as `676.1500000000001`."""
  return round(price, 11 - price.adjusted()).normalize()


Place = tuple[int, int, int]
"""Where in the chain an instruction ran: slot, transaction and instruction."""


def place_of(row: OrderV2 | TradeRow) -> Place:
  """Where the instruction of a row ran."""
  return row['slot'], row['slotIndex'], row['instructionIndex']


def client_order_id_of(order: OrderV2 | None) -> str | None:
  """The caller's own id, 32 hexadecimal digits."""
  if order is not None and (intended := order.get('intended')):
    return intended.get('clientOrderId')


def parse_trade(
  row: TradeRow,
  taken: Mapping[Place, OrderV2],
  rested: Mapping[str, OrderV2],
) -> ExchangeTrade:
  """A fill.

  Args:
    row: The fill.
    taken: Orders by the instruction that placed them.
    rested: Orders by id, those that rested.
  """
  qty, maker, price = (
    row['baseLotsDelta'],
    row['liquidity'] == 'maker',
    clean(row['price']),
  )
  id = order = None
  if maker:
    if (number := row.get('orderSequenceNumber')) is not None:
      id = order_id(price, book_sequence(number, buy=qty > 0))
      order = rested.get(id)
  elif (order := taken.get(place_of(row))) is not None:
    id = rested_id(order) or row.get('signature')
  return ExchangeTrade(
    id=row.get('fillId'),
    order_id=id,
    client_order_id=client_order_id_of(order),
    price=price,
    qty=qty,
    time=row['timestamp'],
    maker=maker,
    fee=Trade.Fee(amount=row['fees'], asset='USDC'),
    details=row,
    market_id=row['marketSymbol'],
  )


def ended_at(order: OrderV2) -> datetime:
  """When an order ended, which `orders_v2` sorts by."""
  times = [order['createdAt']]
  if state := order.get('currentOrderState'):
    ends = (state.get('cancelledAt'), state.get('lastFillAt'))
    times += [time for time in ends if time is not None]
  return max(times)


@dataclass
class EndedOrders:
  """The ended orders of a wallet, read back only as far as they are needed."""

  wallet: str
  symbol: str | None
  taken: dict[Place, OrderV2] = field(default_factory=dict[Place, OrderV2])
  """By the instruction that placed them."""
  rested: dict[str, OrderV2] = field(default_factory=dict[str, OrderV2])
  """Those that rested, by id."""
  oldest: datetime | None = None
  cursor: str | None = None
  done: bool = False

  async def back_to(self, start: datetime):
    """Read the orders that ended since `start`."""
    while not self.done and (self.oldest is None or self.oldest >= start):
      page = await patient(
        lambda: client.trader.orders_v2(
          user_pubkey=self.wallet,
          market_symbol=self.symbol,
          limit=100,
          cursor=self.cursor,
        )
      )
      for order in page['data']:
        self.oldest = ended_at(order)
        self.taken[place_of(order)] = order
        if id := rested_id(order):
          self.rested[id] = order
      self.cursor = page.get('nextCursor')
      self.done = self.cursor is None or not page['data']


async def trades_history(
  wallet: str, market_id: str | None, /, start: datetime, end: datetime
) -> AsyncIterable[Sequence[ExchangeTrade]]:
  """Fills with `start <= time <= end`, newest first."""
  orders, cursor = EndedOrders(wallet, market_id), None
  while True:
    try:
      page = await patient(
        lambda: client.trader.trades_v2(
          user_pubkey=wallet,
          trader_pda_index=0,
          subaccount_index=0,
          market_symbol=market_id,
          limit=100,
          cursor=cursor,
        )
      )
    except BadRequest as exc:
      if never_seen(exc):
        return
      raise
    rows = [row for row in page['data'] if start <= row['timestamp'] <= end]
    if rows:
      await orders.back_to(rows[-1]['timestamp'])
      yield [parse_trade(row, orders.taken, orders.rested) for row in rows]
    cursor = page.get('nextCursor')
    if cursor is None or not page['data'] or page['data'][-1]['timestamp'] < start:
      return


async def recent(wallet: str, symbol: str | None, days: float) -> list[ExchangeTrade]:
  """The fills of the last days."""
  pages = trades_history(wallet, symbol, end - timedelta(days=days), end)
  return [trade async for page in pages for trade in page]


async def ids_of(wallet: str, days: float) -> set[str]:
  """The ids of the orders of a wallet that rested and ended."""
  orders = EndedOrders(wallet, None)
  await orders.back_to(end - timedelta(days=days))
  return set(orders.rested)


fills = {'holder': await recent(HOLDER, None, 14), 'bot': await recent(BOT, None, 1)}
found = {'holder': await ids_of(HOLDER, 14), 'bot': await ids_of(BOT, 1)}
for name, trades in fills.items():
  counterparty = sum(
    not t.maker and t.details.get('orderSequenceNumber') is not None for t in trades
  )
  print(
    name,
    len(trades),
    'makers:',
    sum(t.maker for t in trades),
    'with an order id:',
    sum(t.order_id is not None for t in trades),
    "takers that carry the counterparty's number:",
    counterparty,
    'makers whose order is found, at the same price:',
    sum(t.maker and t.order_id in found[name] for t in trades),
  )
print('nobody', await recent(NOBODY, None, 1))
for t in (fills['holder'][0], fills['bot'][0]):
  print(t.time, t.market_id, t.qty, '@', t.price, t.maker, t.fee, t.order_id)

# %% [markdown]
# ## Client order ids
#
# The caller's id is a 128-bit number on the chain. The API writes its 16 bytes in hexadecimal, lowest first. So a `client_order_id` is 32 hexadecimal digits, sent as `int.from_bytes(..., 'little')`, and the history gives back the same text. `MAKER` puts one on every order.


# %%
def client_number(client_order_id: str) -> int:
  """The number an order carries for a client order id.

  Raises:
    ValueError: It is not 32 lowercase hexadecimal digits, or is all zeros, which is none.
  """
  if not re.fullmatch(r'[0-9a-f]{32}', client_order_id):
    raise ValueError('A Phoenix client order id is 32 lowercase hexadecimal digits')
  if number := int.from_bytes(bytes.fromhex(client_order_id), 'little'):
    return number
  raise ValueError('A Phoenix client order id cannot be all zeros')


answer = await patient(lambda: client.trader.orders_v2(user_pubkey=MAKER, limit=3))
[
  (id, client_number(id), rested_id(row))
  for row in answer['data']
  if (id := client_order_id_of(row))
]

# %% [markdown]
# ## `trades_stream`
#
# `streams.trader_state`: a snapshot, then what changes; a new snapshot also comes every few seconds. New fills are in `tradeHistory` of a change, with the `fillId` the history has. A fill there names its transaction, not its order.
#
# So `order_id` and `client_order_id` are known for the taker fills of orders this process sent, by their signature, and `None` for the others. A dropped connection raises `NetworkError`, and fills made while it was down are not sent again: read them from `trades_history`.


# %%
def parse_fill(row: TraderFill) -> ExchangeTrade:
  """A fill of the stream, without its order."""
  return ExchangeTrade(
    id=row.get('fillId'),
    price=clean(row['price']),
    qty=row['baseQtyAfter'] - row['baseQtyBefore'],
    time=row['timestamp'],
    maker=row['liquidity'] == 'maker',
    fee=Trade.Fee(amount=row['fee'], asset='USDC'),
    details=row,
    market_id=row['market'],
  )


@asynccontextmanager
async def trades_stream(wallet: str) -> AsyncGenerator[AsyncIterable[ExchangeTrade]]:
  """The new fills of the cross account, in every market."""
  async with client.streams.trader_state(wallet, trader_pda_index=0) as messages:

    async def trades() -> AsyncIterable[ExchangeTrade]:
      """The fills of each change."""
      async for message in messages:
        if message['messageType'] == 'delta':
          for change in message['deltas']:
            if change['subaccountIndex'] == 0:
              for row in change.get('tradeHistory') or []:
                yield parse_fill(row)

    yield trades()


async def first(wallet: str, count: int) -> list[ExchangeTrade]:
  """The next fills of a wallet."""
  found = list[ExchangeTrade]()
  async with trades_stream(wallet) as stream:
    async for trade in stream:
      found.append(trade)
      if len(found) == count:
        break
  return found


STREAMED = os.environ['PHOENIX_STREAMED']
"""A wallet that trades several times a minute."""
try:
  live = await asyncio.wait_for(first(STREAMED, 2), 100)
except TimeoutError:
  live = []
live

# %% [markdown]
# ## A streamed fill and its history
#
# The same fills read back from the history: same `fillId`, price, size and fee.

# %%
await asyncio.sleep(5)
end = datetime.now(timezone.utc)
known = {t.id: t for t in await recent(STREAMED, None, 0.005)} if live else {}
(
  [
    (t.price, t.qty, t.maker, t.fee) == (k.price, k.qty, k.maker, k.fee)
    for t in live
    if (k := known.get(t.id))
  ],
  known and [(k.order_id, k.client_order_id) for k in known.values()][:2],
)

# %% [markdown]
# ## `position` and `perp_position`
#
# From the state. `liquidationPrice` is -1 when no price would liquidate the account.


# %%
def perp_position_of(account: SubaccountState | None, symbol: str) -> PerpPosition:
  """The position of an account in a market."""
  if account is not None:
    margins = (account.get('margin') or {}).get('positions') or {}
    for row in account.get('positions', []):
      if row['symbol'] == symbol and row['basePositionLots']:
        margin = margins.get(symbol)
        price = margin and margin['liquidationPrice']['ui']
        return PerpPosition(
          size=row['basePositionLots'] * step_size(symbol),
          entry_price=row['entryPriceUsd'],
          liquidation_price=price if price and price > 0 else None,
        )
  return PerpPosition()


(
  {
    symbol: perp_position_of(account, symbol)
    for account, symbol in ((holder, 'BTC'), (bot, 'AAPL'), (holder, 'ETH'))
  },
  perp_position_of(nobody, 'SOL'),
)

# %% [markdown]
# ## `fees`
#
# The market's rates times the account's own multipliers, which the state carries at its top. The rate that `HOLDER` really paid is checked against its last fills.


# %%
async def fees(wallet: str, market_id: str, /) -> Fees:
  """The rates of the account."""
  account = (await patient(lambda: client.trader.state(wallet)))['snapshot']
  row = listed[market_id]
  return Fees.symmetric(
    maker=row['makerFee'] * account['makerFeeOverrideMultiplier'],
    taker=row['takerFee'] * account['takerFeeOverrideMultiplier'],
  )


rates = await fees(HOLDER, 'BTC')
paid = {
  (t.market_id, 'maker' if t.maker else 'taker'): round(
    t.fee.amount / abs(t.qty * t.price), 7
  )
  for t in fills['holder']
  if t.fee and abs(t.qty * t.price) > 100
}
rates, paid

# %% [markdown]
# ## `collateral`, `perp_collateral` and `collateral_id`
#
# The margin of the cross account, worked out by Phoenix. The equity is `effectiveCollateral`, what liquidation is measured against: it discounts collateral that is not USDC, so it can be less than `portfolioValue`. `leverage` is the notional over the equity. One pool backs every market, so every market answers the same, and `collateral_id` is `<account>:perp`.


# %%
def perp_collateral_of(account: SubaccountState | None) -> PerpCollateral:
  """The cross margin of an account."""
  margin = (account or {}).get('margin')
  if margin is None:
    zero = Decimal(0)
    return PerpCollateral(
      equity=zero,
      free_collateral=zero,
      initial_margin=zero,
      maintenance_margin=zero,
      leverage=zero,
      margin_mode='cross',
    )
  equity, initial = margin['effectiveCollateral']['ui'], margin['initialMargin']['ui']
  notional = sum(
    (abs(p['positionValue']['ui']) for p in margin['positions'].values()), Decimal(0)
  )
  return PerpCollateral(
    equity=equity,
    free_collateral=max(equity - initial, Decimal(0)),
    initial_margin=initial,
    maintenance_margin=margin['maintenanceMargin']['ui'],
    leverage=notional / equity if equity > 0 else Decimal(0),
    margin_mode='cross',
  )


for account in (holder, bot, nobody):
  print(perp_collateral_of(account))

# %% [markdown]
# ## `leverage`, `available_notional` and `set_leverage`
#
# There is no leverage to set on Phoenix: a market gives the most leverage for the size of the position, by `leverageTiers`. `leverage` answers that of the tier the position is in; `available_notional` is the SDK's default, the free collateral times it; `set_leverage` is not supported.
#
# The initial margin that Phoenix reports for a position checks the tier.


# %%
def leverage_of(account: SubaccountState | None, symbol: str) -> Decimal:
  """The most leverage for the size of the position held."""
  size = abs(perp_position_of(account, symbol).size)
  tiers = sorted(listed[symbol]['leverageTiers'], key=lambda t: t['maxSizeBaseLots'])
  for tier in tiers:
    if size <= tier['maxSizeBaseLots'] * step_size(symbol):
      return tier['maxLeverage']
  return tiers[-1]['maxLeverage']


assert holder is not None
margins = (holder.get('margin') or {}).get('positions') or {}
used = {
  symbol: (
    leverage_of(holder, symbol),
    round(abs(m['positionValue']['ui']) / m['positionInitialMargin']['ui'], 3),
  )
  for symbol, m in margins.items()
  if m['positionInitialMargin']['ui']
}
free = perp_collateral_of(holder).free_collateral
used, {'available_notional in BTC': free * leverage_of(holder, 'BTC')}

# %% [markdown]
# ## `funding_payments`
#
# `trader.funding_history`: hourly, newest first, with a cursor and no time filter. `fundingPayment` is negative when paid, as in the SDK. It names the subaccount, so the isolated ones are left out.


# %%
async def funding_payments(
  wallet: str, market_id: str | None, /, start: datetime, end: datetime
) -> AsyncIterable[Sequence[ExchangeFundingPayment]]:
  """Payments with `start <= time <= end`, newest first."""
  cursor = None
  while True:
    try:
      page = await patient(
        lambda: client.trader.funding_history(
          authority=wallet,
          trader_pda_index=0,
          symbol=market_id,
          limit=100,
          cursor=cursor,
        )
      )
    except BadRequest as exc:
      if never_seen(exc):
        return
      raise
    yield [
      ExchangeFundingPayment(
        amount=row['fundingPayment'], time=row['timestamp'], market_id=row['symbol']
      )
      for row in page['events']
      if start <= row['timestamp'] <= end and row['subaccountIndex'] == 0
    ]
    cursor = page.get('nextCursor')
    if cursor is None or not page['events'] or page['events'][-1]['timestamp'] < start:
      return


paid_day = [
  p
  async for page in funding_payments(HOLDER, 'BTC', end - timedelta(days=5), end)
  for p in page
]
none = [p async for page in funding_payments(NOBODY, None, end, end) for p in page]
len(paid_day), sum((p.amount for p in paid_day), Decimal(0)), paid_day[:2], none

# %% [markdown]
# ## Coverage
#
# Status is one of `verified` (executed live, real data), `empty` (executed live, nothing to show), `blocked` (a typed-client issue), `not supported` (the venue has no such data) or `not attempted`.
#
# | method | status | note |
# |---|---|---|
# | `open_orders` | verified | no client order id; the fill on arrival only of orders this process sent |
# | `query_order` | verified | the state, then `orders_v2`, with the fill on arrival; a signature needs a node |
# | `trades_history` | verified | taker fills matched to their order in `orders_v2` |
# | `trades_stream` | verified | the order is known only for orders this process sent |
# | `position`, `perp_position` | verified | cross account only |
# | `fees` | verified | the market's rates times the account's multipliers |
# | `collateral`, `perp_collateral` | verified | one cross pool |
# | `collateral_id` | verified | the same for every market |
# | `leverage` | verified | the tier's, by the size of the position |
# | `available_notional` | verified | the SDK's default |
# | `set_leverage` | not supported | Phoenix has no such setting |
# | `funding_payments` | verified | hourly |

# %% [markdown]
# ## Catalogue
#
# Every id the verified methods returned, minus what the catalogue translates for this platform.

# %%
from sdk_dev.catalogue import Ids, gap, load_catalogue

returned = {f'perp:{t.market_id}' for trades in fills.values() for t in trades}
missing = gap('phoenix', Ids(perp_markets=returned, assets={'USDC'}), load_catalogue())
missing.assets, len(missing.perp_markets), len(returned)
