# %% [markdown]
# # ondo-perps `market` PoC
#
# Maps `typed_ondo_perps` onto the SDK `market` surface, one method per cell, each executed live. The rules, and how a typed-client issue is reported in `typed-client-issues.md`, are in `.agents/skills/sdk-poc/SKILL.md`.

# %%
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing_extensions import (
  Any,
  AsyncGenerator,
  AsyncIterable,
  Collection,
  Mapping,
  Sequence,
)

from dotenv import load_dotenv
from typed_ondo_perps import BadRequest, OndoPerps
from typed_ondo_perps.schemas import SpotFill, SpotLimitOrder, SpotOrderBook

from tribulnation.sdk.market import (
  Book,
  Candle,
  CandleInterval,
  Fees,
  Order,
  OrderResponse,
  OrderState,
  Rules,
  Settings,
  Ticker,
  Trade,
  candle_windows,
)
from tribulnation.sdk.core import OverflowPolicy
from tribulnation.sdk.util import to_decimal

load_dotenv()

client = OndoPerps.new(public=True)
sandbox = OndoPerps.new(sandbox=True)

MARKETS = ['TSLA-USDC', 'USDY-USDC']
TRADED = ['SLV-USDC']
"""Markets the sandbox account has traded."""


def parse_book(row: SpotOrderBook) -> Book:
  """A whole book, from REST or one stream update."""
  return Book(
    bids=[Book.Entry(price, size) for price, size in row['bids'] or []],
    asks=[Book.Entry(price, size) for price, size in row['asks'] or []],
    time=row['time'],
  )


def signed(qty: Decimal, side: str) -> Decimal:
  """An unsigned amount, negative for a sell."""
  return qty if side == 'buy' else -qty


def parse_trade(f: SpotFill) -> Trade:
  """One fill of the account."""
  return Trade(
    id=f['id'],
    order_id=f['orderId'],
    client_order_id=f.get('clientOrderId'),
    price=f['price'],
    qty=signed(f['size'], f['side']),
    time=f['time'],
    maker=f['isMaker'],
    details=f,
  )


end = datetime.now(timezone.utc)
start = end - timedelta(days=7)

# %% [markdown]
# ## Surface
#
# What the client exposes. Widen or narrow the filter until every endpoint the mapping below uses is listed here.

# %%
from sdk_dev.surface import surface

print(
  surface(
    'typed_ondo_perps',
    'OndoPerps',
    grep=r'orderbook|depth|book|ticker|price|funding|symbol|instrument|contract|order|fill|trade|position|balance',
  )
)


# %% [markdown]
# ## `markets`
#
# List available markets.


# %%
async def markets() -> Sequence[str]:
  rows = (await client.markets.list())['spot']['tradingPairs']
  return [row['market'] for row in rows or []]


await markets()


# %% [markdown]
# ## `depth`
#
# Fetch the market order book.


# %%
async def depth(
  market_id: str, /, *, levels: int | None = None, settings: Settings = {}
) -> Book:
  row = await client.spot.market_data.depth(market_id, depth=100)
  book = parse_book(row)
  return book if levels is None else book.limit(levels)


{market_id: await depth(market_id) for market_id in MARKETS}


# %% [markdown]
# ## `depth_stream`
#
# Subscribe to the market order book.


# %%
@asynccontextmanager
async def depth_stream(
  market_id: str,
  /,
  *,
  levels: int | None = None,
  queue_size: int = 1,
  overflow: OverflowPolicy = 'latest',
  settings: Settings = {},
) -> AsyncGenerator[AsyncIterable[Book]]:
  async with client.streams.spot_public.depth_book([market_id], limit=100) as stream:

    async def books() -> AsyncGenerator[Book]:
      async for update in stream:
        for row in update['data']:
          book = parse_book(row)
          yield book if levels is None else book.limit(levels)

    yield books()


async with depth_stream(MARKETS[0]) as stream:
  async for update in stream:
    print(update)
    break


