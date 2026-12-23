# %% [markdown]
# # gTrade `report` PoC
#
# The SDK `report` surface over `typed_gtrade`, run through the package. The rules, and how a typed-client issue is reported in `typed-client-issues.md`, are in `.agents/skills/sdk-poc/SKILL.md`.
#
# Every read is public and takes the trader's address alone. The cells use traders with fills in the past 24 hours.

# %%
from collections import Counter

from tribulnation.gtrade import GTradeMarket, Report
from tribulnation.gtrade.core import CHAIN_ID
from tribulnation.sdk.core import ApiError
from tribulnation.sdk.reporting import SubaccountSnapshot

public = await GTradeMarket.new().__aenter__()
client = public.shared.client
"""The typed client, for the venue's own answers beside the mapped ones."""
opened = Counter(
  row['address']
  for row in await client.backend_global.trading_history.trades(
    '24h', chain_id=CHAIN_ID
  )
  if row['action'].startswith('TradeOpened')
)
len(opened)

# %% [markdown]
# ## Surface
#
# Every endpoint the mapping uses.

# %%
from sdk_dev.surface import surface

print(
  surface('typed_gtrade', 'GTrade', grep=r'trades\.by_trader|trading_variables\.user')
)

# %% [markdown]
# ## `snapshot`
#
# `backend.trading_variables.user` has the wallet's USDC, and `backend.trades.by_trader` the open trades and resting orders. An open trade counts its collateral plus realized P&L less realized fees, which the venue settles only at the close; a resting order counts its collateral. Positions are netted by market.
#
# A pending market order raises: its collateral is in neither answer. It may be on its way, or have timed out, and then stays until the trader reclaims it.

# %%
accounts: list[SubaccountSnapshot] = []
pending = 0
for trader, _ in opened.most_common(6):
  async with Report.new(address=trader) as report:
    try:
      accounts += (await report.snapshot()).snapshot.subaccounts
    except ApiError:
      pending += 1
account = max(accounts, key=lambda account: len(account.positions))
{
  'read': len(accounts),
  'with a pending order': pending,
  'balances': account.balances,
  'positions': account.positions,
}

# %% [markdown]
# ## `history`
#
# Not supported: the Report history surface is out of SDK scope (ADR 0016).

# %% [markdown]
# ## Coverage
#
# Status is one of `verified` (executed live, real data), `empty` (executed live, nothing to show on this account), `blocked` (a typed-client issue), `not supported` (the venue has no such data) or `not attempted`.
#
# | method | status | note |
# |---|---|---|
# | `snapshot` | verified | public, other traders' wallets and open trades; one with a pending market order raises |
# | `history` | not supported | Report history is out of scope |

# %% [markdown]
# ## Catalogue
#
# Every ID the snapshot returned, minus what the catalogue translates for this platform.

# %%
from sdk_dev.catalogue import Ids, gap, load_catalogue

ids = Ids(assets=set(account.balances), positions=set(account.positions))
missing = gap('gtrade', ids, load_catalogue())
{'assets': missing.assets, 'positions': missing.positions}

# %% [markdown]
# ## Cleanup

# %%
await public.__aexit__(None, None, None)
