# %% [markdown]
# # Phoenix `market` PoC: public reads
#
# The half of the SDK `market` surface that needs no account, over `typed_phoenix`, one method per cell. The rules, and how a typed-client issue is reported in `typed-client-issues.md`, are in `.agents/skills/sdk-poc/SKILL.md`.
#
# Phoenix has one exchange of perpetuals, quoted and margined in USDC. Its rate limits are tight: a handful of calls in a row gets a 429 that asks for a wait of seconds, so every read here goes through `patient`.

# %%
from collections import Counter
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing_extensions import (
  AsyncGenerator,
  AsyncIterable,
  Awaitable,
  Callable,
  Collection,
  Mapping,
  Sequence,
  TypeVar,
)
import asyncio

from tribulnation.sdk.market import (
  Book,
  Candle,
  CandleInterval,
  Fees,
  FundingRate,
  NextFunding,
  PerpStats,
  RemainingPositionLimit,
  Rules,
  Ticker,
)
from typed_phoenix import Phoenix, RateLimited
from typed_phoenix.schemas import ExchangeMarket, LatestMarketStats

client = Phoenix.new(public=True)
"""Public: reads no credentials."""

MARKETS = ['SOL', 'TSLA', 'kBONK']
"""A crypto market, a stock and one quoted per 1,000 tokens."""

T = TypeVar('T')


async def patient(read: Callable[[], Awaitable[T]]) -> T:
  """One read, waiting as long as Phoenix asks each time it answers 429."""
  while True:
    try:
      return await read()
    except RateLimited as exc:
      await asyncio.sleep((exc.args[-1] or 1) + 1)


end = datetime.now(timezone.utc)
start = end - timedelta(days=2)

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
    grep=r'^exchange\.(get|latest_stats|orderbook|candles_v2|funding_rate_history)|^streams\.l2_book',
  )
)

# %% [markdown]
# ## `markets`
#
# `exchange.get` answers every market with its parameters, and the exchange's addresses, which every order needs. One cached read serves `markets`, `rules` and the order builders.
#
# The market id is Phoenix's symbol, case-sensitive. A symbol that was delisted and listed again gets a new `assetId`, so an order needs this answer fresh; the symbol stays the id.

# %%
exchange = await patient(client.exchange.get)
listed: dict[str, ExchangeMarket] = {row['symbol']: row for row in exchange['markets']}


async def markets() -> Sequence[str]:
  """Every market that trades, isolated-only ones included."""
  return [
    symbol
    for symbol, row in listed.items()
    if row['marketStatus'] in ('active', 'postOnly')
  ]


names = await markets()
(
  len(names),
  Counter((row['marketStatus'], row['isolatedOnly']) for row in listed.values()),
)

# %% [markdown]
# ## `rules`
#
# From the same answer. A tick is `tickSize` quote lots per base lot. Phoenix documents no minimum order, so `fixed_min_qty` and `min_value` stay `None` and the smallest order is one step. `isolatedOnly` markets need an isolated account, which this package does not trade on, so their `api` is false.


# %%
def tick_size(row: ExchangeMarket) -> Decimal:
  """The price step, in USDC per unit."""
  return Decimal(row['tickSize']).scaleb(row['baseLotsDecimals'] - 6)


def step_size(row: ExchangeMarket) -> Decimal:
  """The size step, in units of the asset."""
  return Decimal(1).scaleb(-row['baseLotsDecimals'])


async def rules(market_id: str, /, *, refetch: bool = False) -> Rules:
  """The steps, and the fees before any discount of the account."""
  row = listed[market_id]
  return Rules(
    fee_asset='USDC',
    tick_size=tick_size(row),
    step_size=step_size(row),
    fees=Fees.symmetric(maker=row['makerFee'], taker=row['takerFee']),
    api=row['marketStatus'] == 'active' and not row['isolatedOnly'],
    details=row,
  )


{
  market_id: (r.tick_size, r.step_size, r.fees, r.api)
  for market_id in [*MARKETS, 'PEARL']
  for r in [await rules(market_id)]
}

# %% [markdown]
# ## `depth`
#
# `exchange.orderbook`: the whole book, resting orders and on-chain market makers together. It names a slot and no time, so `time` is `None`. Every price has to sit on the tick `rules` derived.


