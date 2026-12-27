# %% [markdown]
# # gTrade `market` PoC: public data
#
# The market data half of the SDK `market` surface over `typed_gtrade`, one method per cell, each run live through the package without credentials. The rules, and how a typed-client issue is reported in `typed-client-issues.md`, are in `.agents/skills/sdk-poc/SKILL.md`.
#
# gTrade's perpetuals are synthetic: a trade opens against a vault at the oracle price plus an impact, on Arbitrum. There is no order book, so `depth` is computed. The one exchange is `arbitrum-usdc`, the USDC-margined trades, with market ids like `arbitrum-usdc:BTC/USD`. "Live" quotes below are trimmed output of the run on 2026-12-23, about 16:00 UTC.

# %%
from collections import Counter
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from tribulnation.gtrade import GTradeMarket
from tribulnation.sdk.core import MissingData
from tribulnation.sdk.market import PerpStats, Rules

venue = await GTradeMarket.new().__aenter__()
client = venue.shared.client
"""The typed client, for the venue's own answers beside the mapped ones."""
perp = venue.perp
MARKETS = [f'arbitrum-usdc:{pair}' for pair in ('BTC/USD', 'LINK/USD', 'AAPL/USD')]
DELISTED = 'arbitrum-usdc:MATIC/USD'

end = datetime.now(timezone.utc)
start = end - timedelta(days=1)
await venue.exchanges()

# %% [markdown]
# ## Surface
#
# Every endpoint the mapping uses, and the ones it leaves aside.

# %%
from sdk_dev.surface import surface

print(
  surface(
    'typed_gtrade',
    'GTrade',
    grep=r'trading\.markets|trading_variables\.by_keys|trading_history\.trades|holding_rates',
  )
)

# %% [markdown]
# ## `markets`
#
# `trading.markets.list`: every pair, delisted ones included. The venue delists or disables a pair by setting its maximum leverage below its minimum; `isOpen` stays true. Pairs quoted in another currency are left out: they are sized in USD notional.
#
# Live: 503 rows, 124 listed, 34 not quoted in USD, `isOpen` true on all 503.

# %%
rows = await client.trading.markets.list()
listed = await perp.markets()
{
  'rows': len(rows),
  'listed': len(listed),
  'not quoted in USD': sum(row['quote'] != 'USD' for row in rows),
  'isOpen': Counter(row['isOpen'] for row in rows),
  'first': listed[:3],
}

# %% [markdown]
# ## `market`
#
# A delisted market still opens, since a position on it can be closed. Another spelling, exchange or quote is refused.
#
# Live: `gtrade:arbitrum-usdc:arbitrum-usdc:MATIC/USD` opens; `BTC/USD` and `arbitrum-usdc:USD/JPY` raise `ValueError`.


# %%
async def opened(market_id: str) -> str:
  """The full id of a market, or why it is refused."""
  try:
    return (await perp.market(market_id)).id
  except ValueError as error:
    return f'ValueError: {error}'


[await opened(id) for id in (MARKETS[0], DELISTED, 'BTC/USD', 'arbitrum-usdc:USD/JPY')]

# %% [markdown]
# ## `rules`
#
# `pricePrecision` and `sizePrecision` are decimals. `minPositionUsd` is the smallest order at the lowest leverage. One fee rate for makers and takers; `fees` is `None` if closing ever costs another rate than opening. `api`: listed, and `isOpen` (the session).
#
# Live: BTC tick 0.1, step 0.00001, minimum 0.550001375 USD, fee 0.00035, `api` true; delisted MATIC `api` false. Opening and closing cost the same on all 503.


# %%
async def rules(market_id: str) -> Rules:
  """The market's rules."""
  return await (await perp.market(market_id)).rules()


{
  id: (r.tick_size, r.step_size, r.min_value, r.fees and r.fees.taker_buy, r.api)
  for id in [*MARKETS, DELISTED]
  for r in [await rules(id)]
}

# %%
# Whether opening and closing cost the same, over every market.
Counter(row['fees']['openFeeRate'] == row['fees']['closeFeeRate'] for row in rows)

# %% [markdown]
# ## `tickers`
#
# `backend_global.trading_history.trades('24h')`, one request for every market: the newest USDC fill of each. Leverage updates and profit withdrawals are in the feed and are not fills. The list is newest first except for a few neighbours one second out of order, so the newest is taken by date. No bid or ask without a book, and no volume: the venue's 24h figure counts whole positions on every size or leverage change.
#
# Live: 124 markets, 42 of them without a fill; BTC 46523.58, LINK 7.563, AAPL `None`. 101 leverage updates and 49 withdrawals were skipped; 6 pairs of neighbours were out of order.

# %%
tickers = await perp.tickers()
fills = await client.backend_global.trading_history.trades('24h', chain_id=42161)
{
  'markets': len(tickers),
  'without a fill': sum(ticker.last is None for ticker in tickers.values()),
  'actions': Counter(row['action'] for row in fills),
  'out of order': sum(a['date'] < b['date'] for a, b in zip(fills, fills[1:])),
  **{id: tickers[id].last for id in MARKETS},
}

