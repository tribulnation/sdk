# %% [markdown]
# # bitstamp `market` PoC: public data
#
# Maps `typed_bitstamp` onto the public half of the SDK `market` surface, one method per cell, each executed live without credentials. Account reads and orders are in `private.py`. The rules, and how a typed-client issue is reported in `typed-client-issues.md`, are in `.agents/skills/sdk-poc/SKILL.md`.
#
# A market's ID is its name (`BTC/USD`, `BTC/USD-PERP`). Requests and channels take its symbol (`btcusd`), read from the same `market.markets` row.

# %%
import asyncio
from collections import Counter
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from typed_bitstamp import Bitstamp
from typed_bitstamp.market.order_book import MarketOrderBook
from typed_bitstamp.streams.public.order_book import OrderBookSnapshot
from typed_core.exceptions import ApiError
from typing_extensions import Literal, Mapping

from tribulnation.sdk.market import (
  Book,
  Candle,
  CandleInterval,
  PerpStats,
  Ticker,
  candle_width,
  candle_windows,
)

client = Bitstamp.new(public=True)

MARKETS = ['BTC/USD', 'BTC/USD-PERP']
PERPS = ['BTC/USD-PERP', 'GOLD/USD-PERP', 'QQQ/USD-PERP']
"""One perpetual whose index is always published, and two whose index has market hours."""
EMPTY_SIDE = ['BIO/USD', 'EURCV/USDT', 'PNUT/USD']
"""Two open markets that often have no asks, and a disabled one without orders."""

midnight = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)

# %% [markdown]
# ## Surface
#
# The public endpoints the mapping below uses.

# %%
from sdk_dev.surface import surface

print(
  surface(
    'typed_bitstamp',
    'Bitstamp',
    grep=r'^market\.(markets|tickers?|order_book|ohlc|funding_rate(_history)?)$|^streams\.public\.order_book$|^derivatives\.market_hours$',
  )
)

# %% [markdown]
# ## `markets`
#
# `market.markets`, without an entity: spot, and linear perpetuals with contracts of one base unit, so that amounts are always in base units.

# %%
listed = {row['name']: row for row in await client.market.markets()}
SYMBOL = {name: row['market_symbol'] for name, row in listed.items()}


async def markets(kind: Literal['spot', 'perp']) -> list[str]:
  """Every market name of one kind, disabled ones included."""
  if kind == 'spot':
    return [name for name, row in listed.items() if row['market_type'] == 'SPOT']
  else:
    return [
      name
      for name, row in listed.items()
      if row.get('payoff_type') == 'Linear' and row.get('contract_size') == 1
    ]


{
  'listed': len(listed),
  'spot': len(await markets('spot')),
  'perp': len(await markets('perp')),
  'disabled': [n for n, row in listed.items() if row['trading'] == 'Disabled'],
  'with market hours': [n for n, row in listed.items() if row.get('has_market_hours')],
}

# %% [markdown]
# ## `depth`
#
# `market.order_book` with `group=1`, the total amount at each price. It takes no limit, so `levels` trims the whole book. Where a side has no orders, Bitstamp leaves its field out.


# %%
def parse_book(raw: MarketOrderBook | OrderBookSnapshot) -> Book:
  """A book from REST or from the channel: rows of price and base amount."""
  return Book(
    bids=[Book.Entry(row[0], row[1]) for row in raw.get('bids', [])],
    asks=[Book.Entry(row[0], row[1]) for row in raw.get('asks', [])],
    time=raw['microtimestamp'],
  )


async def depth(market_id: str, /, *, levels: int | None = None) -> Book:
  """The aggregated book, whole unless `levels` is given."""
  book = parse_book(await client.market.order_book(SYMBOL[market_id], group=1))
  return book if levels is None else book.limit(levels)


for market_id in [*MARKETS, *EMPTY_SIDE]:
  book = await depth(market_id)
  print(
    market_id, book.time, book.bids[:1], len(book.bids), book.asks[:1], len(book.asks)
  )

# %% [markdown]
# ## `depth_stream`
#
# The `order_book` channel: every message is a whole snapshot of up to 100 levels per side. The last three markets show what a subscriber sees where a side is empty.


# %%
async def depth_stream(market_id: str, /, *, updates: int) -> list[Book]:
  """The first `updates` books of the channel."""
  books: list[Book] = []
  async with client.streams.public.order_book(SYMBOL[market_id]) as stream:
    async for message in stream:
      books.append(parse_book(message['data']))
      if len(books) == updates:
        break
  return books


for market_id in MARKETS:
  books = await depth_stream(market_id, updates=3)
  print(market_id, [(str(b.time), len(b.bids), len(b.asks)) for b in books])
