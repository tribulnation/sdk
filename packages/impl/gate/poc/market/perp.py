# %% [markdown]
# # gate `market` PoC
#
# Maps `typed_gate` onto the SDK `market` surface, one method per cell, each executed live. The rules, and how a typed-client issue is reported in `typed-client-issues.md`, are in `.agents/skills/sdk-poc/SKILL.md`.
#
# Public market data only, without a key: the cells that need an account are not mapped yet. Sizes are in contracts of `quanto_multiplier` base units each.

# %%
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing_extensions import (
  Any,
  AsyncGenerator,
  AsyncIterable,
  Collection,
  Iterable,
  Mapping,
  Sequence,
)

from typed_gate import Gate
from typed_gate.streams.futures.obu import ObuMessage

from tribulnation.sdk.core import OverflowPolicy
from tribulnation.sdk.market import (
  Book,
  Candle,
  CandleInterval,
  Fees,
  FundingPayment,
  FundingRate,
  InterestPayment,
  NextFunding,
  Order,
  OrderResponse,
  OrderState,
  POSITION_LIMIT_TTL,
  PerpCollateral,
  PerpPosition,
  PerpStats,
  Position,
  RemainingPositionLimit,
  Rules,
  Settings,
  Ticker,
  Trade,
  VolumeQuota,
  candle_windows,
)

stack = AsyncExitStack()
client = await stack.enter_async_context(Gate.new(public=True))
contracts = {row['name']: row for row in await client.futures.contracts('usdt')}
"""Every USDT contract by name."""

MARKETS = ['BTC_USDT', 'ETH_USDT']

end = datetime.now(timezone.utc)
start = end - timedelta(days=5)

# %% [markdown]
# ## Surface
#
# What the client exposes. Widen or narrow the filter until every endpoint the mapping below uses is listed here.

# %%
from sdk_dev.surface import surface

print(
  surface(
    'typed_gate',
    'Gate',
    grep=r'futures\.(contract|contracts|tickers|order_book|candlesticks|funding_rate_history)\b|streams\.futures\.obu',
  )
)


# %% [markdown]
# ## `markets`
#
# List available markets.


# %%
async def markets() -> Sequence[str]:
  return list(contracts)


len(await markets())


# %% [markdown]
# ## `depth`
#
# Fetch the market order book: at most 300 levels a side, in contracts.


# %%
async def depth(
  market_id: str, /, *, levels: int | None = None, settings: Settings = {}
) -> Book:
  row = await client.futures.order_book(
    contract=market_id, settle='usdt', limit=min(levels or 300, 300)
  )
  size = contracts[market_id]['quanto_multiplier']
  return Book(
    bids=[Book.Entry(level['p'], level['s'] * size) for level in row['bids']],
    asks=[Book.Entry(level['p'], level['s'] * size) for level in row['asks']],
    time=row['current'],
  )


print({m: len((await depth(m)).bids) for m in MARKETS})
{market_id: await depth(market_id, levels=2) for market_id in MARKETS}


# %% [markdown]
# ## `depth_stream`
#
# Subscribe to the market order book. A snapshot, then the levels that change; an update starts right after the last one.


# %%
def merge(
  book: Book,
  *,
  bids: Iterable[tuple[Decimal, Decimal]],
  asks: Iterable[tuple[Decimal, Decimal]],
  time: datetime,
  size: Decimal,
  full: bool,
) -> Book:
  """The book after a message of the `obu` channel: levels of size 0 go."""
  levels = Book(
    bids=[Book.Entry(price, qty * size) for price, qty in bids],
    asks=[Book.Entry(price, qty * size) for price, qty in asks],
    time=time,
  )
  if full:
    return levels
  book.update(levels)
  return book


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
  async def books(stream: AsyncIterable[ObuMessage]) -> AsyncIterable[Book]:
    book, last = Book(), 0
    async for message in stream:
      row = message['result']
      full = row.get('full', False)
      assert full or row.get('U') == last + 1, 'skipped updates'
      book = merge(
        book,
        bids=row.get('b', []),
        asks=row.get('a', []),
        time=row['t'],
        size=contracts[market_id]['quanto_multiplier'],
        full=full,
      )
      last = row['u']
      yield book.frozen()

  async with client.streams.futures.obu(market_id, level=400, settle='usdt') as stream:
    yield books(stream)


async with depth_stream(MARKETS[0]) as stream:
  seen = 0
  async for update in stream:
    print(
      update.time, update.best_bid, update.best_ask, len(update.bids), len(update.asks)
    )
    seen += 1
    if seen == 5:
      break


# %% [markdown]
# ## `tickers`
#
# Fetch a ticker snapshot for many markets at once. Sizes and volume are in contracts.


