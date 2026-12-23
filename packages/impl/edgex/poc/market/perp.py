# %% [markdown]
# # edgex `market` PoC
#
# Maps `typed_edgex` onto the SDK `market` surface, one method per cell, the public ones executed live. The rules, and how a typed-client issue is reported in `typed-client-issues.md`, are in `.agents/skills/sdk-poc/SKILL.md`.
#
# Public market data only, without a key. No account was available, so the cells that need one are left unmapped and are not yet verified on a live account. Market ids are contract names (`BTCUSDC`); every call takes the numeric `contractId`, resolved from `meta.metadata`.

# %%
from contextlib import AsyncExitStack, asynccontextmanager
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

from typed_edgex import EdgeX
from typed_edgex.quote.depth import OrderBook
from typed_edgex.streams.depth import DepthMessage, StreamDepth

from tribulnation.sdk.core import OverflowPolicy
from tribulnation.sdk.market import (
  POSITION_LIMIT_TTL,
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
)

stack = AsyncExitStack()
client = await stack.enter_async_context(EdgeX.new(public=True))
contracts = {
  c['contractName']: c for c in (await client.meta.metadata())['contractList']
}
"""Every contract by name, the ones edgeX does not display included."""

MARKETS = ['BTCUSDC', 'ETHUSDC']

end = datetime.now(timezone.utc)
start = end - timedelta(days=2)

# %% [markdown]
# ## Surface
#
# What the client exposes. Widen or narrow the filter until every endpoint the mapping below uses is listed here.

# %%
from sdk_dev.surface import surface

print(
  surface(
    'typed_edgex',
    'EdgeX',
    grep=r'meta\.metadata|quote\.(ticker|depth|kline)|funding\.history|streams\.(depth|tickers)',
  )
)


# %% [markdown]
# ## `markets`
#
# List available markets.


# %%
async def markets() -> Sequence[str]:
  return [name for name, c in contracts.items() if c['enableDisplay']]


len(await markets()), len(contracts)


# %% [markdown]
# ## `depth`
#
# Fetch the market order book.


# %%
def parse_book(row: OrderBook | StreamDepth) -> Book:
  return Book(
    bids=[Book.Entry(level['price'], level['size']) for level in row['bids']],
    asks=[Book.Entry(level['price'], level['size']) for level in row['asks']],
  )


async def depth(
  market_id: str, /, *, levels: int | None = None, settings: Settings = {}
) -> Book:
  level = 15 if levels is not None and levels <= 15 else 200
  [row] = await client.quote.depth(contracts[market_id]['contractId'], level=level)
  book = parse_book(row)
  return book if levels is None else book.limit(levels)


{market_id: await depth(market_id, levels=2) for market_id in MARKETS}


# %% [markdown]
# ## `depth_stream`
#
# Subscribe to the market order book. A snapshot, then the levels that change, `0` removing one; an update starts at the version the last message ended at.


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
  async def books(stream: AsyncIterable[DepthMessage]) -> AsyncIterable[Book]:
    book, version = Book(), None
    async for message in stream:
      for row in message['data']:
        if message['dataType'] == 'Snapshot':
          book = parse_book(row)
        else:
          assert row['startVersion'] == version, 'skipped updates'
          book.update(parse_book(row))
        version = row['endVersion']
        yield book.frozen()

  async with client.streams.depth(
    contracts[market_id]['contractId'], level=200
  ) as stream:
    yield books(stream)


async with depth_stream(MARKETS[0]) as stream:
  seen = 0
  async for update in stream:
    print(update.best_bid, update.best_ask)
    seen += 1
    if seen == 5:
      break


# %% [markdown]
# ## `tickers`
#
# Fetch a ticker snapshot for many markets at once. The first message of the ticker stream, since the REST tickers have no bid or ask.


# %%
async def tickers(
  markets: Collection[str] | None = None,
  *,
  settings: Settings = {},
  ttl: timedelta | None = None,
) -> Mapping[str, Ticker]:
  async with client.streams.tickers() as stream:
    async for message in stream:
      assert message['dataType'] == 'Snapshot'
      return {
        row['contractName']: Ticker(
          last=row['lastPrice'] or None,
          bid=row.get('bestBidPrice') or None,
          ask=row.get('bestAskPrice') or None,
          base_volume_24h=row['size'],
          quote_volume_24h=row['value'],
        )
        for row in message['data']
        if markets is None or row['contractName'] in markets
      }
  raise RuntimeError('The stream ended without a snapshot')