# %%
def book_of(
  bids: Sequence[tuple[Decimal, Decimal]],
  asks: Sequence[tuple[Decimal, Decimal]],
  *,
  levels: int | None,
  time: datetime | None,
) -> Book:
  """A book of the first `levels` levels a side."""
  return Book(
    bids=[Book.Entry(price, qty) for price, qty in bids[:levels]],
    asks=[Book.Entry(price, qty) for price, qty in asks[:levels]],
    time=time,
  )


async def depth(market_id: str, /, *, levels: int | None = None) -> Book:
  """The book now."""
  book = await patient(lambda: client.exchange.orderbook(market_id))
  return book_of(book['bids'], book['asks'], levels=levels, time=None)


for market_id in MARKETS:
  book = await depth(market_id)
  tick, step = tick_size(listed[market_id]), step_size(listed[market_id])
  entries = [*book.bids, *book.asks]
  print(
    market_id,
    len(book.bids),
    len(book.asks),
    book.best_bid,
    book.best_ask,
    'on the grid:',
    all(e.price % tick == 0 and e.qty % step == 0 for e in entries),
  )

# %% [markdown]
# ## `depth_stream`
#
# `streams.l2_book`: the whole book in every message, with its time to the second. A dropped connection raises `NetworkError`; subscribing again is enough, as nothing is incremental.


# %%
@asynccontextmanager
async def depth_stream(
  market_id: str, /, *, levels: int | None = None
) -> AsyncGenerator[AsyncIterable[Book]]:
  """The book as it changes."""
  async with client.streams.l2_book(market_id) as messages:

    async def books() -> AsyncIterable[Book]:
      """Each message, parsed."""
      async for m in messages:
        yield book_of(m['bids'], m['asks'], levels=levels, time=m['timestamp'])

    yield books()


loop = asyncio.get_running_loop()
async with depth_stream('SOL', levels=2) as stream:
  began, seen = loop.time(), 0
  async for update in stream:
    seen += 1
    if seen <= 2:
      age = datetime.now(timezone.utc) - (update.time or end)
      print(update.best_bid, update.best_ask, update.time, age)
    elif seen == 8:
      break
f'{seen} books in {loop.time() - began:.1f} s'

# %% [markdown]
# ## `tickers`
#
# `exchange.latest_stats` has the 24h volumes of every market in one call. It has no last price and no quotes, so those stay `None`: the mid of `streams.all_mids` is not a trade. A market listed minutes ago is missing from the answer.
#
# To check that the volume counts each trade once, it is compared with the sum of 24 hours of candles.


# %%
async def latest() -> dict[str, LatestMarketStats]:
  """The statistics of every market."""
  answer = await patient(client.exchange.latest_stats)
  return {row['symbol']: row for row in answer['markets']}


stats = await latest()


async def tickers(markets: Collection[str] | None = None) -> Mapping[str, Ticker]:
  """The 24h volumes."""
  return {
    symbol: Ticker(
      base_volume_24h=row['day_volume_base'], quote_volume_24h=row['day_volume_usd']
    )
    for symbol, row in stats.items()
    if markets is None or symbol in markets
  }


{
  'missing': set(names) - set(await tickers()),
  **await tickers(MARKETS),
}

# %% [markdown]
# ## `candles`
#
# `exchange.candles_v2`: `from_` inclusive and `to` exclusive, oldest first, as the SDK wants. The answer has a cursor, so `candle_windows` is not needed. Even quiet markets trade every minute; the candle just opened can still have no volume. Phoenix refuses equal bounds, which the SDK defines as no candles, so they make no request.

# %%
INTERVALS: Sequence[CandleInterval] = ['1m', '5m', '15m', '1h', '4h', '1d']


async def candles(
  market_id: str, /, interval: CandleInterval, start: datetime, end: datetime
) -> AsyncIterable[Sequence[Candle]]:
  """Trade candles opening in `[start, end)`."""
  if start == end:
    return
  cursor = None
  while True:
    page = await patient(
      lambda: client.exchange.candles_v2(
        symbol=market_id,
        timeframe=interval,
        from_=start,
        to=end,
        limit=1000,
        cursor=cursor,
      )
    )
    yield [
      Candle(
        time=row['time'],
        open=row['open'],
        high=row['high'],
        low=row['low'],
        close=row['close'],
        volume=row.get('volume'),
        quote_volume=row.get('volumeQuote'),
        trades=row.get('tradeCount'),
      )
      for row in page['bars']
    ]
    if (cursor := page['page'].get('nextCursor')) is None:
      break