# %% [markdown]
# ## `perp_stats`
#
# Index and mark from `trading.markets.prices`; open interest from `backend.trading_variables.by_keys`, `token` of the USDC collateral's `pairOis`, in base units, longs plus shorts, by `pairIndex`. The Hyperliquid-shaped read has the same figure, but answers zero for a pair while it has no price for it. Funding stays empty: longs and shorts pay different rates. Reading every market leaves out those without a price now.
#
# Live: 122 of 124 markets (BRUN and COMP had no price at that moment). BTC index and mark 46675.7, open interest 5.48726 BTC. Hourly funding on BTC: longs pay 0.00000725, shorts receive 0.0000153.


# %%
def trimmed(stats: PerpStats) -> tuple[Decimal | None, ...]:
  """Index, mark, open interest and funding."""
  return (stats.index, stats.mark, stats.open_interest, stats.funding)


stats = await perp.perp_stats()
{
  'markets': len(stats),
  'without a price now': sorted(set(listed) - set(stats)),
  **{id: trimmed(stats[id]) for id in MARKETS if id in stats},
}

# %%
# The long and the short rate per hour, beside each other: neither is minus the other.
{
  row['symbol']: (
    row['funding']['fundingRateLongHourly'],
    row['funding']['fundingRateShortHourly'],
  )
  for row in rows
  if f'arbitrum-usdc:{row["symbol"]}' in MARKETS
}

# %% [markdown]
# ## `index`
#
# `trading.markets.prices`, the price liquidations use, read again each time. A market the venue has no price for now raises `MissingData`.
#
# Live: BTC 46675.7, LINK 7.62357, AAPL 341.22; BRUN raised `MissingData`.


# %%
async def index(market_id: str) -> Decimal | str:
  """The market's index, or that it is missing."""
  try:
    return await (await perp.market(market_id)).index()
  except MissingData as error:
    return f'MissingData: {error}'


{id: await index(id) for id in [*MARKETS, *sorted(set(listed) - set(stats))[:1]]}

# %% [markdown]
# ## `depth`, `depth_stream`
#
# No orders rest on gTrade. The book is computed from the venue's price formula, out of `trading.markets.prices` (the `prices` channel for the stream) and `backend.trading_variables.get`, so `market_buy_price` is the fill price of an opening order. The venue's own book endpoint is not used: it puts most markets' levels 100 times too far from the mark.
#
# Live, on 2026-12-24: LINK had 72 bid and 71 ask levels, from 7.75407 and 7.75408. Buying 10,000 USD would fill at 7.75495 and 1 million at 7.84973. The first ask of the venue's endpoint was 1.3% above the mark.

# %%
link = await perp.market('arbitrum-usdc:LINK/USD')
book = await link.depth()
ours = {
  usd: book.market_buy_price(notional=Decimal(usd)) for usd in (100, 10_000, 1_000_000)
}
theirs = await client.trading.markets.book('LINK/USD', levels=1)
async with link.depth_stream(levels=1) as books:
  streamed = await anext(aiter(books))
(
  len(book.bids),
  len(book.asks),
  ours,
  streamed,
  theirs['asks'][0]['price'] / theirs['markPrice'] - 1,
)

# %% [markdown]
# ## Not supported
#
# 1. `candles`: the venue's are of the mark price, without volume.
# 2. `next_funding`, `funding_rates`, `funding_payments`: funding accrues continuously, at one rate per side, with no settlements.
# 3. `perp_collateral`, `collateral` of a market: every trade holds its own.
#
# Live: each method raises its reason.

# %%
calls: dict[str, Callable[[], Awaitable[object]]] = {
  'candles': lambda: link.candles('1h', start, end),
  'next_funding': lambda: link.next_funding(),
  'funding_rates': lambda: link.funding_rates(start, end),
  'funding_payments': lambda: link.funding_payments(start, end),
  'perp_collateral': lambda: link.perp_collateral(),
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
# | `exchanges`, `markets`, `market` | verified | listed: `maxLeverage >= minLeverage`, quoted in USD |
# | `rules` | verified | a closed session (`isOpen` false) was never seen |
# | `tickers` | verified | last fill of the past 24 hours only |
# | `perp_stats` | verified | index, mark, open interest; no funding |
# | `index` | verified | |
# | `depth`, `depth_stream` | verified | virtual, from the venue's price formula; equal to the contract's own figures |
# | `candles` | not supported | mark prices, no volume |
# | `next_funding`, `funding_rates`, `funding_payments` | not supported | continuous, one rate per side |
# | `perp_collateral`, `collateral` of a market | not supported | margin is per trade |

# %% [markdown]
# ## Catalogue
#
# Every id the methods above returned, minus what the catalogue has for this platform. Anything listed is a catalogue addition to make.
#
# Live: the asset `USDC`, and eight markets: 1000BONK, ANTH, BRUN, BTC1000, ETH1000, OPENAI, POLDEGEN and TTWO, all /USD.

# %%
from sdk_dev.catalogue import Ids, gap, load_catalogue

missing = gap(
  'gtrade', Ids(perp_markets=set(listed), assets={'USDC'}), load_catalogue()
)
{'assets': missing.assets, 'perp_markets': missing.perp_markets}

# %%
await venue.__aexit__(None, None, None)
