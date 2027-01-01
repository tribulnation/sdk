# %% [markdown]
# # GMX `market` PoC: public data
#
# The market data half of the SDK `market` surface over `typed_gmx`, one method per cell, each run live through the package without credentials. The rules, and how a typed-client issue is reported in `typed-client-issues.md`, are in `.agents/skills/sdk-poc/SKILL.md`.
#
# GMX's perpetuals trade against a pool, at the oracle price plus a price impact, on Arbitrum. The one exchange is `arbitrum-usdc`, the pools whose short token is native USDC, with market ids like `arbitrum-usdc:0x70d95587d40A2caf56bd97485aB3Eec10Bee6336`: the address of the market token, here of `ETH/USD [WETH-USDC]`.

# %%
import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from tribulnation.gmx import GMXMarket
from tribulnation.sdk.core import NotSupported
from tribulnation.sdk.market import Book, PerpStats

venue = await GMXMarket.new().__aenter__()
testnet = await GMXMarket.new(venue='gmx_testnet').__aenter__()
client = venue.shared.client
"""The typed client, for the venue's own answers beside the mapped ones."""
perp = venue.perp
MARKETS = [
  'arbitrum-usdc:0x70d95587d40A2caf56bd97485aB3Eec10Bee6336',
  'arbitrum-usdc:0x0Bb2a83F995E1E1eae9D7fDCE68Ab1ac55b2cc85',
  'arbitrum-usdc:0x0Df2BE76F517BCF0000AbfFcB6344B3b2aC4Cc4f',
]
"""ETH, kPEPE and GOLD, each on the pool of WETH and USDC."""

end = datetime.now(timezone.utc)
start = end - timedelta(days=1)
[await v.exchanges() for v in (venue, testnet)]

# %% [markdown]
# ## Surface
#
# Every endpoint the mapping uses, and the ones it leaves aside.

# %%
from sdk_dev.surface import surface

print(
  surface(
    'typed_gmx',
    'GMX',
    grep=r'api\.(markets|tokens|pairs)|oracle\.markets|indexer\.query|streams\.book',
  )
)

# %% [markdown]
# ## `markets`
#
# `api.markets.list` and `api.markets.config`: the perpetuals that are listed, not disabled, and whose pool has USDC as its short token.
#
# Live, 2026-12-27 about 11:32 UTC: 150 rows, 5 swap-only, 117 listed; 6 on the testnet.

# %%
rows = await client.api.markets.list()
listed = await perp.markets()
{
  'rows': len(rows),
  'swap-only': sum(row['isSpotOnly'] for row in rows),
  'listed': len(listed),
  'testnet': await testnet.perp.markets(),
  'first': listed[:3],
}

# %% [markdown]
# ## `market`
#
# GMX's name, an address without its checksum, and another pool are refused.
#
# Live, 2026-12-31: `gmx:arbitrum-usdc:arbitrum-usdc:0x70d95587d40A2caf56bd97485aB3Eec10Bee6336` opens; the three others raise `ValueError`.


# %%
async def opened(market_id: str) -> str:
  """The full id of a market, or why it is refused."""
  try:
    return (await perp.market(market_id)).id
  except ValueError as error:
    return f'ValueError: {error}'


REFUSED = (
  'arbitrum-usdc:ETH/USD [WETH-USDC]',
  MARKETS[0].lower(),
  'arbitrum-usdc:0xc9ED746D613eEfC0F196658f6030e90482593004',
)
[await opened(id) for id in (MARKETS[0], *REFUSED)]

# %% [markdown]
# ## `rules`
#
# GMX publishes no tick or step: they are the contracts' integer units, a price having 30 decimals less the token's. `min_value` is `minPositionSizeUsd`. `api`: listed, not disabled, and the session not closed (`oracle.markets.state`). `fees` is `None`, since the rate depends on the balance of longs and shorts; `details` has both.
#
# Live: `api` true and a minimum of 1 USD on all 117. ETH tick 1e-12, step 1e-18. The rates are 0.04% and 0.06% on 111 markets, up to 0.06% and 0.08% on the others.

