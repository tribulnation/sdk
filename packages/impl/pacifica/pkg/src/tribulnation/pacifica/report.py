"""Pacifica account snapshots, read by address (every account read is public).

`history()` is not supported: the Report history surface is out of SDK scope (ADR 0016).
"""

from dataclasses import dataclass
from datetime import datetime
import asyncio

from typing_extensions import AsyncIterable, Collection
from typed_pacifica.core import Network
from tribulnation.sdk.reporting import (
  HistoryRecord,
  Position,
  Report as SDKReport,
  Snapshot,
  SnapshotRecord,
  SubaccountSnapshot,
)

from .core import COLLATERAL, Shared
from .market.account import require_cross
from .market.common import Public, signed


@dataclass(frozen=True, kw_only=True)
class Report(Public, SDKReport):
  """Snapshots of one account, labelled by its address."""

  @classmethod
  def new(
    cls,
    *,
    address: str | None = None,
    private_key: str | None = None,
    api_key: str | None = None,
    network: Network = 'mainnet',
    validate: bool = True,
    account_id: str | None = None,
  ):
    """Build a report; it never signs.

    Args:
      address: The account's address; enough on its own.
      private_key: The account's own key, when no address is given (its address is used).
      api_key: Raises the rate limits; gives no access.
      network: `mainnet` or `testnet`.
      validate: Validate responses.
      account_id: Root SDK account key; defaults to the venue ID.

    Raises:
      ValueError: Neither an address nor a private key is given.
    """
    if not address and not private_key:
      raise ValueError('A Pacifica report needs the account address')
    return cls(
      shared=Shared.new(
        address=address,
        private_key=private_key,
        api_key=api_key,
        network=network,
        validate=validate,
        account_id=account_id,
      )
    )

  async def snapshot(self, assets: Collection[str] | None = None) -> SnapshotRecord:
    """The account's USDC balance before unrealized PnL, its spot balances, and its open
    perpetual positions by symbol.

    Deposits Pacifica holds back over its deposit cap are left out.

    Args:
      assets: Ignored: one request returns every balance.

    Raises:
      NotImplementedError: The account holds an isolated position.
    """
    account = self.shared.require_account()
    info, positions = await asyncio.gather(
      self.shared.info(ttl=None), self.shared.positions(ttl=None)
    )
    require_cross(positions)
    amounts = {b['symbol']: b['amount'] for b in info['spot_balances']}
    amounts[COLLATERAL] = info['balance']
    snapshot = Snapshot(
      subaccounts=[
        SubaccountSnapshot(
          subaccount=account,
          balances={asset: amount for asset, amount in amounts.items() if amount},
          positions={
            p['symbol']: Position(
              size=signed(p['amount'], p['side']), avg_price=p['entry_price']
            )
            for p in positions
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
    raise NotImplementedError('Pacifica report history is not supported')
    yield
