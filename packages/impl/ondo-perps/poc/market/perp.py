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
from typed_ondo_perps.schemas import Fill, LimitOrder, OrderBook

from tribulnation.sdk.market import (
  Book,
  Candle,
  CandleInterval,
  Fees,
  FundingPayment,
  FundingRate,
  NextFunding,
  Order,
  OrderResponse,
  OrderState,
  PerpCollateral,
  PerpPosition,
  PerpStats,
  Position,
  RemainingPositionLimit,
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

MARKETS = ['BTC-USD.P', 'XAU-USD.P']
TRADED = ['ETH-USD.P', 'XRP-USD.P']
"""Markets the sandbox account has traded."""


def parse_book(row: OrderBook) -> Book:
  """A whole book, from REST or one stream update."""
  return Book(
    bids=[Book.Entry(price, size) for price, size in row['bids']],
    asks=[Book.Entry(price, size) for price, size in row['asks']],
    time=row['time'],
  )


def signed(qty: Decimal, side: str) -> Decimal:
  """An unsigned amount, negative for a sell."""
  return qty if side == 'buy' else -qty


def parse_trade(f: Fill) -> Trade:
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
POSITION_LIMIT_TTL = timedelta(seconds=30)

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
  rows = (await client.markets.list())['perps']['tradingPairs']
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
  row = await client.market_data.depth(market_id, depth=100)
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
  async with client.streams.public.depth_book([market_id], limit=100) as stream:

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
  rows = await client.market_data.contracts()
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
  rows = (await client.markets.list())['perps']['tradingPairs']
  row = next(row for row in rows if row['market'] == market_id)
  # The listing has the account's own fees when signed, so the schedule's lowest tier.
  tier = (await client.fees.tiers())['tiers'][0]['perpsFees']
  rates = tier.get(market_id, tier['default'])
  return Rules(
    fee_asset='USDC',
    tick_size=row['quoteIncrement'],
    step_size=row['baseIncrement'],
    fees=Fees.symmetric(maker=rates['makerFee'], taker=rates['takerFee']),
    api=row['tradingState'] == 'TRADING',
    details=row,
  )


{market_id: await rules(market_id) for market_id in MARKETS}


# %% [markdown]
# ## `fees`
#
# Fetch the selected market's account rates without a standard-rate fallback.


# %%
async def fees(market_id: str, /, *, refetch: bool = False) -> Fees:
  row = (await sandbox.fees.account_tier())['perpsFeesByMarket'][market_id]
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
    # Times are sent in whole seconds, and the candle opening at `to` is not.
    to = upper + timedelta(microseconds=-upper.microsecond % 1_000_000)
    found = await client.market_data.history(
      symbol=market_id.replace('-', ''),
      resolution=widths[interval],
      from_=lower,
      to=to,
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
    o = await sandbox.orders.get(id)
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
  pages = sandbox.orders.list_paged(1000, market=market_id, status='open')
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
    if 'size' in o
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
  pages = sandbox.fills.list_paged(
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
  async with sandbox.streams.private.fills([market_id]) as stream:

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
  request = LimitOrder(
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
  if 'ondo-perps' in settings and settings['ondo-perps'].get('reduce_only'):
    request['reduceOnly'] = True
  row = await sandbox.orders.create(request)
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
  return await sandbox.orders.cancel(id)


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
  await sandbox.orders.cancel_all(market_id)


# not executed: changes the account; run through the package
{market_id: await cancel_open_orders(market_id) for market_id in MARKETS}


# %% [markdown]
# ## `interest_payments`
#
# Fetch borrow interest charged for one market or the whole exchange.


# %%
# not executed: not supported, nothing is borrowed


# %% [markdown]
# ## `leverage`
#
# Fetch the leverage this account can open at on the selected market.


# %%
async def leverage(market_id: str, /, *, ttl: timedelta | None = None) -> Decimal:
  rows = await sandbox.positions.leverage(market_id)
  return next(row['leverage'] for row in rows if row['market'] == market_id)


{market_id: await leverage(market_id) for market_id in MARKETS}


# %% [markdown]
# ## `set_leverage`
#
# Set the account's leverage on a market.


# %%
async def set_leverage(market_id: str, /, leverage: Decimal):
  await sandbox.positions.set_leverage(market_id, leverage=str(leverage))


# not executed: changes the account; run through the package
{market_id: await set_leverage(market_id, Decimal('5')) for market_id in MARKETS}


# %% [markdown]
# ## `position`
#
# Fetch your open position in the market.


# %%
async def position(market_id: str, /, *, ttl: timedelta | None = None) -> Position:
  for p in await sandbox.positions.list():
    if p['market'] == market_id:
      sign = -1 if p['direction'] == 'short' else 1
      return Position(size=sign * p['netQuantity'])
  return Position()


{market_id: await position(market_id) for market_id in TRADED}


# %% [markdown]
# ## `collateral_id`
#
# The collateral ID funding new orders on a market; see `MarginMarket.collateral_id`.


# %%
async def collateral_id(market_id: str, /) -> str:
  return 'ondo-perps:perp'  # `<account>:perp`: a wallet apart from the spot one


{market_id: await collateral_id(market_id) for market_id in MARKETS}


# %% [markdown]
# ## `available_notional`
#
# Fetch the maximum notional position you can open right now: the free


# %%
async def available_notional(
  market_id: str, /, *, ttl: timedelta | None = None
) -> Decimal:
  free = (await sandbox.margin_account.balance())['availableMargin']
  return free * await leverage(market_id)


{market_id: await available_notional(market_id) for market_id in TRADED}


# %% [markdown]
# ## `remaining_position_limit`
#
# Fetch how much more position the venue lets the account open on a market, per


# %%
async def remaining_position_limit(
  market_id: str, /, *, ttl: timedelta | None = POSITION_LIMIT_TTL
) -> RemainingPositionLimit:
  raise NotImplementedError


# not executed: not mapped, no position came near a limit
{market_id: await remaining_position_limit(market_id) for market_id in MARKETS}


# %% [markdown]
# ## `index`
#
# Fetch the market index price.


# %%
async def index(market_id: str, /, *, settings: Settings = {}):
  return (await client.funding_rate.mark_prices())[market_id]['oraclePrice']


{market_id: await index(market_id) for market_id in MARKETS}


# %% [markdown]
# ## `next_funding`
#
# Fetch the next funding rate and time.


# %%
async def next_funding(
  market_id: str, /, *, ttl: timedelta | None = None
) -> NextFunding:
  row = await client.funding_rate.current(market_id)
  return NextFunding(
    rate=row['rate'], time=row['intervalEnds'], interval=timedelta(hours=1)
  )


{market_id: await next_funding(market_id) for market_id in MARKETS}


# %% [markdown]
# ## `perp_stats`
#
# Fetch a pricing and funding snapshot for many markets at once.


# %%
async def perp_stats(
  markets: Collection[str] | None = None,
  *,
  settings: Settings = {},
  ttl: timedelta | None = None,
) -> Mapping[str, PerpStats]:
  marks, rows = await asyncio.gather(
    client.funding_rate.mark_prices(), client.market_data.contracts()
  )
  return {
    row['market']: PerpStats(
      index=marks[row['market']]['oraclePrice'],
      mark=marks[row['market']]['markPrice'],
      funding=row['nextFundingRate'],
      next_funding_time=row['nextFundingRateTimestamp'],
      funding_interval=timedelta(hours=1),
      open_interest=row['openInterest'],
    )
    for row in rows
    if markets is None or row['market'] in markets
  }


await perp_stats()


# %% [markdown]
# ## `funding_rates`
#
# Fetch the market's historical funding rates.


# %%
async def funding_rates(
  market_id: str, /, start: datetime | None = None, end: datetime | None = None
):
  pages = client.funding_rate.history_paged(
    market=market_id, start_time=start, end_time=end, limit=1000
  )
  async for page in pages:
    for row in page:
      yield FundingRate(rate=row['fundingRate'], time=row['time'])


{
  market_id: [record async for record in funding_rates(market_id)]
  for market_id in MARKETS
}


# %% [markdown]
# ## `funding_payments`
#
# Fetch personal funding payments for one market or the whole exchange.


# %%
async def funding_payments(
  market_id: str | None, /, start: datetime, end: datetime
) -> AsyncIterable[Sequence[FundingPayment]]:
  pages = sandbox.funding_rate.payments_paged(
    market=market_id, limit=1000, start_time=start, end_time=end
  )
  async for page in pages:
    yield [FundingPayment(amount=p['amount'], time=p['time']) for p in page]


{
  market_id: [record async for record in funding_payments(market_id, start, end)]
  for market_id in TRADED
}


# %% [markdown]
# ## `perp_position`
#
# Fetch your open position in the perpetual market.


# %%
async def perp_position(
  market_id: str, /, *, ttl: timedelta | None = None
) -> PerpPosition:
  for p in await sandbox.positions.list():
    if p['market'] == market_id:
      sign = -1 if p['direction'] == 'short' else 1
      return PerpPosition(
        size=sign * p['netQuantity'],
        entry_price=p['averageEntryPrice'],
        liquidation_price=p['liquidationPrice'] or None,
      )
  return PerpPosition()


{market_id: await perp_position(market_id) for market_id in TRADED}


# %% [markdown]
# ## `collateral`
#
# Fetch collateral (defers to `perp_collateral`).


# %%
async def collateral(
  market_id: str | None = None, /, *, ttl: timedelta | None = None
) -> PerpCollateral:
  row = await sandbox.margin_account.balance()
  notional = sum(p['notionalValue'] for p in await sandbox.positions.list())
  equity = row['marginBalance']
  return PerpCollateral(
    equity=equity,
    free_collateral=row['availableMargin'],
    initial_margin=row['usedMargin'],
    maintenance_margin=row['maintenanceMarginRequirement'],
    leverage=Decimal(notional) / equity,  # the venue's `leverage` has one decimal
    margin_mode='cross',
  )


await collateral()


# %% [markdown]
# ## `perp_collateral`
#
# Fetch perpetual collateral.


# %%
async def perp_collateral(
  market_id: str | None = None, /, *, ttl: timedelta | None = None
) -> PerpCollateral:
  return await collateral(market_id)


await perp_collateral()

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
# | `interest_payments` | not supported | nothing is borrowed: cross margin in USDC |
# | `leverage` | verified |  |
# | `set_leverage` | verified | run through the package on the sandbox (2026-12-27) |
# | `position` | verified | run in the sandbox |
# | `collateral_id` | verified | one USDC margin wallet, apart from the spot wallet |
# | `available_notional` | verified | run in the sandbox |
# | `remaining_position_limit` | not attempted | the market gives `maxPositionBaseSize` and leverage brackets; no position came near it |
# | `index` | verified | the oracle price, which funding follows. `indexPrice` of `contracts` did not change in 4 minutes |
# | `next_funding` | verified | the estimate for the hour in course |
# | `perp_stats` | verified |  |
# | `funding_rates` | verified | hourly |
# | `funding_payments` | verified | run in the sandbox: one payment, negative when paid |
# | `perp_position` | verified | run in the sandbox |
# | `collateral` | verified | run in the sandbox |
# | `perp_collateral` | verified | run in the sandbox |

# %% [markdown]
# ## Catalogue
#
# Every ID the verified methods returned, minus what the catalogue translates for this platform. Anything listed is a catalogue addition to make, not something to rename here: the SDK emits venue-native IDs and the catalogue maps them.

# %%
from sdk_dev.catalogue import Ids, gap, load_catalogue

listed = await markets()
ids = Ids(perp_markets=set(listed))
gap('ondo-perps', ids, load_catalogue())