await tickers(MARKETS)


# %% [markdown]
# ## `volume_quota`
#
# Not supported: edgeX publishes no volume quota.


# %%
async def volume_quota(*, ttl: timedelta | None = None) -> VolumeQuota | None:
  raise NotImplementedError('edgeX publishes no volume quota')


'not supported'


# %% [markdown]
# ## `rules`
#
# Fetch the market rules.


# %%
async def rules(market_id: str, /, *, refetch: bool = False) -> Rules:
  c = contracts[market_id]
  return Rules(
    fee_asset='USDC',
    tick_size=c['tickSize'],
    step_size=c['stepSize'],
    fixed_min_qty=c['minOrderSize'],
    max_qty=c['maxOrderSize'],
    rel_min_price=1 - c['minOrderSellPriceRatio'],
    rel_max_price=1 + c['maxOrderBuyPriceRatio'],
    fees=Fees.symmetric(maker=c['defaultMakerFeeRate'], taker=c['defaultTakerFeeRate']),
    api=c['enableTrade'] and c['enableOpenPosition'],
  )


{market_id: await rules(market_id) for market_id in MARKETS}


# %% [markdown]
# ## `fees`
#
# Fetch the selected market's account rates without a standard-rate fallback.


# %%
# not executed: needs an account
async def fees(market_id: str, /, *, refetch: bool = False) -> Fees:
  raise NotImplementedError


{market_id: await fees(market_id) for market_id in MARKETS}


# %% [markdown]
# ## `candles`
#
# Fetch the market's historical trade candles.


# %%
async def candles(
  market_id: str, /, interval: CandleInterval, start: datetime, end: datetime
):
  assert interval == '1h'
  pages = client.quote.kline_paged(
    contract_id=contracts[market_id]['contractId'],
    kline_type='HOUR_1',
    price_type='LAST_PRICE',
    filter_begin_kline_time_inclusive=start,
    filter_end_kline_time_exclusive=end,
    size=1000,
  )
  async for page in pages:
    yield [
      Candle(
        time=row['klineTime'],
        open=row['open'],
        high=row['high'],
        low=row['low'],
        close=row['close'],
        volume=row['size'],
        quote_volume=row['value'],
        trades=row['trades'],
      )
      for row in page
    ]


{
  market_id: [len(page) async for page in candles(market_id, '1h', start, end)]
  for market_id in MARKETS
}


# %% [markdown]
# ## `query_order`
#
# Fetch the state of the order with the given ID.


# %%
# not executed: needs an account
async def query_order(market_id: str, /, id: str) -> OrderState | None:
  raise NotImplementedError


{market_id: await query_order(market_id, '<order id>') for market_id in MARKETS}


# %% [markdown]
# ## `open_orders`
#
# Fetch your currently open orders.


# %%
# not executed: needs an account
async def open_orders(market_id: str, /) -> Sequence[OrderState]:
  raise NotImplementedError


{market_id: await open_orders(market_id) for market_id in MARKETS}


# %% [markdown]
# ## `trades_history`
#
# Fetch personal fills for one market or the whole exchange.


# %%
# not executed: needs an account
async def trades_history(
  market_id: str | None, /, start: datetime, end: datetime
) -> AsyncIterable[Sequence[Trade]]:
  raise NotImplementedError
  yield


{
  market_id: [record async for record in trades_history(market_id, start, end)]
  for market_id in MARKETS
}


# %% [markdown]
# ## `trades_stream`
#
# Subscribe to your real-time trades.


# %%
# not executed: needs an account
@asynccontextmanager
async def trades_stream(
  market_id: str,
  /,
  *,
  queue_size: int = 1000,
  overflow: OverflowPolicy = 'fail',
  settings: Settings = {},
) -> AsyncGenerator[AsyncIterable[Trade]]:
  raise NotImplementedError
  yield


async with trades_stream(MARKETS[0]) as stream:
  async for update in stream:
    print(update)
    break


# %% [markdown]
# ## `place_order`
#
# Place an order in the market.


