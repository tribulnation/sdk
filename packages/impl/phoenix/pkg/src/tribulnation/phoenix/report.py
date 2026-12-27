"""Phoenix account snapshots, read by address (every account read is public).

`history()` is not supported: the Report history surface is out of SDK scope (ADR 0016).
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from typing_extensions import AsyncIterable, Collection
from tribulnation.sdk.reporting import (
  HistoryRecord,
  Position,
  Report as SDKReport,
  Snapshot,
  SnapshotRecord,
  SubaccountSnapshot,
)

from .core import COLLATERAL, Shared
from .market.common import Public, step_size


@dataclass(frozen=True, kw_only=True)
class Report(Public, SDKReport):
  """Snapshots of a wallet's first trader account, isolated positions included.

  Phoenix lets a wallet open more trader accounts. What they hold is not reported.
  """

  @classmethod
  def new(cls, *, address: str, account_id: str | None = None):
    """Build a report; it never signs.

    Args:
      address: The wallet that owns the accounts.
      account_id: Root SDK account key; defaults to the venue ID.

    Raises:
      ValueError: The address is empty.
    """
    if not address:
      raise ValueError('A Phoenix report needs the address of the wallet')
    return cls(shared=Shared.new(address=address, account_id=account_id))

  async def snapshot(self, assets: Collection[str] | None = None) -> SnapshotRecord:
    """The collateral and positions of every subaccount of the wallet's first trader account
    that holds something, labelled `<address>:<index>`: 0 is cross margin and each other one
    an isolated position. What the wallet holds in further trader accounts is left out.

    The USDC is before unrealized PnL and unsettled funding. What is in the wallet itself,
    or on its way in or out, is left out.

    Args:
      assets: Ignored: one request returns every balance.
    """
    wallet = self.shared.require_address()
    # A symbol listed again can have other steps.
    await self.shared.markets(refetch=True)
    state = await self.shared.state(ttl=None)
    subaccounts = list[SubaccountSnapshot]()
    for account in state['subaccounts']:
      balances = {COLLATERAL: Decimal(account['collateral']).scaleb(-6)}
      for spot in account.get('spotCollaterals', []):
        balances[spot['symbol']] = Decimal(spot['balance']).scaleb(-spot['decimals'])
      held = {asset: amount for asset, amount in balances.items() if amount}
      positions = {
        row['symbol']: Position(
          size=row['basePositionLots']
          * step_size(await self.shared.market(row['symbol'])),
          avg_price=row['entryPriceUsd'],
        )
        for row in account.get('positions', [])
        if row['basePositionLots']
      }
      if held or positions:
        subaccounts.append(
          SubaccountSnapshot(
            subaccount=f'{wallet}:{account["subaccountIndex"]}',
            balances=held,
            positions=positions,
          )
        )
    snapshot = Snapshot(subaccounts=subaccounts)
    return SnapshotRecord(
      snapshot=snapshot,
      provenance={
        'source': 'api',
        'service': self.venue_id,
        'id': snapshot.time.isoformat(),
      },
    )

  async def history(
    self, start: datetime | None = None, end: datetime | None = None
  ) -> AsyncIterable[HistoryRecord]:
    """Unsupported: the Report history surface is being retired."""
    raise NotImplementedError('Phoenix report history is not supported')
    yield
