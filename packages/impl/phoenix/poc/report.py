# %% [markdown]
# # Phoenix `report` PoC
#
# The SDK `report` surface over `typed_phoenix`. The rules, and how a typed-client issue is reported in `typed-client-issues.md`, are in `.agents/skills/sdk-poc/SKILL.md`.
#
# Phoenix serves any wallet's account without a login, so the cells read two public traders, whose addresses come from the environment: `PHOENIX_HOLDER` and `PHOENIX_BOT`. The wallet's address is all a report needs.

# %%
from decimal import Decimal
from typing_extensions import Collection
import os

from tribulnation.sdk.reporting import (
  Position,
  Snapshot,
  SnapshotRecord,
  SubaccountSnapshot,
)
from typed_phoenix import Phoenix

client = Phoenix.new(public=True)
"""Public: reads no credentials."""

HOLDER = os.environ['PHOENIX_HOLDER']
BOT = os.environ['PHOENIX_BOT']
"""Holds cbBTC as collateral, besides USDC."""

listed = {row['symbol']: row for row in (await client.exchange.get())['markets']}

# %% [markdown]
# ## Surface
#
# Every endpoint the mapping uses.

# %%
from sdk_dev.surface import surface

print(surface('typed_phoenix', 'Phoenix', grep=r'^trader\.state\(|^exchange\.get\('))

# %% [markdown]
# ## `snapshot`
#
# `trader.state`, one call. Every subaccount that holds something is its own `SubaccountSnapshot`, labelled `<wallet>:<index>`: 0 is cross margin and the others are isolated positions, whose money is not in the cross account.
#
# The USDC is the collateral before unrealized profit and before funding that has not settled. USDC in the wallet itself is not on Phoenix and is left out, as is what waits in a withdrawal or a transfer between accounts.


# %%
async def snapshot(
  wallet: str, assets: Collection[str] | None = None
) -> SnapshotRecord:
  """The balances and positions of every subaccount."""
  state = (await client.trader.state(wallet))['snapshot']
  accounts = list[SubaccountSnapshot]()
  for account in state['subaccounts']:
    balances = {'USDC': Decimal(account['collateral']).scaleb(-6)}
    for spot in account.get('spotCollaterals', []):
      balances[spot['symbol']] = Decimal(spot['balance']).scaleb(-spot['decimals'])
    positions = {
      row['symbol']: Position(
        size=Decimal(row['basePositionLots']).scaleb(
          -listed[row['symbol']]['baseLotsDecimals']
        ),
        avg_price=row['entryPriceUsd'],
      )
      for row in account.get('positions', [])
      if row['basePositionLots']
    }
    held = {asset: amount for asset, amount in balances.items() if amount}
    if held or positions:
      accounts.append(
        SubaccountSnapshot(
          subaccount=f'{wallet}:{account["subaccountIndex"]}',
          balances=held,
          positions=positions,
        )
      )
  taken = Snapshot(subaccounts=accounts)
  return SnapshotRecord(
    snapshot=taken,
    provenance={'source': 'api', 'service': 'phoenix', 'id': taken.time.isoformat()},
  )


records = [await snapshot(wallet) for wallet in (HOLDER, BOT)]
for record in records:
  for account in record.snapshot.subaccounts:
    shown = list(account.positions.items())[:2]
    print(account.subaccount, account.balances, len(account.positions), shown)

# %% [markdown]
# ## `history`
#
# Not supported: the Report history surface is out of SDK scope (ADR 0016).

# %% [markdown]
# ## Coverage
#
# Status is one of `verified` (executed live, real data), `empty` (executed live, nothing to show), `blocked` (a typed-client issue), `not supported` (the venue has no such data) or `not attempted`.
#
# | method | status | note |
# |---|---|---|
# | `snapshot` | verified | cross accounts of two traders; no isolated account that holds something was found |
# | `history` | not supported | Report history is out of scope |

# %% [markdown]
# ## Catalogue
#
# Every id the snapshots returned, minus what the catalogue translates for this platform.

# %%
from sdk_dev.catalogue import Ids, gap, load_catalogue

ids = Ids(
  assets={asset for r in records for asset in r.snapshot.balances},
  positions={symbol for r in records for symbol in r.snapshot.positions},
)
missing = gap('phoenix', ids, load_catalogue())
missing.assets, len(missing.positions), len(ids.positions)
