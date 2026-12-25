# %% [markdown]
# # gTrade `market` PoC: account and fills
#
# The account half of the SDK `market` surface over `typed_gtrade`, one method per cell, run through the package. The rules, and how a typed-client issue is reported in `typed-client-issues.md`, are in `.agents/skills/sdk-poc/SKILL.md`.
#
# gTrade publishes every trader's history, so the fills run live without credentials, on the trader who resized and stopped out most in the past 24 hours. Balances and positions through the Trading API need the trader's own key: those cells are written and not run.

# %%
from collections import Counter
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from typed_gtrade.backend.streams.new_trade_history import BackendTradeHistoryFrame

from tribulnation.gtrade import GTradeMarket
from tribulnation.gtrade.core import CHAIN_ID, Shared
from tribulnation.gtrade.market.common import is_fill
from tribulnation.gtrade.market.history import event_fill
from tribulnation.sdk.market import RemainingPositionLimit

public = await GTradeMarket.new().__aenter__()
client = public.shared.client
"""The typed client, for the venue's own answers beside the mapped ones."""
BTC = 'arbitrum-usdc:BTC/USD'

end = datetime.now(timezone.utc)
start = end - timedelta(days=1)
busy = Counter(
  row['address']
  for row in await client.backend_global.trading_history.trades(
    '24h', chain_id=CHAIN_ID
  )
  if row['action'] in ('TradeClosedSL', 'TradePosSizeDecrease')
  and row['collateralIndex'] == 3
  and row['pair'].endswith('/USD')
)
[(trader, rows)] = busy.most_common(1)
venue = await GTradeMarket(shared=Shared.new(address=trader)).__aenter__()
btc = await venue.perp.market(BTC)
rows

# %% [markdown]
# ## Surface
#
# Every endpoint the mapping uses.

# %%
from sdk_dev.surface import surface

print(
  surface(
    'typed_gtrade',
    'GTrade',
    grep=r'account\.(get|positions)$|by_keys|traders\.history|new_trade_history',
  )
)

# %% [markdown]
# ## `trades_history`
#
# `backend_global.traders.history`, public, newest first, both bounds inclusive. Its USDC rows on USD pairs, without leverage updates and profit withdrawals. The size is `meta.priceImpact.positionSizeToken`; a triggered opening has none and is its notional over its price. A close trades what is left of its trade, read back to its opening, so every trade nets to zero: stop-loss, take-profit and liquidation rows carry no size at all.
#
# The check compares that remainder with the size market closes do carry. The fee is the row's own: opening, increase, decrease or closing.

# %%
fills = await venue.perp.trades_history(None, start, end)
closes = [
  abs(trade.qty) / trade.details['meta']['priceImpact']['positionSizeToken']
  for trade in fills
  if trade.details['action'] == 'TradeClosedMarket'
]
{
  'fills': Counter(trade.details['action'] for trade in fills),
  'without a fee': sum(trade.fee is None for trade in fills),
  'remaining over stated size': (min(closes), max(closes)) if closes else None,
}

# %%
one = await venue.perp.market(fills[0].market_id)
[
  (fill.time, fill.qty, fill.price, fill.fee)
  for fill in await one.trades_history(start, end)
][:3]

# %% [markdown]
# ## `trades_stream`
#
# `backend.streams.new_trade_history`, public, every trader's. It has no size and no fee of the fill, so each event of the trader's is read back from the history, by transaction and trade index. A fill that does not show there fails the stream.
#
# The cell takes the next fill of any trader through the same lookup.


# %%
async def next_fill() -> BackendTradeHistoryFrame:
  """The next USDC fill of any trader."""
  async with client.backend.streams.new_trade_history() as events:
    async for event in events:
      if is_fill(event):
        return event
  raise RuntimeError('The stream ended')