rows = list[Candle]()
for interval in INTERVALS:
  rows = [c async for page in candles('SOL', interval, start, end) for c in page]
  times = [c.time for c in rows]
  print(
    interval,
    len(rows),
    'sorted' if times == sorted(times) else 'NOT SORTED',
    'inside' if start <= times[0] and times[-1] < end else 'OUTSIDE',
  )
print(
  'equal bounds:', [c async for page in candles('SOL', '1h', end, end) for c in page]
)
rows[-1]

# %% [markdown]
# ## `index`, `perp_stats` and `next_funding`
#
# `exchange.latest_stats` again. `current_funding_rate` is a percentage of one hour, so it is divided by 100; longs pay when it is positive. Funding settles every `fundingIntervalSeconds`, on the hour.


# %%
def next_settlement(row: LatestMarketStats, interval: timedelta) -> datetime:
  """The end of the funding interval the statistics are from."""
  epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
  time = row['timestamp_ms']
  return time - (time - epoch) % interval + interval


async def perp_stats(markets: Collection[str] | None = None) -> Mapping[str, PerpStats]:
  """Index, mark, funding and open interest."""
  answer: dict[str, PerpStats] = {}
  for symbol, row in stats.items():
    if (markets is None or symbol in markets) and symbol in listed:
      interval = timedelta(seconds=listed[symbol]['fundingIntervalSeconds'])
      answer[symbol] = PerpStats(
        index=row['oracle_price'],
        mark=row['mark_price'],
        funding=row['current_funding_rate'] / 100,
        next_funding_time=next_settlement(row, interval),
        funding_interval=interval,
        open_interest=row['open_interest'],
      )
  return answer


async def index(market_id: str, /) -> Decimal:
  """The oracle price."""
  return stats[market_id]['oracle_price']


async def next_funding(market_id: str, /) -> NextFunding:
  """The estimate for the hour under way."""
  row = stats[market_id]
  interval = timedelta(seconds=listed[market_id]['fundingIntervalSeconds'])
  return NextFunding(
    rate=row['current_funding_rate'] / 100,
    time=next_settlement(row, interval),
    interval=interval,
  )


await perp_stats(MARKETS), await index('SOL'), await next_funding('SOL')

# %% [markdown]
# ## `funding_rates`
#
# `exchange.funding_rate_history`: hourly, in percent, oldest first. Over a longer range than `limit` it answers the newest, and it refuses one of over a year, so it is read back from `end` in windows that always fit, newest first.
#
# Both bounds are inclusive. Without `end`, it is now. Without `start`, it reads back until a window has no rates: `SOL` begins on 2025-11-18, before the last year. A pause in the rates of three weeks would end it early.

# %%
RATES = 500
"""Hours of one window."""


async def funding_rates(
  market_id: str, /, start: datetime | None = None, end: datetime | None = None
) -> AsyncIterable[Sequence[FundingRate]]:
  """Settled rates with `start <= time <= end`, newest first."""
  last = end or datetime.now(timezone.utc)
  if start is not None and start > last:
    return
  upper = last
  while True:
    lower = upper - timedelta(hours=RATES)
    if start is not None:
      lower = max(lower, start)
    answer = await patient(
      lambda: client.exchange.funding_rate_history(
        market_id, start_time=lower, end_time=upper, limit=RATES + 1
      )
    )
    yield [
      FundingRate(rate=row['fundingRatePercentage'] / 100, time=row['timestamp'])
      for row in reversed(answer['rates'])
      if row['timestamp'] < upper or upper == last
    ]
    if lower == start or (start is None and not answer['rates']):
      return
    upper = lower