# %%
# not executed: needs an account
async def place_order(
  market_id: str,
  /,
  order: Order,
  *,
  settings: Settings = {},
  confirm: timedelta | None = None,
) -> OrderResponse:
  raise NotImplementedError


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
# not executed: needs an account
async def cancel_order(market_id: str, /, id: str, *, settings: Settings = {}) -> Any:
  raise NotImplementedError


{market_id: await cancel_order(market_id, '<order id>') for market_id in MARKETS}


# %% [markdown]
# ## `cancel_orders`
#
# Cancel multiple orders in the market.


# %%
# not executed: needs an account
async def cancel_orders(
  market_id: str, /, ids: Sequence[str], *, settings: Settings = {}
) -> Any:
  raise NotImplementedError


{market_id: await cancel_orders(market_id, ['<order id>']) for market_id in MARKETS}


# %% [markdown]
# ## `replace_order`
#
# Replace a resting order; see ``Market.replace_order``.


# %%
# not executed: needs an account
async def replace_order(
  market_id: str, /, id: str, order: Order, *, settings: Settings = {}
) -> OrderResponse:
  raise NotImplementedError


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
# not executed: needs an account
async def replace_orders(
  market_id: str, /, orders: Sequence[tuple[str, Order]], *, settings: Settings = {}
) -> Sequence[OrderResponse | Exception]:
  raise NotImplementedError


{market_id: await replace_orders(market_id, []) for market_id in MARKETS}


# %% [markdown]
# ## `cancel_open_orders`
#
# Cancel all open orders in the market.


# %%
# not executed: needs an account
async def cancel_open_orders(market_id: str, /, *, settings: Settings = {}) -> Any:
  raise NotImplementedError


{market_id: await cancel_open_orders(market_id) for market_id in MARKETS}


# %% [markdown]
# ## `interest_payments`
#
# Not supported: perpetuals only.


# %%
async def interest_payments(
  market_id: str | None, /, start: datetime, end: datetime
) -> AsyncIterable[Sequence[InterestPayment]]:
  raise NotImplementedError('edgeX charges no borrow interest')


'not supported'


# %% [markdown]
# ## `leverage`
#
# Fetch the leverage this account can open at on the selected market.


# %%
# not executed: needs an account
async def leverage(market_id: str, /, *, ttl: timedelta | None = None) -> Decimal:
  raise NotImplementedError


{market_id: await leverage(market_id) for market_id in MARKETS}


# %% [markdown]
# ## `set_leverage`
#
# Set the account's leverage on a market.


# %%
# not executed: needs an account
async def set_leverage(market_id: str, /, leverage: Decimal):
  raise NotImplementedError


{market_id: await set_leverage(market_id, Decimal(5)) for market_id in MARKETS}


# %% [markdown]
# ## `position`
#
# Fetch your open position in the market.


# %%
# not executed: needs an account
async def position(market_id: str, /, *, ttl: timedelta | None = None) -> Position:
  raise NotImplementedError


{market_id: await position(market_id) for market_id in MARKETS}


# %% [markdown]
# ## `collateral_id`
#
# The collateral ID funding new orders on a market; see `MarginMarket.collateral_id`.


# %%
# not executed: needs an account
async def collateral_id(market_id: str, /) -> str:
  raise NotImplementedError


{market_id: await collateral_id(market_id) for market_id in MARKETS}


# %% [markdown]
# ## `available_notional`
#
# Fetch the maximum notional position you can open right now: the free collateral times the leverage.


# %%
# not executed: needs an account
async def available_notional(
  market_id: str, /, *, ttl: timedelta | None = None
) -> Decimal:
  raise NotImplementedError


{market_id: await available_notional(market_id) for market_id in MARKETS}


# %% [markdown]
# ## `remaining_position_limit`
#
# Fetch how much more position the venue lets the account open on a market, per side.


# %%
# not executed: needs an account
async def remaining_position_limit(
  market_id: str, /, *, ttl: timedelta | None = POSITION_LIMIT_TTL
) -> RemainingPositionLimit:
  raise NotImplementedError


{market_id: await remaining_position_limit(market_id) for market_id in MARKETS}


# %% [markdown]
# ## `index`
#
# Fetch the market index price.


# %%
async def index(market_id: str, /, *, settings: Settings = {}):
  [row] = await client.quote.ticker(contracts[market_id]['contractId'])
  return row['indexPrice']


{market_id: await index(market_id) for market_id in MARKETS}


