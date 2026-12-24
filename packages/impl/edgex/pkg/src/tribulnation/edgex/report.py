"""edgeX account snapshots."""

from dataclasses import dataclass
from datetime import datetime

from typing_extensions import AsyncIterable, Collection
from tribulnation.sdk.core import MissingData
from tribulnation.sdk.reporting import (
  HistoryRecord,
  Position,
  Report as SDKReport,
  Snapshot,
  SnapshotRecord,
  SubaccountSnapshot,
)

from .core import COLLATERAL, COLLATERAL_ID, Shared
from .market.account import isolated, perp_position
from .market.common import Public


@dataclass(frozen=True, kw_only=True)
class Report(Public, SDKReport):
  """Snapshots of the edgeX account an API key belongs to."""

  @classmethod
  def new(
    cls,
    *,
    trading_account_id: str | None = None,
    api_key: str | None = None,
    api_secret: str | None = None,
    passphrase: str | None = None,
    validate: bool = True,
    account_id: str | None = None,
  ):
    """Build a report. Unset credentials fall back to `EDGEX_*`; it never signs.

    Args:
      trading_account_id: The edgeX account the API key belongs to
        (`EDGEX_ACCOUNT_ID`).
      api_key: The API key.
      api_secret: Its secret.
      passphrase: Its passphrase.
      validate: Validate responses.
      account_id: Root SDK account key; defaults to the venue ID.
    """
    return cls(
      shared=Shared.new(
        trading_account_id=trading_account_id,
        api_key=api_key,
        api_secret=api_secret,
        passphrase=passphrase,
        validate=validate,
        account_id=account_id,
      )
    )

  async def snapshot(self, assets: Collection[str] | None = None) -> SnapshotRecord:
    """The USDC balance, without unrealized PnL, and the open positions by contract name
    at their average entry price, under the edgeX account's id; zeros are left out.

    Args:
      assets: Ignored: the account holds USDC only.

    Raises:
      NotImplementedError: A position is isolated: edgeX does not say whether the
        balance includes its margin.
      MissingData: edgeX sent no balance, a position without its value, or no margin
        modes.
    """
    asset = await self.shared.asset(ttl=None)
    positions: dict[str, Position] = {}
    for row in asset['positionList']:
      if row['openSize']:
        name = await self.shared.name_of(row['contractId'])
        if isolated(asset, row['contractId']):
          raise NotImplementedError(
            f'edgeX {name}: isolated positions are not supported'
          )
        position = perp_position(asset, await self.shared.contract(name))
        positions[name] = Position(size=position.size, avg_price=position.entry_price)
    for row in asset['collateralList']:
      # `amount` is not a balance: it has the cost of open positions taken out.
      if row['coinId'] == COLLATERAL_ID and 'legacyAmount' in row:
        balance = row['legacyAmount']
        break
    else:
      raise MissingData(
        'edgeX sent no USDC balance', market_id='perp', field='legacyAmount'
      )
    snapshot = Snapshot(
      subaccounts=[
        SubaccountSnapshot(
          subaccount=asset['account']['id'],
          balances={COLLATERAL: balance} if balance else {},
          positions=positions,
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
    """Not supported."""
    raise NotImplementedError('edgeX report history is not supported')
    yield