# %%
async def tickers(
  markets: Collection[str] | None = None,
  *,
  settings: Settings = {},
  ttl: timedelta | None = None,
) -> Mapping[str, Ticker]:
  return {
    row['contract']: Ticker(
      last=row['last'] or None,
      bid=row['highest_bid'] or None,
      ask=row['lowest_ask'] or None,
      bid_qty=row['highest_size'] * row['quanto_multiplier'],
      ask_qty=row['lowest_size'] * row['quanto_multiplier'],
      base_volume_24h=row['volume_24h'] * row['quanto_multiplier'],
      quote_volume_24h=row['volume_24h_quote'],
    )
    for row in await client.futures.tickers('usdt')
    if markets is None or row['contract'] in markets
  }


print(len(await tickers()))
await tickers(MARKETS)


# %% [markdown]
# ## `volume_quota`
#
# Not supported: Gate publishes no volume quota.


# %%
async def volume_quota(*, ttl: timedelta | None = None) -> VolumeQuota | None:
  raise NotImplementedError('Gate publishes no volume quota')


'not supported'


# %% [markdown]
# ## `rules`
#
# Fetch the market rules. The fee rates of a contract, a maker rebate and 0.075% taker, are not the standard ones, and are left out.


# %%
async def rules(market_id: str, /, *, refetch: bool = False) -> Rules:
  row = contracts[market_id]
  size, deviation = row['quanto_multiplier'], row['order_price_deviate']
  return Rules(
    fee_asset='USDT',
    tick_size=row['order_price_round'],
    step_size=(row['order_size_min'] if row['enable_decimal'] else 1) * size,
    fixed_min_qty=row['order_size_min'] * size,
    max_qty=row['order_size_max'] * size,
    rel_min_price=1 - deviation,
    rel_max_price=1 + deviation,
    fees=None,
    api=row['status'] == 'trading' and not row['in_delisting'],
  )


{market_id: await rules(market_id) for market_id in MARKETS}


# %% [markdown]
# ## `fees`
#
# Fetch the selected market's account rates without a standard-rate fallback.


# %%
async def fees(market_id: str, /, *, refetch: bool = False) -> Fees:
  raise NotImplementedError


'needs an account'


# %% [markdown]
# ## `candles`
#
# Fetch the market's historical trade candles, oldest first. Gate keeps the last 10,000 of each interval and refuses an older start.


# %%
async def candles(
  market_id: str, /, interval: CandleInterval, start: datetime, end: datetime
):
  size = contracts[market_id]['quanto_multiplier']
  # Both bounds of Gate are inclusive, and a wider range is refused or cut.
  for lower, upper in candle_windows(start, end, interval, size=1999):
    rows = await client.futures.candlesticks(
      market_id, settle='usdt', interval=interval, from_=lower, to=upper
    )
    yield [
      Candle(
        time=row['t'],
        open=row['o'],
        high=row['h'],
        low=row['l'],
        close=row['c'],
        volume=row['v'] * size,
        quote_volume=row['sum'],
      )
      for row in rows
      if lower <= row['t'] < upper
    ]


for market_id in MARKETS:
  for interval in ('1m', '5m', '15m', '1h', '4h', '1d'):
    rows = [
      row async for page in candles(market_id, interval, start, end) for row in page
    ]
    print(market_id, interval, len(rows), rows[0].time, rows[-1])


# %% [markdown]
# ## `query_order`
#
# Fetch the state of the order with the given ID.


# %%
async def query_order(market_id: str, /, id: str) -> OrderState | None:
  raise NotImplementedError


'needs an account'


# %% [markdown]
# ## `open_orders`
#
# Fetch your currently open orders.


# %%
async def open_orders(market_id: str, /) -> Sequence[OrderState]:
  raise NotImplementedError


'needs an account'


# %% [markdown]
# ## `trades_history`
#
# Fetch personal fills for one market or the whole exchange.


# %%
async def trades_history(
  market_id: str | None, /, start: datetime, end: datetime
) -> AsyncIterable[Sequence[Trade]]:
  raise NotImplementedError


'needs an account'


# %% [markdown]
# ## `trades_stream`
#
# Subscribe to your real-time trades.


# %%
async def trades_stream(
  market_id: str,
  /,
  *,
  queue_size: int = 1000,
  overflow: OverflowPolicy = 'fail',
  settings: Settings = {},
) -> AsyncGenerator[AsyncIterable[Trade]]:
  raise NotImplementedError


'needs an account'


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
  raise NotImplementedError


'needs an account'


# %% [markdown]
# ## `cancel_order`
#
# Cancel an order in the market.


