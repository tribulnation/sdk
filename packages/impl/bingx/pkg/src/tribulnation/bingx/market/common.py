"""Shared base object and the parsers the market objects share."""

from dataclasses import dataclass
from decimal import Decimal

from typing_extensions import AsyncContextManager, Iterable, Literal, Mapping
from typed_bingx.wallet.spot_balance import SpotAsset
from tribulnation.sdk import SDK
from tribulnation.sdk.market import Balance

from ..core import Shared, VenueId


@dataclass(frozen=True, kw_only=True)
class Public(SDK):
  """Share one resource owner across venue, exchange and market objects."""

  shared: Shared

  @property
  def venue_id(self) -> VenueId:
    """The venue ID: `'bingx'`, or `'bingx_testnet'` for demo trading."""
    return self.shared.venue_id

  @property
  def account_id(self) -> str:
    """Root SDK account key this object was opened under, else `venue_id`."""
    return self.shared.account_id or self.shared.venue_id

  def resources(self) -> Iterable[AsyncContextManager[object]]:
    """Enter the shared owner through the SDK lifecycle."""
    yield self.shared


def signed(amount: Decimal, side: Literal['BUY', 'SELL']) -> Decimal:
  """An unsigned order or fill amount, negative for a sell."""
  return -amount if side == 'SELL' else amount


def parse_balance(rows: Mapping[str, SpotAsset], asset: str) -> Balance:
  """The balance of one asset, zero when BingX lists none."""
  row = rows.get(asset)
  if row is None:
    return Balance(total=Decimal(0), free=Decimal(0))
  else:
    return Balance(total=row['free'] + row['locked'], free=row['free'])