# %% [markdown]
# ## `tickers`
#
# Fetch a ticker snapshot for many markets at once.


# %%
async def tickers(
  markets: Collection[str] | None = None,
  *,
  settings: Settings = {},
  ttl: timedelta | None = None,
) -> Mapping[str, Ticker]:
  rows = await client.spot.market_data.tickers()
  return {
    row['market']: Ticker(
      last=row['lastPrice'] or None,
      bid=row['bid'] or None,
      ask=row['ask'] or None,
      base_volume_24h=row['baseVolume'],
      quote_volume_24h=row['quoteVolume'],
    )
    for row in rows
    if markets is None or row['market'] in markets
  }


await tickers()


# %% [markdown]
# ## `volume_quota`
#
# Fetch the account's volume quota: how many more rate-limited actions the venue


# %%
# not executed: not supported, Ondo Perps publishes no volume quota


# %% [markdown]
# ## `rules`
#
# Fetch the market rules.


# %%
async def rules(market_id: str, /, *, refetch: bool = False) -> Rules:
  rows = (await client.markets.list())['spot']['tradingPairs']
  row = next(row for row in rows or [] if row['market'] == market_id)
  # The listing has the account's own fees when signed, so the schedule's lowest tier.
  tier = (await client.fees.tiers())['tiers'][0]['spotFees']
  rates = tier.get(market_id, tier['default'])
  return Rules(
    fee_asset=None,
    tick_size=row['quoteIncrement'],
    step_size=row['baseIncrement'],
    fees=Fees.symmetric(maker=rates['makerFee'], taker=rates['takerFee']),
    api=row['tradingState'] == 'TRADING' and not row.get('disabled', False),
    details=row,
  )


{market_id: await rules(market_id) for market_id in MARKETS}


# %% [markdown]
# ## `fees`
#
# Fetch the selected market's account rates without a standard-rate fallback.


# %%
async def fees(market_id: str, /, *, refetch: bool = False) -> Fees:
  row = (await sandbox.fees.account_tier())['spotFeesByMarket'][market_id]
  return Fees.symmetric(maker=row['makerFee'], taker=row['takerFee'])


{market_id: await fees(market_id) for market_id in MARKETS}


# %% [markdown]
# ## `candles`
#
# Fetch the market's historical trade candles.


# %%
async def candles(
  market_id: str, /, interval: CandleInterval, start: datetime, end: datetime
):
  widths: dict[CandleInterval, str] = {
    '1m': '1',
    '5m': '5',
    '15m': '15',
    '1h': '60',
    '4h': '240',
    '1d': '1D',
  }
  for lower, upper in candle_windows(start, end, interval, size=4999):
    found = await client.spot.market_data.history(
      symbol=market_id.replace('-', ''),
      resolution=widths[interval],
      from_=lower,
      to=upper,
    )
    opened = min(upper, datetime.now(timezone.utc))
    columns = [found.get(key, []) for key in ('t', 'o', 'h', 'l', 'c', 'v')]
    yield [
      Candle(
        time=time,
        open=Decimal(str(o)),
        high=Decimal(str(h)),
        low=Decimal(str(l)),
        close=Decimal(str(c)),
        volume=Decimal(str(v)),
      )
      for time, o, h, l, c, v in zip(*columns, strict=True)
      if lower <= time < opened and o
    ]


{
  market_id: [record async for record in candles(market_id, '1h', start, end)]
  for market_id in MARKETS
}


# %% [markdown]
# ## `query_order`
#
# Fetch the state of the order with the given ID.


# %%
async def query_order(market_id: str, /, id: str) -> OrderState | None:
  try:
    o = await sandbox.spot.trading.order(id)
  except BadRequest as exc:
    if exc.code == 'order_not_found':
      return None
    raise
  size = o.get('size')
  if o['market'] == market_id and size is not None:
    return OrderState(
      id=o['orderId'],
      price=o['price'],
      qty=signed(size, o['side']),
      filled_qty=signed(o['filledSize'], o['side']),
      active=o['status'] not in ('fullyfilled', 'canceled'),
      details=o,
    )


