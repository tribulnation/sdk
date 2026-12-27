"""Backpack account snapshots.

`history()` is not supported: the Report history surface is being retired.
"""

from dataclasses import dataclass
from datetime import datetime
import asyncio

from typing_extensions import AsyncIterable, Collection
from typed_backpack.core import Region
from tribulnation.sdk.reporting import (
  HistoryRecord,
  Position,
  Report as SDKReport,
  Snapshot,
  SnapshotRecord,
  SubaccountSnapshot,
)

from .core import Shared
from .market.common import Public


@dataclass(frozen=True, kw_only=True)
class Report(Public, SDKReport):
  """Snapshots of one account."""

  @classmethod
  def new(
    cls,
    api_secret: str,
    *,
    region: Region = 'global',
    validate: bool = True,
    account_id: str | None = None,
  ):
    """Build a report.

    Args:
      api_secret: The API secret, which the API key derives from.
      region: Where the account was registered.
      validate: Validate responses.
      account_id: Root SDK account key; defaults to the venue ID.
    """
    return cls(
      shared=Shared.new(
        api_secret, region=region, validate=validate, account_id=account_id
      )
    )

  async def snapshot(self, assets: Collection[str] | None = None) -> SnapshotRecord:
    """The account's assets, lent ones included, and its open perpetual positions by
    symbol.

    Args:
      assets: Ignored: one request returns every asset.
    """
    info, positions = await asyncio.gather(
      self.shared.call(self.shared.client.capital.collateral),
      self.shared.positions(ttl=None),
    )
    snapshot = Snapshot(
      subaccounts=[
        SubaccountSnapshot(
          subaccount=self.account_id,
          balances={
            c['symbol']: c['totalQuantity']
            for c in info['collateral']
            if c['totalQuantity']
          },
          positions={
            symbol: Position(size=p['netQuantity'], avg_price=p['entryPrice'])
            for symbol, p in positions.items()
          },
        )
      ]
    )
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
    raise NotImplementedError('Backpack report history is not supported')
    yield