# %% [markdown]
# ## `next_funding`
#
# Fetch the next funding rate and time: edgeX's forecast, positive when longs pay.


# %%
async def next_funding(
  market_id: str, /, *, ttl: timedelta | None = None
) -> NextFunding:
  c = contracts[market_id]
  [row] = await client.quote.ticker(c['contractId'])
  return NextFunding(
    rate=row['fundingRate'],
    time=row['nextFundingTime'],
    interval=timedelta(minutes=c['fundingRateIntervalMin']),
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
  return {
    row['contractName']: PerpStats(
      index=row['indexPrice'],
      mark=row['markPrice'],
      funding=row['fundingRate'],
      next_funding_time=row['nextFundingTime'],
      funding_interval=timedelta(
        minutes=contracts[row['contractName']]['fundingRateIntervalMin']
      ),
      open_interest=row['openInterest'],
    )
    for row in await client.quote.ticker()
    if markets is None or row['contractName'] in markets
  }


await perp_stats(MARKETS)


# %% [markdown]
# ## `funding_rates`
#
# Fetch the market's historical funding rates.


# %%
async def funding_rates(
  market_id: str, /, start: datetime | None = None, end: datetime | None = None
):
  pages = client.funding.history_paged(
    contract_id=contracts[market_id]['contractId'],
    filter_settlement_funding_rate=True,
    filter_begin_time_inclusive=start,
    filter_end_time_exclusive=end,
    size=1000,
  )
  async for page in pages:
    yield [
      FundingRate(rate=row['fundingRate'], time=row['fundingTime']) for row in page
    ]


{
  market_id: [len(page) async for page in funding_rates(market_id, start, end)]
  for market_id in MARKETS
}


# %% [markdown]
# ## `funding_payments`
#
# Fetch personal funding payments for one market or the whole exchange.


# %%
# not executed: needs an account
async def funding_payments(
  market_id: str | None, /, start: datetime, end: datetime
) -> AsyncIterable[Sequence[FundingPayment]]:
  raise NotImplementedError
  yield


{
  market_id: [record async for record in funding_payments(market_id, start, end)]
  for market_id in MARKETS
}


# %% [markdown]
# ## `perp_position`
#
# Fetch your open position in the perpetual market.


# %%
# not executed: needs an account
async def perp_position(
  market_id: str, /, *, ttl: timedelta | None = None
) -> PerpPosition:
  raise NotImplementedError


{market_id: await perp_position(market_id) for market_id in MARKETS}


# %% [markdown]
# ## `collateral`
#
# Fetch collateral (defers to `perp_collateral`).


# %%
# not executed: needs an account
async def collateral(
  market_id: str | None = None, /, *, ttl: timedelta | None = None
) -> PerpCollateral:
  raise NotImplementedError


await collateral()


# %% [markdown]
# ## `perp_collateral`
#
# Fetch perpetual collateral.


# %%
# not executed: needs an account
async def perp_collateral(
  market_id: str | None = None, /, *, ttl: timedelta | None = None
) -> PerpCollateral:
  raise NotImplementedError


await perp_collateral()

# %% [markdown]
# ## Coverage
#
# Status is one of `verified` (executed live, real data), `empty` (executed live, nothing to show on this account), `blocked` (a typed-client issue, numbered in `typed-client-issues.md`), `not supported` (the venue has no such data) or `not attempted`.
#
# | method | status | note |
# |---|---|---|
# | `markets` | verified | the contracts edgeX displays, 2026-12-23 |
# | `depth` | verified | at most 200 levels a side, no timestamp, 2026-12-23 |
# | `depth_stream` | verified | snapshot and consecutive updates, 2026-12-23 |
# | `tickers` | verified | from the ticker stream; no best-level sizes, 2026-12-23 |
# | `volume_quota` | not supported | edgeX publishes none |
# | `rules` | verified | standard fee rates, 2026-12-23 |
# | `fees` | not attempted | needs an account |
# | `candles` | verified | closed trade candles, 2026-12-23 |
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
# | `index` | verified | 2026-12-23 |
# | `next_funding` | verified | 2026-12-23 |
# | `perp_stats` | verified | 2026-12-23 |
# | `funding_rates` | verified | settled rates, 2026-12-23 |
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
gap('edgex', ids, load_catalogue())

# %% [markdown]
# ## Cleanup

# %%
await stack.aclose()