# %%
rules = {id: await (await perp.market(id)).rules() for id in listed}
{
  'api': Counter(r.api for r in rules.values()),
  'minimum': Counter(r.min_value for r in rules.values()),
  'fee rates': Counter(
    tuple(
      Decimal(r.details['config'][f'positionFeeFactorForBalanceWas{side}']) / 10**30
      for side in ('Improved', 'NotImproved')
    )
    for r in rules.values()
  ),
  **{id: (rules[id].tick_size, rules[id].step_size) for id in MARKETS},
}

# %% [markdown]
# ## `tickers`
#
# `last` is the newest fill of the past 24 hours, one `indexer.query` for every market. The filter on `sizeDeltaUsd` leaves out orders that only move collateral. The volume is `target_volume` of `api.pairs.list`, joined by address, since that service names the markets differently. No bid or ask: nothing fills at the oracle's. No base volume: GMX derives it from the last price.
#
# Live: 117 markets, 36 without a fill and without volume; ETH 1593.78 and 2,040,928 USD, GOLD 3646.87 and 92,988 USD, kPEPE none.

# %%
tickers = await perp.tickers()
{
  'markets': len(tickers),
  'without a fill': sum(ticker.last is None for ticker in tickers.values()),
  'without volume': sum(ticker.quote_volume_24h == 0 for ticker in tickers.values()),
  'without a figure': sum(t.quote_volume_24h is None for t in tickers.values()),
  **{id: (tickers[id].last, tickers[id].quote_volume_24h) for id in MARKETS},
}

# %% [markdown]
# ## `perp_stats`
#
# One `api.markets.tickers` for every market. GMX has one price for index and mark. Open interest is longs plus shorts in tokens: both trade against the pool. Funding stays empty: longs and shorts pay different rates, each with a borrowing rate on top.
#
# Live: 117 markets. ETH 1590.62, open interest 4194.72 ETH. Funding per hour on ETH: longs receive 0.00179%, shorts pay 0.00173% and 0.00081% of borrowing.


# %%
def trimmed(stats: PerpStats) -> tuple[Decimal | None, ...]:
  """Index, mark, open interest and funding."""
  return (stats.index, stats.mark, stats.open_interest, stats.funding)


stats = await perp.perp_stats()
{'markets': len(stats), **{id: trimmed(stats[id]) for id in MARKETS}}

# %%
# The rates of each side, per hour in %: neither funding rate is minus the other.
{
  row['symbol']: tuple(
    Decimal(rate) / 10**28
    for rate in (
      row['fundingRateLong'],
      row['fundingRateShort'],
      row['borrowingRateLong'],
      row['borrowingRateShort'],
    )
  )
  for row in await client.api.markets.tickers()
  if f'arbitrum-usdc:{row["marketTokenAddress"]}' in MARKETS
}

# %% [markdown]
# ## `index`
#
# `markPrice` of `api.markets.tickers`, for that market alone and read again each time. `kPEPE` is priced per 1 PEPE.
#
# Live: a price on all 117; ETH 1590.62, kPEPE 0.000003793968, GOLD 3647.395.

# %%
indexes = {id: await (await perp.market(id)).index() for id in listed}
{'markets': len(indexes), **{id: indexes[id] for id in MARKETS}}

# %% [markdown]
# ## `depth`
#
# `api.markets.book`: GMX's own price impact as levels, before fees, for an order that opens a position. The testnet has none.
#
# Live: 117 books, none crossed, 5 empty: the markets without room to open. ETH had 16 levels a side; buying 1,000 USD would fill at 1591.04 and 1 million at 1591.63.

# %%
limit = asyncio.Semaphore(4)


async def book_of(market_id: str) -> Book:
  """A market's book, a few at a time."""
  async with limit:
    return await (await perp.market(market_id)).depth()


books = dict(zip(listed, await asyncio.gather(*map(book_of, listed))))
two_sided = [book for book in books.values() if book.asks and book.bids]
eth = books[MARKETS[0]]
try:
  await (await testnet.perp.market((await testnet.perp.markets())[0])).depth()
except NotSupported as error:
  print(error)
{
  'books': len(books),
  'empty': [id for id, book in books.items() if not book.asks and not book.bids],
  'crossed': sum(book.best_ask.price <= book.best_bid.price for book in two_sided),
  'levels': (len(eth.asks), len(eth.bids)),
  'ETH by USD': {
    usd: (eth.market_sell_price(notional=usd), eth.market_buy_price(notional=usd))
    for usd in map(Decimal, (1_000, 100_000, 1_000_000))
  },
}

