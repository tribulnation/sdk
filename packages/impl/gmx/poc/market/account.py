# %% [markdown]
# # GMX `market` PoC: account and fills
#
# The account half of the SDK `market` surface over `typed_gmx`, one method per cell, run live through the package. The rules, and how a typed-client issue is reported in `typed-client-issues.md`, are in `.agents/skills/sdk-poc/SKILL.md`.
#
# Everything on a chain is public, so an address is enough. The cells use a wallet on the testnet, and on Arbitrum a trader who just opened a position.

# %%
import asyncio
import os
from collections import Counter
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from tribulnation.gmx import GMXMarket
from tribulnation.gmx.market.markets import GMXPerpMarket
from tribulnation.sdk.core import LeverageNotSet
from tribulnation.sdk.market import ExchangeTrade, OrderState, PerpPosition

end = datetime.now(timezone.utc)
start = end - timedelta(days=5)
testnet = await GMXMarket.new(
  venue='gmx_testnet', address=os.environ['GMX_TESTNET_ADDRESS']
).__aenter__()
eth = await testnet.perp.market('arbitrum-sepolia-usdc:0xb6fC4C9eB02C35A134044526C62bb15014Ac0Bcc')

async with GMXMarket.new() as public:
  listings = await public.shared.markets()
  opened = await public.shared.client.indexer.trade_action(
    {
      'eventName': {'_eq': 'OrderExecuted'},
      'orderType': {'_eq': 2},
      'marketAddress': {'_in': list(listings)},
    },
    order_by=[{'timestamp': 'desc'}],
    limit=400,
  )
traders = Counter(row['account'] for row in opened)
len(traders)

# %% [markdown]
# ## Surface
#
# Every endpoint the mapping uses.

# %%
from sdk_dev.surface import surface

print(
  surface(
    'typed_gmx',
    'GMX',
    grep=r'wallet_balances|allowances|trades\.list|reader\.get_account_(positions|orders)$|indexer\.trade_action|markets\.config',
  )
)

# %% [markdown]
# ## `perp_position`
#
# `contracts.reader.get_account_positions`, from the chain. The entry price is `sizeInUsd` over the tokens the fills gave: `sizeInTokens` with `pendingImpactAmount`, the price impact of the opens that GMX keeps apart, added for a long and taken off for a short.
#
# The check compares it with the average of the fills, for positions that were opened by a single series of increases.

# %%
await eth.perp_position()


# %%
async def opening(market: GMXPerpMarket, position: PerpPosition) -> Decimal | None:
  """The average price of the newest fills, when they all opened and add up to it."""
  size = cost = Decimal(0)
  async for page in market.trades_history(end - timedelta(days=30), end):
    for fill in page:
      if (fill.qty > 0) != (position.size > 0):
        break
      size, cost = size + fill.qty, cost + fill.qty * fill.price
      if abs(size - position.size) < abs(size) / 10**12:
        return cost / size


compared: dict[str, list[Decimal]] = {'long': [], 'short': []}
for trader, _ in traders.most_common(25):
  async with GMXMarket.new(address=trader) as venue:
    rows = await venue.shared.positions(ttl=None)
    addresses = Counter(row['addresses']['market'] for row in rows)
    for address, count in addresses.items():
      if address in listings and count == 1:
        id = venue.shared.market_id(address)
        market = await venue.perp.market(id)
        try:
          position = await market.perp_position()
        except NotImplementedError:  # Another collateral.
          continue
        average = await opening(market, position)
        if average is not None and position.entry_price is not None:
          side = 'long' if position.size > 0 else 'short'
          compared[side].append(abs(position.entry_price / average - 1))
  if min(len(rows) for rows in compared.values()) >= 3:
    break
{side: (len(rows), max(rows, default=None)) for side, rows in compared.items()}

# %% [markdown]
# ## `trades_history`
#
# `api.trades.list_paged` with `actions=['OrderExecuted']`, newest first. Orders of size 0 only move collateral. An order on a position with another collateral than USDC is left out: for one that opens, that is the token `swapPath` ends at.

# %%
fills = await testnet.perp.trades_history(None, start, end)
one = await eth.trades_history(start, end)
{
  'every market': len(fills),
  'one market': len(one),
  'by market': Counter(fill.market_id for fill in fills),
  'newest': [(fill.time, fill.qty, fill.price, fill.fee) for fill in one[:2]],
}

# %% [markdown]
# On Arbitrum, the rows of the busiest trader: the net of the fills since a position was flat is the position.

# %%
[(busiest, _)] = traders.most_common(1)
async with GMXMarket.new(address=busiest) as venue:
  busy: list[ExchangeTrade] = list(
    await venue.perp.trades_history(None, end - timedelta(days=2), end)
  )
{
  'fills': len(busy),
  'types': Counter(fill.details['orderType'] for fill in busy),
  'fee over notional': sorted(
    {
      round(fill.fee.amount / abs(fill.qty * fill.price), 5)
      for fill in busy
      if fill.fee is not None and abs(fill.qty * fill.price) > 100
    }
  ),
}

