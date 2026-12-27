# %% [markdown]
# # gate `market` PoC
#
# Maps `typed_gate` onto the SDK `market` surface, one method per cell, each executed live. The rules, and how a typed-client issue is reported in `typed-client-issues.md`, are in `.agents/skills/sdk-poc/SKILL.md`.
#
# Public market data only, without a key: the cells that need an account are not mapped yet.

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
from typed_gate.streams.spot.obu import ObuMessage

from tribulnation.sdk.core import OverflowPolicy
from tribulnation.sdk.market import (
  Book,
  Candle,
  CandleInterval,
  Fees,
  Order,
  OrderResponse,
  OrderState,
  Settings,
  SpotRules,
  Ticker,
  Trade,
  VolumeQuota,
  candle_windows,
)

stack = AsyncExitStack()
client = await stack.enter_async_context(Gate.new(public=True))
pairs = {row['id']: row for row in await client.spot.currency_pairs()}
"""Every pair by ID."""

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
    grep=r'spot\.(currency_pairs|tickers|order_book|candlesticks)\b|streams\.spot\.obu',
  )
)


# %% [markdown]
# ## `markets`
#
# List available markets.


# %%
async def markets() -> Sequence[str]:
  return list(pairs)


len(await markets())


# %% [markdown]
# ## `depth`
#
# Fetch the market order book. Gate serves up to 5000 levels, but above 100 from a copy that can be a minute old: 100 at most.


# %%
async def depth(
  market_id: str, /, *, levels: int | None = None, settings: Settings = {}
) -> Book:
  row = await client.spot.order_book(
    currency_pair=market_id, limit=min(levels or 100, 100)
  )
  return Book(
    bids=[Book.Entry(price, qty) for price, qty in row['bids']],
    asks=[Book.Entry(price, qty) for price, qty in row['asks']],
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
        size=Decimal(1),
        full=full,
      )
      last = row['u']
      yield book.frozen()

  async with client.streams.spot.obu(market_id, level=400) as stream:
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
# Fetch a ticker snapshot for many markets at once. Gate sends no best-level sizes here.


# %%
async def tickers(
  markets: Collection[str] | None = None,
  *,
  settings: Settings = {},
  ttl: timedelta | None = None,
) -> Mapping[str, Ticker]:
  return {
    row['currency_pair']: Ticker(
      last=row['last'] or None,
      bid=row['highest_bid'] or None,
      ask=row['lowest_ask'] or None,
      base_volume_24h=row['base_volume'],
      quote_volume_24h=row['quote_volume'],
    )
    for row in await client.spot.tickers()
    if markets is None or row['currency_pair'] in markets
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
# Fetch the market rules.


# %%
async def rules(market_id: str, /, *, refetch: bool = False) -> SpotRules:
  row = pairs[market_id]
  return SpotRules(
    base=row['base'],
    quote=row['quote'],
    fee_asset=None,
    tick_size=Decimal(1).scaleb(-row['precision']),
    step_size=Decimal(1).scaleb(-row['amount_precision']),
    fixed_min_qty=row.get('min_base_amount'),
    min_value=row.get('min_quote_amount'),
    max_qty=row.get('max_base_amount'),
    api=row['trade_status'] == 'tradable',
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
  # Both bounds of Gate are inclusive, and a wider range is refused or cut.
  for lower, upper in candle_windows(start, end, interval, size=999):
    rows = await client.spot.candlesticks(
      market_id, interval=interval, from_=lower, to=upper
    )
    yield [
      Candle(
        time=time,
        open=open,
        high=high,
        low=low,
        close=close,
        volume=volume,
        quote_volume=quote_volume,
      )
      for time, quote_volume, close, high, low, open, volume, _ in rows
      if lower <= time < upper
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
# ## Coverage
#
# Status is one of `verified` (executed live, real data), `empty` (executed live, nothing to show on this account), `blocked` (a typed-client issue, numbered in `typed-client-issues.md`), `not supported` (the venue has no such data) or `not attempted`.
#
# | method | status | note |
# |---|---|---|
# | `markets` | verified | every pair, 2 of 2094 not tradable, 2026-12-27 |
# | `depth` | verified | at most 100 levels a side: deeper books can be a minute old, 2026-12-27 |
# | `depth_stream` | verified | 400 levels, a snapshot and consecutive updates every 100 ms, 2026-12-27 |
# | `tickers` | verified | one request; no best-level sizes, 2026-12-27 |
# | `volume_quota` | not supported | Gate publishes no volume quota |
# | `rules` | verified | no fee rates, 2026-12-27 |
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

# %% [markdown]
# ## Catalogue
#
# Every ID the verified methods returned, minus what the catalogue translates for this platform. Anything listed is a catalogue addition to make, not something to rename here: the SDK emits venue-native IDs and the catalogue maps them.

# %%
from sdk_dev.catalogue import Ids, gap, load_catalogue

listed = await markets()
ids = Ids(spot_markets=set(listed))
gap('gate', ids, load_catalogue())

# %% [markdown]
# ## Cleanup

# %%
await stack.aclose()