# %% [markdown]
# ## `depth_stream`
#
# `streams.book`: each frame is a whole book. GMX closes every connection after 12 to 18 minutes, and the stream goes on over a new one. Here the connection is closed after 30 of the 60 seconds.
#
# Live: ETH had 40 books before the close and 44 after it, GOLD 15 and 16. The next book came 0.3 to 0.4 seconds after the connection was closed.

# %%
loop = asyncio.get_running_loop()
arrivals: dict[str, list[float]] = {id: [] for id in MARKETS}


async def follow(market_id: str):
  """Note when each book of a market arrives."""
  async with (await perp.market(market_id)).depth_stream() as stream:
    async for _ in stream:
      arrivals[market_id].append(loop.time())


followers = [asyncio.create_task(follow(id)) for id in MARKETS]
await asyncio.sleep(30)
socket = client.streams_client.socket
assert socket is not None
connection = await socket.ws
await connection.close()
closed = loop.time()
await asyncio.sleep(30)
alive = [not task.done() for task in followers]
reopened = await socket.ws is not connection
for task in followers:
  task.cancel()
await asyncio.gather(*followers, return_exceptions=True)
{
  'still open': alive,
  'new connection': reopened,
  **{
    id: {
      'before': sum(time <= closed for time in times),
      'after': sum(time > closed for time in times),
      'seconds to the next book': round(
        min(t for t in times if t > closed) - closed, 2
      ),
    }
    for id, times in arrivals.items()
  },
}

# %% [markdown]
# ## `remaining_position_limit`
#
# `capacityLong` and `capacityShort` of `api.markets.tickers`, in USD: what GMX checks an order against, the same for every account.
#
# Live: ETH 31.3 million USD long and 27.7 million short; no room on NEAR, ZEC, XRP, HYPE and MET.

# %%
shared = timedelta(minutes=1)
limits = {
  id: await (await perp.market(id)).remaining_position_limit(ttl=shared)
  for id in listed
}
{
  'markets': len(limits),
  'without room on a side': [
    id for id, room in limits.items() if room.long == 0 or room.short == 0
  ],
  **{id: limits[id] for id in MARKETS},
}

# %% [markdown]
# ## Not supported
#
# 1. `candles`: GMX's are of the oracle price, not of trades.
# 2. `next_funding`, `funding_rates`, `funding_payments`: funding accrues every second, at one rate per side, with no settlements.
#
# Live: each method raises its reason.

# %%
market = await perp.market(MARKETS[0])
calls: dict[str, Callable[[], Awaitable[object]]] = {
  'candles': lambda: market.candles('1h', start, end),
  'next_funding': lambda: market.next_funding(),
  'funding_rates': lambda: market.funding_rates(start, end),
  'funding_payments': lambda: market.funding_payments(start, end),
}
reasons: dict[str, str] = {}
for name, call in calls.items():
  try:
    await call()
  except NotImplementedError as error:
    reasons[name] = str(error)
reasons

# %% [markdown]
# ## Coverage
#
# Account reads, history and orders are not part of this script.
#
# | method | status | note |
# |---|---|---|
# | `exchanges`, `markets`, `market` | verified | a delisted or disabled market was never seen |
# | `rules` | verified | without `fees`; a closed session was never seen |
# | `tickers` | verified | last fill of the past 24 hours, and USD volume |
# | `perp_stats` | verified | index, mark, open interest; no funding |
# | `index` | verified | |
# | `depth`, `depth_stream` | verified | indicative; not on the testnet |
# | `remaining_position_limit` | verified | |
# | `candles` | not supported | oracle prices |
# | `next_funding`, `funding_rates`, `funding_payments` | not supported | continuous, one rate per side |

# %% [markdown]
# ## Catalogue
#
# Every id the methods above returned, minus what the catalogue has for this platform. Anything listed is a catalogue addition to make.
#
# Live: all of them, the asset `USDC` and the 117 markets: the catalogue has the `gmx` platform, without translations yet.

# %%
from sdk_dev.catalogue import Ids, gap, load_catalogue

missing = gap('gmx', Ids(perp_markets=set(listed), assets={'USDC'}), load_catalogue())
{'assets': missing.assets, 'perp_markets': missing.perp_markets}

# %%
await testnet.__aexit__(None, None, None)
await venue.__aexit__(None, None, None)