# %% [markdown]
# ## `trades_stream`
#
# GMX's stream of trades does not say whose they are, so the list above is read every 2.5 s, with an overlap, and what was seen is left out. The cell follows the busiest traders until one fills.


# %%
async def next_fill(trader: str) -> dict[str, object]:
  """The next fill of a trader, on the market it last opened on."""
  row = next(row for row in opened if row['account'] == trader)
  async with GMXMarket.new(address=trader) as venue:
    listing = listings[row['marketAddress'] or '']
    market = await venue.perp.market(venue.shared.market_id(listing.address))
    async with market.trades_stream() as trades:
      async for trade in trades:
        delay = None if trade.time is None else datetime.now(timezone.utc) - trade.time
        return {'market': market.market_id, 'qty': trade.qty, 'delay': delay}
  raise RuntimeError('The stream ended')


watching = [asyncio.create_task(next_fill(id)) for id, _ in traders.most_common(12)]
done, left = await asyncio.wait(
  watching, timeout=90, return_when=asyncio.FIRST_COMPLETED
)
for task in left:
  task.cancel()
await asyncio.gather(*left, return_exceptions=True)
[task.result() for task in done]

# %% [markdown]
# ## `open_orders` and `query_order`
#
# Open orders are `contracts.reader.get_account_orders`. An order by its key is its newest event in `indexer.trade_action`, and on the chain when the indexer has none yet.

# %%
resting: dict[str, list[OrderState]] = {}
for trader, _ in traders.most_common(15):
  async with GMXMarket.new(address=trader) as venue:
    for row in await venue.shared.orders():
      listing = listings.get(row['order']['addresses']['market'])
      if listing is not None:
        market = await venue.perp.market(venue.shared.market_id(listing.address))
        resting[market.market_id] = list(await market.open_orders())
  if resting:
    break
{
  id: [(order.price, order.qty, order.active) for order in orders]
  for id, orders in list(resting.items())[:3]
}

# %%
state = await eth.query_order(one[0].order_id or '')
state is not None and (state.price, state.qty, state.filled_qty, state.active)

# %% [markdown]
# ## `fees`
#
# `api.markets.config`: the higher of the two position fees. The discount of a referral only shows in fills.

# %%
await eth.fees()

# %% [markdown]
# ## `perp_collateral` of the exchange, and `collateral_id`
#
# `api.wallet_balances` and `api.allowances`: the smaller of the wallet's USDC and what GMX is approved to take.

# %%
(await testnet.perp.perp_collateral(), await eth.collateral_id())

# %% [markdown]
# ## `leverage`, `set_leverage`, `available_notional` and `hold`
#
# GMX has no leverage setting: each order brings its collateral. The value is in this client's memory. `hold` is the inherited one.

# %%
unset = None
try:
  await eth.leverage()
except LeverageNotSet as exc:
  unset = str(exc)
await eth.set_leverage(Decimal(5))
{
  'before': unset,
  'leverage': await eth.leverage(),
  'available_notional': await eth.available_notional(),
  'hold': await eth.hold(qty=Decimal('0.01'), price=Decimal(1600)),
}

# %% [markdown]
# ## Not supported
#
# `perp_collateral` of a market: each position has its own collateral. `funding_payments`: funding is taken when a position changes, and what is received has to be claimed.

# %%
unsupported: list[str] = []
for call in (
  eth.perp_collateral,
  eth.collateral,
  lambda: eth.funding_payments(start, end),
):
  try:
    await call()
  except NotImplementedError as exc:
    unsupported.append(str(exc))
unsupported

# %% [markdown]
# ## Coverage
#
# Status is one of `verified` (executed live, real data), `empty` (executed live, nothing to show on this account), `blocked` (a typed-client issue), `not supported` (the venue has no such data) or `not attempted`.
#
# | method | status | note |
# |---|---|---|
# | `position`, `perp_position` | verified | both chains; entry price against the fills, longs and shorts |
# | `trades_history` | verified | one market and every market |
# | `trades_stream` | verified | fills of other traders |
# | `open_orders`, `query_order` | verified | orders of other traders, and a done one |
# | `fees` | verified | the higher of the two rates |
# | `perp_collateral` of the exchange, `collateral_id` | verified | testnet wallet |
# | `leverage`, `set_leverage`, `available_notional`, `hold` | verified | in memory, and the testnet wallet |
# | `collateral`, `perp_collateral` of a market | not supported | each position has its own collateral |
# | `funding_payments` | not supported | no list of payments |

# %% [markdown]
# ## Cleanup

# %%
await testnet.__aexit__(None, None, None)