# %%
async def cancel_order(market_id: str, /, id: str, *, settings: Settings = {}) -> Any:
  raise NotImplementedError


'needs an account'


# %% [markdown]
# ## `cancel_orders`
#
# Cancel multiple orders in the market.


# %%
async def cancel_orders(
  market_id: str, /, ids: Sequence[str], *, settings: Settings = {}
) -> Any:
  raise NotImplementedError


'needs an account'


# %% [markdown]
# ## `replace_order`
#
# Replace a resting order; see ``Market.replace_order``.


# %%
async def replace_order(
  market_id: str, /, id: str, order: Order, *, settings: Settings = {}
) -> OrderResponse:
  raise NotImplementedError


'needs an account'


# %% [markdown]
# ## `replace_orders`
#
# Replace several resting orders; see ``Market.replace_orders``.


# %%
async def replace_orders(
  market_id: str, /, orders: Sequence[tuple[str, Order]], *, settings: Settings = {}
) -> Sequence[OrderResponse | Exception]:
  raise NotImplementedError


'needs an account'


# %% [markdown]
# ## `cancel_open_orders`
#
# Cancel all open orders in the market.


# %%
async def cancel_open_orders(market_id: str, /, *, settings: Settings = {}) -> Any:
  raise NotImplementedError


'needs an account'


# %% [markdown]
# ## `interest_payments`
#
# Not supported: perpetuals only.


# %%
async def interest_payments(
  market_id: str | None, /, start: datetime, end: datetime
) -> AsyncIterable[Sequence[InterestPayment]]:
  raise NotImplementedError('perpetuals only')


'not supported'


# %% [markdown]
# ## `leverage`
#
# Fetch the leverage this account can open at on the selected market.


# %%
async def leverage(market_id: str, /, *, ttl: timedelta | None = None) -> Decimal:
  raise NotImplementedError


'needs an account'


# %% [markdown]
# ## `set_leverage`
#
# Set the account's leverage on a market.


# %%
async def set_leverage(market_id: str, /, leverage: Decimal):
  raise NotImplementedError


'needs an account'


# %% [markdown]
# ## `position`
#
# Fetch your open position in the market.


# %%
async def position(market_id: str, /, *, ttl: timedelta | None = None) -> Position:
  raise NotImplementedError


'needs an account'


# %% [markdown]
# ## `collateral_id`
#
# The collateral ID funding new orders on a market; see `MarginMarket.collateral_id`.


# %%
async def collateral_id(market_id: str, /) -> str:
  raise NotImplementedError


'needs an account'


# %% [markdown]
# ## `available_notional`
#
# Fetch the maximum notional position you can open right now: the free collateral times the leverage.


# %%
async def available_notional(
  market_id: str, /, *, ttl: timedelta | None = None
) -> Decimal:
  raise NotImplementedError


'needs an account'


# %% [markdown]
# ## `remaining_position_limit`
#
# Fetch how much more position the venue lets the account open on a market, per side.


# %%
async def remaining_position_limit(
  market_id: str, /, *, ttl: timedelta | None = POSITION_LIMIT_TTL
) -> RemainingPositionLimit:
  raise NotImplementedError


'needs an account'


# %% [markdown]
# ## `index`
#
# Fetch the market index price.


# %%
async def index(market_id: str, /, *, settings: Settings = {}) -> Decimal:
  [row] = await client.futures.tickers('usdt', contract=market_id)
  return row['index_price']


{market_id: await index(market_id) for market_id in MARKETS}


# %% [markdown]
# ## `next_funding`
#
# Fetch the next funding rate and time.


# %%
async def next_funding(
  market_id: str, /, *, ttl: timedelta | None = None
) -> NextFunding:
  row = await client.futures.contract(contract=market_id, settle='usdt')
  return NextFunding(
    rate=row['funding_rate'],
    time=row['funding_next_apply'],
    interval=timedelta(seconds=row['funding_interval']),
  )


{market_id: await next_funding(market_id) for market_id in MARKETS}


# %% [markdown]
# ## `perp_stats`
#
# Fetch a pricing and funding snapshot for many markets at once, from the list of contracts. `position_size` is the open interest; the `total_size` of a ticker counts both sides.


# %%
async def perp_stats(
  markets: Collection[str] | None = None,
  *,
  settings: Settings = {},
  ttl: timedelta | None = None,
) -> Mapping[str, PerpStats]:
  return {
    row['name']: PerpStats(
      index=row['index_price'],
      mark=row['mark_price'],
      funding=row['funding_rate'],
      next_funding_time=row['funding_next_apply'],
      funding_interval=timedelta(seconds=row['funding_interval']),
      open_interest=row['position_size'] * row['quanto_multiplier'],
    )
    for row in await client.futures.contracts('usdt')
    if markets is None or row['name'] in markets
  }


