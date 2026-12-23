# %% [markdown]
# # edgex `report` PoC
#
# Maps `typed_edgex` onto the SDK `report` surface, one method per cell. The rules, and how a typed-client issue is reported in `typed-client-issues.md`, are in `.agents/skills/sdk-poc/SKILL.md`.
#
# Everything here needs an API key, and no account was available: the mapping is written from edgeX's documentation and is not yet verified on a live account. It reads with the API key alone, so the signer key is dropped from the environment first.

# %%
# not executed: needs an account
from contextlib import AsyncExitStack
from datetime import datetime
from typing_extensions import AsyncIterable, Collection
import os

from dotenv import load_dotenv
from typed_edgex import EdgeX

from tribulnation.sdk.reporting import (
  HistoryRecord,
  Position,
  Snapshot,
  SnapshotRecord,
  SubaccountSnapshot,
)

load_dotenv()
os.environ.pop('EDGEX_SIGNER_PRIVATE_KEY', None)

stack = AsyncExitStack()
client = await stack.enter_async_context(EdgeX.new())

# %% [markdown]
# ## Surface
#
# What the client exposes. Widen or narrow the filter until every endpoint the mapping below uses is listed here.

# %%
from sdk_dev.surface import surface

print(surface('typed_edgex', 'EdgeX', grep=r'account\.asset$|meta\.metadata'))


# %% [markdown]
# ## `snapshot`
#
# `account.asset`: the USDC balance without unrealized PnL (`legacyAmount`; `amount` has the cost of open positions taken out) and the open positions at their average entry price, by contract name.


# %%
# not executed: needs an account
async def snapshot(assets: Collection[str] | None = None) -> SnapshotRecord:
  names = {
    c['contractId']: c['contractName']
    for c in (await client.meta.metadata())['contractList']
  }
  asset = await client.account.asset()
  prices = {
    row['contractId']: row['avgEntryPrice'] for row in asset['positionAssetList']
  }
  [usdc] = [row for row in asset['collateralList'] if row['coinId'] == '1000']
  assert 'legacyAmount' in usdc
  snap = Snapshot(
    subaccounts=[
      SubaccountSnapshot(
        subaccount=asset['account']['id'],
        balances={'USDC': usdc['legacyAmount']},
        positions={
          names[row['contractId']]: Position(
            size=row['openSize'], avg_price=prices[row['contractId']]
          )
          for row in asset['positionList']
          if row['openSize']
        },
      )
    ]
  )
  return SnapshotRecord(
    snapshot=snap,
    provenance={'source': 'api', 'service': 'edgex', 'id': snap.time.isoformat()},
  )


record = await snapshot()
[(len(sub.balances), len(sub.positions)) for sub in record.snapshot.subaccounts]


# %% [markdown]
# ## `history`
#
# Not supported: the Report history surface is out of SDK scope (ADR 0016).


# %%
async def history(
  start: datetime | None = None, end: datetime | None = None
) -> AsyncIterable[HistoryRecord]:
  raise NotImplementedError('edgeX report history is not supported')
  yield


'not supported'


# %% [markdown]
# ## Coverage
#
# Status is one of `verified` (executed live, real data), `empty` (executed live, nothing to show on this account), `blocked` (a typed-client issue, numbered in `typed-client-issues.md`), `not supported` (the venue has no such data) or `not attempted`.
#
# | method | status | note |
# |---|---|---|
# | `snapshot` | not attempted | needs an account; mapped from edgeX's documentation |
# | `history` | not supported | Report history is out of scope |

# %% [markdown]
# ## Catalogue
#
# Every ID the verified methods returned, minus what the catalogue translates for this platform. Anything listed is a catalogue addition to make, not something to rename here: the SDK emits venue-native IDs and the catalogue maps them.

# %%
# not executed: needs an account
from sdk_dev.catalogue import Ids, gap, load_catalogue

ids = Ids()
for sub in record.snapshot.subaccounts:
  ids.merge(Ids(assets=set(sub.balances), positions=set(sub.positions)))
gap('edgex', ids, load_catalogue())

# %% [markdown]
# ## Cleanup

# %%
# not executed: needs an account
await stack.aclose()