hour = datetime(2026, 12, 27, 10, tzinfo=timezone.utc)
"""A settlement, so that both bounds of the ranges below are one."""
for hours in (0, 1, 500, 1000, 1001):
  times = [
    r.time
    async for page in funding_rates('SOL', hour - timedelta(hours=hours), hour)
    for r in page
  ]
  newest_first = times == sorted(set(times), reverse=True)
  print(hours, len(times), newest_first, times[0] - times[-1])
rates = [r async for page in funding_rates('SOL') for r in page]
gaps = Counter(a.time - b.time for a, b in zip(rates, rates[1:]))
len(rates), len({r.time for r in rates}), gaps.most_common(4), rates[0], rates[-1]

# %% [markdown]
# ## `remaining_position_limit`
#
# Phoenix caps each market's open interest: `openInterestCapBaseLots`, an order past it fails with `OrderOpenInterestCapExceeded`. What is left is the same in both directions. `leverageTiers` lower the leverage of a large position and do not cap it.


# %%
async def remaining_position_limit(market_id: str, /) -> RemainingPositionLimit:
  """The room under the market's open-interest cap, at the mark price."""
  row, now = listed[market_id], stats[market_id]
  cap = row['openInterestCapBaseLots'] * step_size(row)
  return RemainingPositionLimit.capped(
    max_notional=None,
    position=Decimal(0),
    remaining=(cap - now['open_interest']) * now['mark_price'],
  )


{
  market_id: await remaining_position_limit(market_id)
  for market_id in [*MARKETS, 'PEARL']
}

# %% [markdown]
# ## `volume_quota`, `interest_payments`
#
# `volume_quota` answers `None`: Phoenix limits requests by time, not by volume. `interest_payments` is not supported: perpetuals borrow nothing.

# %% [markdown]
# ## Checks
#
# Two readings the venue does not spell out. Volume: the candles of the last 24 hours against `day_volume_base`. Open interest: `open_interest` against the lots of `exchange.get`.

# %%
day = [
  c async for page in candles('SOL', '1h', end - timedelta(hours=24), end) for c in page
]
snapshot = listed['SOL'].get('statsSnapshot')
lots = snapshot['openInterestBaseLots'] if snapshot else None
{
  'candles': sum((c.volume or Decimal(0) for c in day), Decimal(0)),
  'day_volume_base': stats['SOL']['day_volume_base'],
  'open interest': stats['SOL']['open_interest'],
  'from lots': lots and lots * step_size(listed['SOL']),
}

# %% [markdown]
# ## Coverage
#
# Status is one of `verified` (executed live, real data), `empty` (executed live, nothing to show), `blocked` (a typed-client issue), `not supported` (the venue has no such data) or `not attempted`.
#
# | method | status | note |
# |---|---|---|
# | `markets` | verified | one cached read, shared with `rules` and the order builders |
# | `rules` | verified | no minimum order; isolated-only markets have `api` false |
# | `depth` | verified | whole book, no time |
# | `depth_stream` | verified | whole book per message, time to the second |
# | `tickers` | verified | 24h volumes only: no last price nor quotes in bulk |
# | `candles` | verified | the six intervals, with a cursor |
# | `index` | verified | the oracle price |
# | `perp_stats` | verified | funding from percent to fraction |
# | `next_funding` | verified | hourly |
# | `funding_rates` | verified | windows of 500 hours, newest first; both bounds optional |
# | `remaining_position_limit` | verified | the market's open-interest cap |
# | `volume_quota` | not supported | answers `None` |
# | `interest_payments` | not supported | nothing is borrowed |
# | `fees`, `query_order`, `open_orders`, `trades_history`, `trades_stream`, `position`, `perp_position`, `leverage`, `set_leverage`, `available_notional`, `collateral`, `perp_collateral`, `collateral_id`, `funding_payments` | | in `account.py` |
# | `place_order`, `cancel_order`, `cancel_orders`, `replace_order`, `replace_orders`, `cancel_open_orders` | | in `trading.py` |

# %% [markdown]
# ## Catalogue
#
# Every id the verified methods returned, minus what the catalogue translates for this platform.

# %%
from sdk_dev.catalogue import Ids, gap, load_catalogue

missing = gap(
  'phoenix',
  Ids(perp_markets={f'perp:{name}' for name in names}, assets={'USDC'}),
  load_catalogue(),
)
missing