event = await next_fill()
seen = datetime.now(timezone.utc)
async with GTradeMarket(shared=Shared.new(address=event['address'])) as other:
  fill = await event_fill(other.shared, event)
{
  'action': event['action'],
  'event delay': seen - event['date'],
  'row delay': datetime.now(timezone.utc) - event['date'],
  'qty': fill.qty,
  'fee': fill.fee,
}

# %% [markdown]
# ## `leverage` and `set_leverage`
#
# Every order carries its leverage and the venue keeps no setting, so the value is in this client's memory. Outside the market's limits, or with more than three decimals, it is refused.

# %%
await btc.set_leverage(Decimal('12.5'))
row = await venue.shared.market('BTC/USD')
(row['minLeverage'], row['maxLeverage'], await btc.leverage())

# %% [markdown]
# ## `hold` and `collateral_id`
#
# The inherited `hold`: the collateral of the part that opens, at the leverage set; a close holds nothing. `collateral_id` names the wallet's spendable USDC, which `perp.perp_collateral()` reads.

# %%
# not executed: needs account credentials
(
  await btc.hold(qty=Decimal('0.001'), price=Decimal(80000)),
  await venue.perp.perp_collateral(),
)

# %% [markdown]
# ## `remaining_position_limit`
#
# The USDC row of `backend.trading_variables.by_keys(['collaterals'])`. A side's room is the pair's cap (`pairOis[].beforeV10.max`) less the open interest counted in USDC and the one counted in the asset at the mark; or its borrowing group's, when that is smaller and has a cap. The answer is about 3 MB and shared by every market.

# %%
room: dict[str, RemainingPositionLimit] = {}
for pair in ('BTC/USD', 'BTCDEGEN/USD', 'LINK/USD'):
  market = await venue.perp.market(f'arbitrum-usdc:{pair}')
  room[pair] = await market.remaining_position_limit()
room

# %% [markdown]
# ## `fees`
#
# The market's rate (`fees.openFeeRate`, equal to `closeFeeRate` on every market) times `trading.account.get`'s `feeTierMultiplier`, except where the pair's `skipFeeTierMultiplier` is set. The cell needing no account shows how many pairs that is.

# %%
collateral = await venue.shared.collateral(ttl=timedelta(minutes=5))
sum(flags['skipFeeTierMultiplier'] for flags in collateral['pairFlags'])

# %%
# not executed: needs account credentials
await btc.fees()

# %% [markdown]
# ## `perp_position`
#
# `trading.account.positions`: one row per trade. Sizes on one side add up at their average price; long and short together, or another collateral, raise.

# %%
# not executed: needs account credentials
await btc.perp_position()

# %% [markdown]
# ## `available_notional`
#
# `trading.account.get`: the smaller of the USDC balance and its allowance, times the leverage set.

# %%
# not executed: needs account credentials
await btc.available_notional()

# %% [markdown]
# ## Not supported
#
# `perp_collateral` and `collateral` of a market: each trade is margined on its own, and the venue publishes no maintenance margin. `funding_payments`: funding is realized inside each trade, whose running total is in a fill's `details`.

# %%
unsupported: list[str] = []
for call in (
  btc.perp_collateral,
  btc.collateral,
  lambda: btc.funding_payments(start, end),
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
# | `trades_history` | verified | public, on another trader's fills; one market and every market |
# | `trades_stream` | verified | the event and its history lookup; no fill of our own was seen |
# | `leverage`, `set_leverage` | verified | in memory |
# | `collateral_id` | verified | in memory |
# | `hold`, `perp_collateral` of the exchange | not attempted | needs an account |
# | `remaining_position_limit` | verified | public; that the venue refuses an order past it was not tried |
# | `fees` | not attempted | needs an account; the skipped pairs are public |
# | `position`, `perp_position` | not attempted | needs an account |
# | `available_notional` | not attempted | needs an account |
# | `collateral`, `perp_collateral` of a market | not supported | isolated trades, no maintenance margin published |
# | `funding_payments` | not supported | no list of payments |

# %% [markdown]
# ## Cleanup

# %%
await venue.__aexit__(None, None, None)
await public.__aexit__(None, None, None)