for market_id in EMPTY_SIDE:
  try:
    print(market_id, await asyncio.wait_for(depth_stream(market_id, updates=1), 10))
  except TimeoutError:
    print(market_id, 'no message in 10 seconds')

# %% [markdown]
# ## `tickers`
#
# `market.tickers`: one request for every market. A bid or ask of `0` means that there is no such order. The quote volume is not published.


# %%
def price(value: Decimal) -> Decimal | None:
  """A bid or ask, `None` where Bitstamp sends `0`."""
  if value:
    return value


async def tickers() -> Mapping[str, Ticker]:
  """The ticker of every market by name."""
  return {
    row['market']: Ticker(
      last=row['last'],
      bid=price(row['bid']),
      ask=price(row['ask']),
      base_volume_24h=row['volume'],
    )
    for row in await client.market.tickers()
  }


all_tickers = await tickers()
print(
  {
    'tickers': len(all_tickers),
    'not in markets': sorted(set(all_tickers) - set(listed)),
    'without ticker': sorted(set(listed) - set(all_tickers)),
    'without bid or ask': sum(None in (t.bid, t.ask) for t in all_tickers.values()),
    'last of 0': sum(t.last == 0 for t in all_tickers.values()),
  }
)
{name: all_tickers[name] for name in MARKETS}

# %% [markdown]
# ## `candles`
#
# `market.ohlc`, one request per window of 1,000 candles. Bitstamp ignores `start` when `end` is given and counts `limit` candles back from `end`, so each window sends its last second and its number of candles.

# %%
STEPS: Mapping[CandleInterval, Literal[60, 300, 900, 3600, 14400, 86400]] = {
  '1m': 60,
  '5m': 300,
  '15m': 900,
  '1h': 3600,
  '4h': 14400,
  '1d': 86400,
}


