# %% [markdown]
# # GMX `market` PoC: trading
#
# The order half of the SDK `market` surface over `typed_gmx`, one method per cell, called through the package. The rules, and how a typed-client issue is reported in `typed-client-issues.md`, are in `.agents/skills/sdk-poc/SKILL.md`.
#
# An order is signed with the wallet's key and given to GMX, which puts it on the chain and takes its costs in USDC from the wallet. A keeper executes or cancels it seconds later. The cells that place or cancel an order are written for the testnet and not run here. The same calls ran there from a script on 2026-12-27, opening 10 to 20 USD at a time; nothing has been placed on Arbitrum itself. The failures that GMX cannot be made to show are tested against a fake venue (`test/test_orders.py`). What comes before the signature runs live, with a wallet that has nothing.

# %%
import os
import secrets
from datetime import timedelta
from decimal import Decimal

from tribulnation.gmx import GMXMarket
from tribulnation.gmx.market.fee import quote_fee
from tribulnation.gmx.network import VenueId
from tribulnation.sdk.core import Error
from tribulnation.sdk.market import Order

TESTNET_BTC = 'arbitrum-sepolia-usdc:0x3A83246bDDD60c4e71c91c10D9A66Fd64399bBCf'
CONFIRM = timedelta(seconds=30)
"""With it, `place_order` returned after 5 to 8 seconds on the testnet."""


def order(
  qty: Decimal, *, index: Decimal, percent: str = '1', id: str | None = None
) -> Order:
  """A market order bounded `percent` away from the index; a negative `qty` sells."""
  room = Decimal(percent) / 100
  price = index * (1 + room if qty > 0 else 1 - room)
  placed: Order = {'type': 'MARKET', 'qty': qty, 'price': price}
  if id is not None:
    placed['client_order_id'] = id
  return placed


# %% [markdown]
# ## Surface
#
# The writes, and the reads that bound them.

# %%
from sdk_dev.surface import surface

print(
  surface(
    'typed_gmx',
    'GMX',
    grep=r'orders\.txns\.(prepare|prepare_cancel|submit|status)$|oracle\.tickers|reader\.get_(execution_price|account_orders|account_positions)$|indexer\.(order|trade_action)$|api\.(allowances|wallet_balances)',
  )
)

# %% [markdown]
# ## What an order costs
#
# `api.orders.txns.prepare` of an open, on the market with the most room: a full market answers no quote. Only its fee is used, once it is in USDC, swapped to WETH in one pool of the two. A close pays half as much again, because it can swap its profit.

# %%
fees = {}
for venue_id in ('gmx', 'gmx_testnet'):
  async with GMXMarket.new(
    venue=venue_id, private_key='0x' + secrets.token_hex(32)
  ) as venue:
    quoted = await quote_fee(venue.shared, await venue.shared.tickers(ttl=None))
    fees[venue_id] = (quoted.amount, quoted.for_close().amount, quoted.execution)
fees

# %% [markdown]
# ## Refused before anything is signed
#
# A new wallet, with no USDC: every check runs against live data, and the last one refuses. A price that GMX could not fill at is refused before that, by `contracts.reader.get_execution_price`.

# %%
refused: dict[str, str] = {}
markets: dict[VenueId, str] = {
  'gmx': 'arbitrum-usdc:0x70d95587d40A2caf56bd97485aB3Eec10Bee6336',
  'gmx_testnet': TESTNET_BTC,
}
for venue_id, id in markets.items():
  async with GMXMarket.new(
    venue=venue_id, private_key='0x' + secrets.token_hex(32)
  ) as venue:
    market = await venue.perp.market(id)
    index = await market.index()
    await market.set_leverage(Decimal(5))
    for usd, percent in ((50, '1'), (-50, '1'), (50, '-1')):
      try:
        await market.place_order(
          order(Decimal(usd) / index, index=index, percent=percent)
        )
      except Error as exc:
        refused[f'{venue_id} {usd} USD, {percent}%'] = str(exc)
refused

# %% [markdown]
# ## Setup
#
# The testnet wallet, with test USDC that GMX's router is approved to take.