# not executed: needs an order id; run through the package
{market_id: await query_order(market_id, '<order id>') for market_id in MARKETS}


# %% [markdown]
# ## `open_orders`
#
# Fetch your currently open orders.


# %%
async def open_orders(market_id: str, /) -> Sequence[OrderState]:
  pages = sandbox.spot.trading.orders_paged(
    limit=1000, market=market_id, active_only=True
  )
  return [
    OrderState(
      id=o['orderId'],
      price=o['price'],
      qty=signed(o['size'], o['side']),
      filled_qty=signed(o['filledSize'], o['side']),
      active=True,
      details=o,
    )
    for o in await pages
  ]


{market_id: await open_orders(market_id) for market_id in TRADED}


# %% [markdown]
# ## `trades_history`
#
# Fetch personal fills for one market or the whole exchange.


# %%
async def trades_history(
  market_id: str | None, /, start: datetime, end: datetime
) -> AsyncIterable[Sequence[Trade]]:
  pages = sandbox.spot.trading.fills_paged(
    market=market_id, limit=1000, start_time=start, end_time=end
  )
  async for page in pages:
    yield [parse_trade(f) for f in page]


{
  market_id: [record async for record in trades_history(market_id, start, end)]
  for market_id in TRADED
}


# %% [markdown]
# ## `trades_stream`
#
# Subscribe to your real-time trades.


# %%
@asynccontextmanager
async def trades_stream(
  market_id: str,
  /,
  *,
  queue_size: int = 1000,
  overflow: OverflowPolicy = 'fail',
  settings: Settings = {},
) -> AsyncGenerator[AsyncIterable[Trade]]:
  async with sandbox.streams.spot_private.fills([market_id]) as stream:

    async def trades() -> AsyncGenerator[Trade]:
      async for update in stream:
        for f in update['data']:
          yield parse_trade(f)

    yield trades()


# not executed: needs a new fill; run through the package
async with trades_stream(MARKETS[0]) as stream:
  async for update in stream:
    print(update)
    break


# %% [markdown]
# ## `place_order`
#
# Place an order in the market.


# %%
async def place_order(
  market_id: str,
  /,
  order: Order,
  *,
  settings: Settings = {},
  confirm: timedelta | None = None,
) -> OrderResponse:
  qty = to_decimal(order['qty'])
  request = SpotLimitOrder(
    type='limit',
    market=market_id,
    side='buy' if qty > 0 else 'sell',
    price=to_decimal(order['price']),
    size=abs(qty),
    timeInForce='IOC' if order['type'] == 'MARKET' else 'GTC',
    postOnly=order['type'] == 'POST_ONLY',
  )
  client_order_id = order.get('client_order_id')
  if client_order_id is not None:
    request['clientOrderId'] = client_order_id
  row = await sandbox.spot.trading.place(request)
  return OrderResponse(id=row['orderId'], filled_qty=row['filledSize'], details=row)


# not executed: changes the account; run through the package
{
  market_id: await place_order(
    market_id, {'type': 'LIMIT', 'qty': Decimal('0'), 'price': Decimal('0')}
  )
  for market_id in MARKETS
}


# %% [markdown]
# ## `cancel_order`
#
# Cancel an order in the market.


# %%
async def cancel_order(market_id: str, /, id: str, *, settings: Settings = {}) -> Any:
  return await sandbox.spot.trading.cancel(id)


# not executed: changes the account; run through the package
{market_id: await cancel_order(market_id, '<order id>') for market_id in MARKETS}


# %% [markdown]
# ## `cancel_orders`
#
# Cancel multiple orders in the market.


# %%
async def cancel_orders(
  market_id: str, /, ids: Sequence[str], *, settings: Settings = {}
) -> Any:
  return await asyncio.gather(*[cancel_order(market_id, id) for id in ids])


# not executed: changes the account; run through the package
{market_id: await cancel_orders(market_id, ['<order id>']) for market_id in MARKETS}


