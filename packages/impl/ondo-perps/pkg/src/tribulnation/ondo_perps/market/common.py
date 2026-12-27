"""What the venue, its exchanges and its markets share."""

from dataclasses import dataclass
from decimal import Decimal

from typing_extensions import AsyncContextManager, Iterable, Literal
from typed_ondo_perps.schemas import Fill, SpotFill
from tribulnation.sdk import SDK
from tribulnation.sdk.market import Trade

from ..core import COLLATERAL, Kind, Shared, VenueId


@dataclass(frozen=True, kw_only=True)
class Public(SDK):
  """Share one resource owner across venue, exchange and market objects."""

  shared: Shared

  @property
  def venue_id(self) -> VenueId:
    """The deployment's venue ID: `'ondo-perps'`, or `'ondo-perps-testnet'`."""
    return self.shared.venue_id

  @property
  def account_id(self) -> str:
    """Root SDK account key this object was opened under, else `venue_id`."""
    return self.shared.account_id or self.shared.venue_id

  def resources(self) -> Iterable[AsyncContextManager[object]]:
    """Enter the shared owner through the SDK lifecycle."""
    yield self.shared


def signed(size: Decimal, side: Literal['buy', 'sell']) -> Decimal:
  """An unsigned size, negative for a sell."""
  return -size if side == 'sell' else size


def parse_trade(f: Fill | SpotFill, kind: Kind) -> Trade:
  """A fill of the account. A perpetual's fee is in USDC, a spot one in the asset
  received: the base of a buy, USDC of a sell. A rebate Ondo Perps credits apart is left
  out, and stays in `details`."""
  if kind == 'perp':
    fee_asset = COLLATERAL
  else:
    base, _, quote = f['market'].rpartition('-')
    fee_asset = base if f['side'] == 'buy' else quote
  return Trade(
    id=f['id'],
    order_id=f['orderId'],
    client_order_id=f.get('clientOrderId'),
    price=f['price'],
    qty=signed(f['size'], f['side']),
    time=f['time'],
    maker=f['isMaker'],
    fee=Trade.Fee(amount=f['fee'], asset=fee_asset),
    details=f,
  )