# %%
# not executed: needs the testnet wallet's key
testnet = await GMXMarket.new(
  venue='gmx_testnet', private_key=os.environ['GMX_TESTNET_PRIVATE_KEY']
).__aenter__()
btc = await testnet.perp.market(TESTNET_BTC)
mark = await btc.index()
size = (Decimal(10) / mark).quantize(Decimal('1e-8'))

# %% [markdown]
# ## `place_order`: open
#
# Order type 2, at the leverage set. It returns the order's key once GMX shows it on the chain, and `confirm` waits for its end in `indexer.trade_action`.

# %%
# not executed: places an order
await btc.set_leverage(Decimal(5))
mine = btc.random_client_order_id()
opened = await btc.place_order(order(size, index=mark, id=mine), confirm=CONFIRM)
opened

# %% [markdown]
# ## `place_order`: the same `client_order_id`
#
# The same call finds the order again, also from another client; with another size it raises `ValueError`.

# %%
# not executed: places an order
async with GMXMarket.new(
  venue='gmx_testnet', private_key=os.environ['GMX_TESTNET_PRIVATE_KEY']
) as other:
  again = await (await other.perp.market(TESTNET_BTC)).place_order(
    order(size, index=mark, id=mine)
  )
again.id == opened.id

# %% [markdown]
# ## `query_order`

# %%
# not executed: needs an order of the wallet
await btc.query_order(opened.id)

# %% [markdown]
# ## `place_order`: close
#
# Order type 4: a part, then more than what is left. It never opens the other side.

# %%
# not executed: places orders
part = await btc.place_order(order(-size / 2, index=mark), confirm=CONFIRM)
rest = await btc.place_order(order(-size, index=mark), confirm=CONFIRM)
(part.filled_qty, rest.filled_qty, await btc.perp_position())

# %% [markdown]
# ## `place_order`: reduce-only
#
# `OrderRejected` before anything is signed, now that nothing is open.

# %%
# not executed: needs the testnet wallet's key
await btc.place_order(order(-size, index=mark), settings={'gmx': {'reduce_only': True}})

# %% [markdown]
# ## `place_orders`
#
# The SDK default: one `place_order` each.

# %%
# not executed: places orders
await btc.place_orders(
  [order(size, index=mark), order(-size, index=mark)], confirm=CONFIRM
)

# %% [markdown]
# ## `open_orders`, `cancel_order` and `cancel_open_orders`
#
# For limit and stop orders made on GMX's app. The cancel is a signed request with a fee too, and takes effect seconds later: the call returns when the indexer has `OrderCancelled`.

# %%
# not executed: cancels orders
resting = await btc.open_orders()
await btc.cancel_order(resting[0].id)
await btc.cancel_open_orders()

# %% [markdown]
# ## `LIMIT`, `POST_ONLY` and `replace_order`
#
# Not supported, and refused before any request.

# %%
async with GMXMarket.new() as public:
  eth = await public.perp.market('arbitrum-usdc:0x70d95587d40A2caf56bd97485aB3Eec10Bee6336')
  unsupported: list[str] = []
  for kind in ('LIMIT', 'POST_ONLY'):
    try:
      await eth.place_order({'type': kind, 'qty': 1, 'price': 1})
    except NotImplementedError as exc:
      unsupported.append(f'{kind}: {exc}')
  try:
    await eth.replace_order('1', {'type': 'MARKET', 'qty': 1, 'price': 1})
  except NotImplementedError as exc:
    unsupported.append(f'replace_order: {exc}')
unsupported

# %% [markdown]
# ## Coverage
#
# Not attempted at all: an order on Arbitrum itself, one whose outcome stays unknown, and a liquidation.
#
# | Method | Status | Note |
# |---|---|---|
# | `place_order` | verified | testnet only: open, add, close in part and whole, both sides, the same id again, and two orders that GMX cancelled; `MARKET` only |
# | `place_orders` | not attempted | the SDK default over `place_order` |
# | `query_order`, `open_orders` | verified | testnet, and in `account.py` on other wallets |
# | `cancel_order`, `cancel_open_orders` | verified | testnet only, on limit orders placed with `typed_gmx` |
# | `cancel_orders` | not attempted | the SDK default over `cancel_order` |
# | `replace_order`, `replace_orders` | not supported | only market orders are placed |