# %% [markdown]
# ## `replace_order`
#
# Replace a resting order; see ``Market.replace_order``.


# %%
async def replace_order(
  market_id: str, /, id: str, order: Order, *, settings: Settings = {}
) -> OrderResponse:
  await cancel_order(market_id, id)
  return await place_order(market_id, order, settings=settings)


# not executed: changes the account; run through the package
{
  market_id: await replace_order(
    market_id,
    '<order id>',
    {'type': 'LIMIT', 'qty': Decimal('0'), 'price': Decimal('0')},
  )
  for market_id in MARKETS
}


# %% [markdown]
# ## `replace_orders`
#
# Replace several resting orders; see ``Market.replace_orders``.


# %%
async def replace_orders(
  market_id: str, /, orders: Sequence[tuple[str, Order]], *, settings: Settings = {}
) -> Sequence[OrderResponse | Exception]:
  async def one(id: str, order: Order) -> OrderResponse | Exception:
    try:
      return await replace_order(market_id, id, order, settings=settings)
    except Exception as exc:
      return exc

  return await asyncio.gather(*[one(id, order) for id, order in orders])


# not executed: changes the account; run through the package
{market_id: await replace_orders(market_id, []) for market_id in MARKETS}


# %% [markdown]
# ## `cancel_open_orders`
#
# Cancel all open orders in the market.


# %%
async def cancel_open_orders(market_id: str, /, *, settings: Settings = {}) -> Any:
  await sandbox.spot.trading.cancel_all(market_id)


# not executed: changes the account; run through the package
{market_id: await cancel_open_orders(market_id) for market_id in MARKETS}

# %% [markdown]
# ## Coverage
#
# Status is one of `verified` (executed live, real data), `empty` (executed live, nothing to show on this account), `blocked` (a typed-client issue, numbered in `typed-client-issues.md`), `not supported` (the venue has no such data) or `not attempted`.
#
# | method | status | note |
# |---|---|---|
# | `markets` | verified |  |
# | `depth` | verified | at most 100 levels a side |
# | `depth_stream` | verified | a whole book per message, up to 100 levels a side |
# | `tickers` | verified | no size at the best prices; a market without a quote has `None` |
# | `volume_quota` | not supported | no volume quota is published |
# | `rules` | verified | fees are the lowest tier's; the sandbox has no tiers |
# | `fees` | verified | run in the sandbox |
# | `candles` | verified | the TradingView call, which needs no API key; 5000 a request, both ends rounded outwards to a whole candle; periods without trades included, and candles not opened yet, which are left out |
# | `query_order` | verified | run through the package on the sandbox (2026-12-27) |
# | `open_orders` | empty | a resting order; seen through the package on the sandbox (2026-12-27) |
# | `trades_history` | verified | run in the sandbox |
# | `trades_stream` | verified | run through the package on the sandbox (2026-12-27) |
# | `place_order` | verified | always a limit order, `IOC` for `MARKET`; run through the package on the sandbox (2026-12-27) |
# | `cancel_order` | verified | run through the package on the sandbox (2026-12-27) |
# | `cancel_orders` | verified | run through the package on the sandbox (2026-12-27) |
# | `replace_order` | verified | cancel, then place: the account may not amend (`feature_disabled`); run through the package on the sandbox (2026-12-27) |
# | `replace_orders` | verified | run through the package on the sandbox (2026-12-27) |
# | `cancel_open_orders` | verified | one request; run through the package on the sandbox (2026-12-27) |

# %% [markdown]
# ## Catalogue
#
# Every ID the verified methods returned, minus what the catalogue translates for this platform. Anything listed is a catalogue addition to make, not something to rename here: the SDK emits venue-native IDs and the catalogue maps them.

# %%
from sdk_dev.catalogue import Ids, gap, load_catalogue

listed = await markets()
ids = Ids(spot_markets=set(listed))
gap('ondo-perps', ids, load_catalogue())
