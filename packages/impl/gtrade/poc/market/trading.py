# %% [markdown]
# # gTrade `market` PoC: trading
#
# The order half of the SDK `market` surface over `typed_gtrade`, one method per cell, called through the package. The rules, and how a typed-client issue is reported in `typed-client-issues.md`, are in `.agents/skills/sdk-poc/SKILL.md`.
#
# Every write answers an unsigned transaction. The package signs it with the agent's key and sends it through an Arbitrum node, one at a time per wallet. No order of this package has been placed on the venue yet: the cells that need an account are written and not run, and the behaviour is tested against a fake venue and node (`test/test_orders.py`, `test/test_sender.py`).

# %%
from datetime import timedelta
from decimal import Decimal
import os

from tribulnation.gtrade import GTradeMarket
from tribulnation.sdk.market import Order

BTC = 'arbitrum-usdc:BTC/USD'
CONFIRM = timedelta(seconds=20)
"""A fill takes seconds; the venue gives up on one after about a minute."""

# %% [markdown]
# ## Surface
#
# The writes, the order and position reads they depend on, and what bounds a close.

# %%
from sdk_dev.surface import surface

print(
  surface(
    'typed_gtrade',
    'GTrade',
    grep=r'trading\.(orders|positions|account\.(orders|order_history|positions))|markets\.prices|trades\.by_trader',
  )
)

# %% [markdown]
# ## Setup
#
# The trader's address, the key of an agent it delegated to, and a node. The agent pays the gas, and the trader's USDC allowance to gTrade's contract has to cover the collateral.

# %%
# not executed: needs account credentials
venue = await GTradeMarket.new(
  address=os.environ['GTRADE_ADDRESS'],
  agent_private_key=os.environ['GTRADE_AGENT_PRIVATE_KEY'],
  rpc_url=os.environ['GTRADE_RPC_URL'],
).__aenter__()
market = await venue.perp.market(BTC)
mark = (await venue.shared.prices(ttl=None))['BTC/USD']['mark']


def order(qty: str, *, percent: str = '2') -> Order:
  """A market order bounded `percent` away from the mark; a negative `qty` sells."""
  size, room = Decimal(qty), Decimal(percent) / 100
  price = mark * (1 + room if size > 0 else 1 - room)
  return {'type': 'MARKET', 'qty': size, 'price': price.quantize(Decimal('0.1'))}


# %% [markdown]
# ## `place_order`: open
#
# `orders.create`, with the mark as `price` and the distance to the order's price as `slippage`, so the band ends at the order's price. Then sign, send and `orders.submit`, whose id is final once the transaction has landed. Needs `set_leverage`: the venue has no default.
#
# To settle live: whether a second buy grows the position or opens another, and how long positions lag behind the fill.

# %%
# not executed: needs account credentials
await market.set_leverage(Decimal(10))
opened = await market.place_order(order('0.0001'), confirm=CONFIRM)
opened

# %% [markdown]
# ## `query_order`
#
# `orders.get`. An order sent here is matched by its transaction hash, and looked for in `account.orders` and `account.order_history` when its id changed.

# %%
# not executed: needs account credentials
await market.query_order(opened.id)

# %% [markdown]
# ## `place_order`: close
#
# An order against a position is a `positions.close` of the largest one: in part, or whole when the order covers it. What exceeds it stays unfilled.
#
# The contracts read the closing slippage from the position, 1% when it stores none, and may ignore the one sent. So a close is only signed if its price leaves that much room. To settle live: close with another slippage than 1% and read `tradeInfo.maxSlippageP` before and after.

# %%
# not executed: needs account credentials
part = await market.place_order(order('-0.00005'), confirm=CONFIRM)
rest = await market.place_order(order('-1'), confirm=CONFIRM)
part, rest

# %% [markdown]
# ## `place_order`: reduce-only
#
# `OrderRejected` before anything is prepared, now that nothing is open.

# %%
# not executed: needs account credentials
await market.place_order(order('-0.0001'), settings={'gtrade': {'reduce_only': True}})

# %% [markdown]
# ## `place_orders`
#
# The SDK default: one `place_order` each. The venue has no batch.

# %%
# not executed: needs account credentials
await market.place_orders([order('0.0001'), order('0.0001')], confirm=CONFIRM)

# %% [markdown]
# ## `open_orders`
#
# `account.orders`: pending market orders, and limit and stop orders placed elsewhere.

# %%
# not executed: needs account credentials
await market.open_orders()

# %% [markdown]
# ## `cancel_order`
#
# `orders.cancel` answers a transaction, sent like an order; then `orders.get` until it shows. On a market order that timed out it gets the collateral back.

# %%
# not executed: needs account credentials
await market.cancel_order('<order id>')

# %% [markdown]
# ## `cancel_orders` and `cancel_open_orders`
#
# One `cancel_order` each: the venue has no mass cancel.

# %%
# not executed: needs account credentials
await market.cancel_orders(['<order id>'])
await market.cancel_open_orders()

# %% [markdown]
# ## `LIMIT`, `POST_ONLY` and `replace_order`
#
# Not supported, and refused before any request: a limit order can fill worse than its price by its slippage, cannot close a position, and there is no book to post to.

# %%
async with GTradeMarket.new() as public:
  btc = await public.perp.market(BTC)
  refused: list[str] = []
  for kind in ('LIMIT', 'POST_ONLY'):
    try:
      await btc.place_order({'type': kind, 'qty': 1, 'price': 1})
    except NotImplementedError as exc:
      refused.append(f'{kind}: {exc}')
  try:
    await btc.replace_order('1', {'type': 'MARKET', 'qty': 1, 'price': 1})
  except NotImplementedError as exc:
    refused.append(f'replace_order: {exc}')
refused

# %% [markdown]
# ## Coverage
#
# | Method | Status | Note |
# |---|---|---|
# | `place_order`, `place_orders` | not attempted | `MARKET` only; needs an account |
# | `query_order`, `open_orders` | not attempted | needs an account |
# | `cancel_order`, `cancel_orders`, `cancel_open_orders` | not attempted | needs an account |
# | `replace_order`, `replace_orders` | not supported | only market orders are placed |
