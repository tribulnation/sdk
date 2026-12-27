# %% [markdown]
# # GMX `report` PoC
#
# The SDK `report` surface over `typed_gmx`, run live through the package. The rules, and how a typed-client issue is reported in `typed-client-issues.md`, are in `.agents/skills/sdk-poc/SKILL.md`.
#
# Every read is public and takes the wallet's address alone. The cells use a testnet wallet, and traders who just opened a position on Arbitrum.

# %%
import os
from collections import Counter

from tribulnation.gmx import GMXMarket, Report
from tribulnation.sdk.core import ApiError
from tribulnation.sdk.reporting import SubaccountSnapshot

async with GMXMarket.new() as public:
  opened = await public.shared.client.indexer.trade_action(
    {
      'eventName': {'_eq': 'OrderExecuted'},
      'orderType': {'_eq': 2},
      'marketAddress': {'_in': list(await public.shared.listings())},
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
    grep=r'api\.wallet_balances|reader\.get_account_(positions|orders)$',
  )
)

# %% [markdown]
# ## `snapshot`
#
# `api.wallet_balances` for the wallet's USDC and WETH: GMX gives back what an order did not use as WETH. `contracts.reader` has the collateral of positions and what resting orders hold. A market order that waits raises, since its USDC is in neither place. A position on a market or with a collateral that this package does not serve raises too.
#
# Not included: the wallet's ETH, which no call of the client reads, and what positions have not realized.

# %%
async with Report.new(
  venue='gmx_testnet', address=os.environ['GMX_TESTNET_ADDRESS']
) as testnet:
  [wallet] = (await testnet.snapshot()).snapshot.subaccounts
(wallet.balances, wallet.positions)

# %%
accounts: list[SubaccountSnapshot] = []
left_out: Counter[str] = Counter()
for trader, _ in traders.most_common(15):
  async with Report.new(address=trader) as report:
    try:
      accounts += (await report.snapshot()).snapshot.subaccounts
    except (ApiError, NotImplementedError) as exc:
      left_out[type(exc).__name__] += 1
account = max(accounts, key=lambda account: len(account.positions))
{
  'read': len(accounts),
  'refused': left_out,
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
# | `snapshot` | verified | public, a testnet wallet and other traders' |
# | `history` | not supported | Report history is out of scope |

# %% [markdown]
# ## Catalogue
#
# Every ID the snapshots returned, minus what the catalogue translates for this platform.

# %%
from sdk_dev.catalogue import Ids, gap, load_catalogue

ids = Ids(
  assets={asset for account in accounts for asset in account.balances},
  positions={id for account in accounts for id in account.positions},
)
missing = gap('gmx', ids, load_catalogue())
{'assets': missing.assets, 'positions': missing.positions}