async def candles(
  market_id: str, /, interval: CandleInterval, start: datetime, end: datetime
) -> list[Candle]:
  """The candles that open in `[start, end)`."""
  result: list[Candle] = []
  for lower, upper in candle_windows(start, end, interval, size=1000):
    reply = await client.market.ohlc(
      SYMBOL[market_id],
      step=STEPS[interval],
      limit=-((lower - upper) // candle_width(interval)),
      end=(upper - timedelta(microseconds=1)).replace(microsecond=0),
    )
    result += [
      Candle(
        time=row['timestamp'],
        open=row['open'],
        high=row['high'],
        low=row['low'],
        close=row['close'],
        volume=row['volume'],
      )
      for row in reply['data']['ohlc']
      if lower <= row['timestamp'] < upper
    ]
  return result


epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
for market_id in MARKETS:
  for interval in STEPS:
    width = candle_width(interval)
    # The 1m range takes two requests; the others end three candles after midnight today.
    start = midnight - width * (1002 if interval == '1m' else 5)
    end = midnight if interval == '1m' else midnight + width * 3
    rows = await candles(market_id, interval, start, end)
    grid = [start + width * i for i in range((end - start) // width)]
    print(
      market_id,
      interval,
      {
        'asked': len(grid),
        'got': len(rows),
        'in order, no gap': [row.time for row in rows] == grid[: len(rows)],
        'on the UTC grid': all(
          (row.time - epoch) % width == timedelta() for row in rows
        ),
      },
    )
await candles('BTC/USD', '1d', midnight - timedelta(days=2), midnight)

# %% [markdown]
# ## `index`
#
# `market.ticker`: `index_price`. The schedule shows whether the index was being published at that moment.


# %%
async def index(market_id: str, /) -> Decimal | None:
  """The index price of a perpetual, `None` where Bitstamp sends none."""
  return (await client.market.ticker(SYMBOL[market_id])).get('index_price')


for market_id in PERPS:
  print(market_id, await index(market_id))
for market_id in PERPS[1:]:
  hours = await client.derivatives.market_hours(SYMBOL[market_id])
  print(
    market_id,
    {
      k: v
      for k, v in hours['reference_index_publishing_hours'].items()
      if k != 'schedule'
    },
  )

# %% [markdown]
# ## `perp_stats`
#
# `market.tickers`: index, mark and open interest, which is in base units. The funding fields stay unset for the reasons under `next_funding`.


# %%
async def perp_stats() -> Mapping[str, PerpStats]:
  """Every perpetual with an index price, from one request."""
  names = await markets('perp')
  return {
    row['market']: PerpStats(
      index=index_price,
      mark=row.get('mark_price'),
      open_interest=row.get('open_interest'),
    )
    for row in await client.market.tickers()
    if row['market'] in names and (index_price := row.get('index_price')) is not None
  }


stats = await perp_stats()
print(
  {
    'perpetuals': len(stats),
    'without mark': [n for n, s in stats.items() if s.mark is None],
    'without open interest': [n for n, s in stats.items() if s.open_interest is None],
  }
)
{name: stats[name] for name in PERPS}

# %% [markdown]
# ## `rules`
#
# Not mapped: `Rules.fee_asset` is missing. `market.markets` gives the decimals and the order limits, but nothing says in which currency a fee is charged, and `None` may not stand for an unknown asset.

# %%
{name: listed[name] for name in MARKETS}

# %% [markdown]
# ## `next_funding`
#
# Not mapped: two facts are missing. `market.funding_rate` gives a rate and the time of the next charge, but not the interval, which `NextFunding` requires, nor whether longs or shorts pay a positive rate.

# %%
[await client.market.funding_rate(SYMBOL[name]) for name in PERPS]

# %% [markdown]
# ## `funding_rates`
#
# Not mapped: `market.funding_rate_history` does not say whether longs or shorts pay a positive rate. The time between charges is counted, in hours, as evidence about the interval. The last request asks for a range without charges.

# %%
for name in PERPS:
  history = (await client.market.funding_rate_history(SYMBOL[name], limit=100))[
    'funding_rate_history'
  ]
  times = [row['timestamp'] for row in history]
  hours = Counter(
    round((b - a) / timedelta(hours=1), 2) for a, b in zip(times, times[1:])
  )
  print(name, len(history), 'charges, hours apart:', dict(hours))
  print(
    'charges of 0, by UTC hour:',
    Counter(t.hour for t, row in zip(times, history) if not row['funding_rate']),
  )
  print([(str(row['timestamp']), str(row['funding_rate'])) for row in history[-6:]])

try:
  await client.market.funding_rate_history(
    SYMBOL['BTC/USD-PERP'],
    since_timestamp=midnight + timedelta(hours=1),
    until_timestamp=midnight + timedelta(hours=2),
  )
except ApiError as error:
  print('range without charges:', repr(error))

# %% [markdown]
# ## Coverage
#
# Status is one of `verified` (executed live, real data), `empty` (executed live, nothing to show on this account), `blocked` (a typed-client issue in `typed-client-issues.md`), `not supported` (the venue has no such data) or `not attempted`. All cells ran on 2026-12-23 without credentials.
#
# | method | status | note |
# |---|---|---|
# | `markets` | verified | 254 spot markets, `PNUT/USD` and `PNUT/EUR` disabled among them, and 24 perpetuals |
# | `depth` | verified | the whole book: about 1,500 bids and 4,900 asks on `BTC/USD`, 220 and 95 on `BTC/USD-PERP`; a side without orders is empty, as on `PNUT/USD` |
# | `depth_stream` | verified | whole snapshots, up to 100 levels per side; an empty side is an empty list. Subscribing does not always bring a first snapshot: `EURCV/USDT` and `PNUT/USD` sent nothing in 10 seconds |
# | `tickers` | verified | all 278 markets from one request; 10 had a bid or ask of `0`; no quote volume |
# | `candles` | verified | the six intervals on both markets, on the UTC grid (`4h` and `1d` from midnight), without gaps across two requests; candles that do not exist yet are left out |
# | `index` | verified | read while the index of all three was being published; not seen during closed hours |
# | `perp_stats` | verified | index, mark and open interest on all 24; funding fields unset, see `next_funding` |
# | `rules` | not attempted | missing fact: the currency in which fees are charged |
# | `next_funding` | not attempted | missing facts: the interval, and which side pays a positive rate. Past charges are listed every 8 hours, but all 33 of gold's at 00:00 UTC were `0`, and its next charge was announced for 08:00, not 00:00 |
# | `funding_rates` | not attempted | missing fact: which side pays a positive rate. A range without charges raises `ApiError` (400 without a code, "Cannot fetch funding rate history for market ...") |
#
# Account reads and orders have their own table in `private.py`.

# %% [markdown]
# ## Catalogue
#
# Every ID the verified methods returned, minus what the catalogue translates for this platform. Anything listed is a catalogue addition to make, not something to rename here: the SDK emits venue-native IDs and the catalogue maps them.

# %%
from sdk_dev.catalogue import Ids, gap, load_catalogue

ids = Ids(
  spot_markets={f'spot:{name}' for name in await markets('spot')},
  perp_markets={f'perp:{name}' for name in await markets('perp')},
  assets={
    asset
    for row in listed.values()
    for asset in (row['base_currency'], row['counter_currency'])
  },
)
gap('bitstamp', ids, load_catalogue())