print(len(await perp_stats()))
await perp_stats(MARKETS)


# %% [markdown]
# ## `funding_rates`
#
# Fetch the market's historical funding rates, newest first. A start older than 180 days is refused.


# %%
async def funding_rates(
  market_id: str, /, start: datetime | None = None, end: datetime | None = None
):
  async for page in client.futures.funding_rate_history_paged(
    market_id, settle='usdt', from_=start, to=end
  ):
    yield [FundingRate(rate=row['r'], time=row['t']) for row in page]


for market_id in MARKETS:
  rows = [row async for page in funding_rates(market_id, start, end) for row in page]
  print(market_id, len(rows), rows[0], rows[-1])


# %% [markdown]
# ## `funding_payments`
#
# Fetch personal funding payments for one market or the whole exchange.


# %%
async def funding_payments(
  market_id: str | None, /, start: datetime, end: datetime
) -> AsyncIterable[Sequence[FundingPayment]]:
  raise NotImplementedError


'needs an account'


# %% [markdown]
# ## `perp_position`
#
# Fetch your open position in the perpetual market.


# %%
async def perp_position(
  market_id: str, /, *, ttl: timedelta | None = None
) -> PerpPosition:
  raise NotImplementedError


'needs an account'


# %% [markdown]
# ## `collateral`
#
# Fetch collateral (defers to `perp_collateral`).


# %%
async def collateral(
  market_id: str | None = None, /, *, ttl: timedelta | None = None
) -> PerpCollateral:
  raise NotImplementedError


'needs an account'


# %% [markdown]
# ## `perp_collateral`
#
# Fetch perpetual collateral.


# %%
async def perp_collateral(
  market_id: str | None = None, /, *, ttl: timedelta | None = None
) -> PerpCollateral:
  raise NotImplementedError


'needs an account'


# %% [markdown]
# ## Coverage
#
# Status is one of `verified` (executed live, real data), `empty` (executed live, nothing to show on this account), `blocked` (a typed-client issue, numbered in `typed-client-issues.md`), `not supported` (the venue has no such data) or `not attempted`.
#
# | method | status | note |
# |---|---|---|
# | `markets` | verified | every USDT contract, 2026-12-27 |
# | `depth` | verified | at most 300 levels a side, 2026-12-27 |
# | `depth_stream` | verified | 400 levels, a snapshot and consecutive updates every 100 ms, 2026-12-27 |
# | `tickers` | verified | one request, 2026-12-27 |
# | `volume_quota` | not supported | Gate publishes no volume quota |
# | `rules` | verified | price band around the mark; no fee rates, 2026-12-27 |
# | `fees` | not attempted | needs an account |
# | `candles` | verified | all six intervals; the last 10,000 of each, 2026-12-27 |
# | `query_order` | not attempted | needs an account |
# | `open_orders` | not attempted | needs an account |
# | `trades_history` | not attempted | needs an account |
# | `trades_stream` | not attempted | needs an account |
# | `place_order` | not attempted | needs an account |
# | `cancel_order` | not attempted | needs an account |
# | `cancel_orders` | not attempted | needs an account |
# | `replace_order` | not attempted | needs an account |
# | `replace_orders` | not attempted | needs an account |
# | `cancel_open_orders` | not attempted | needs an account |
# | `interest_payments` | not supported | perpetuals only |
# | `leverage` | not attempted | needs an account |
# | `set_leverage` | not attempted | needs an account |
# | `position` | not attempted | needs an account |
# | `collateral_id` | not attempted | needs an account |
# | `available_notional` | not attempted | needs an account |
# | `remaining_position_limit` | not attempted | needs an account |
# | `index` | verified | 2026-12-27 |
# | `next_funding` | verified | 2026-12-27 |
# | `perp_stats` | verified | one request, 2026-12-27 |
# | `funding_rates` | verified | settled rates; a start older than 180 days is refused, 2026-12-27 |
# | `funding_payments` | not attempted | needs an account |
# | `perp_position` | not attempted | needs an account |
# | `collateral` | not attempted | needs an account |
# | `perp_collateral` | not attempted | needs an account |

# %% [markdown]
# ## Catalogue
#
# Every ID the verified methods returned, minus what the catalogue translates for this platform. Anything listed is a catalogue addition to make, not something to rename here: the SDK emits venue-native IDs and the catalogue maps them.

# %%
from sdk_dev.catalogue import Ids, gap, load_catalogue

listed = await markets()
ids = Ids(perp_markets=set(listed))
gap('gate', ids, load_catalogue())

# %% [markdown]
# ## Cleanup

# %%
await stack.aclose()
