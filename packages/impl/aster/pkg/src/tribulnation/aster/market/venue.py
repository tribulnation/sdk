"""The Aster trading venue: spot and linear perpetual exchanges."""

from dataclasses import dataclass
from functools import cached_property
from typing_extensions import Sequence
from tribulnation.sdk.market import TradingVenue
from ..core import Public
from .exchanges import PerpExchange, SpotExchange


@dataclass(frozen=True, kw_only=True)
class AsterMarket(Public, TradingVenue):
  """One Aster account's spot and perpetual exchanges, sharing its client."""

  @cached_property
  def spot(self) -> SpotExchange:
    """The spot exchange."""
    return SpotExchange(shared=self.shared)

  @cached_property
  def perp(self) -> PerpExchange:
    """The perpetual exchange."""
    return PerpExchange(shared=self.shared)

  async def exchanges(self) -> Sequence[TradingVenue.ExchangeDescription]:
    """List the spot and perpetual exchanges."""
    return [
      {'id': 'spot', 'type': 'spot', 'name': 'Spot'},
      {'id': 'perp', 'type': 'perp', 'name': 'Linear Perpetuals'},
    ]

  async def exchange(self, exchange_id: str, /) -> SpotExchange | PerpExchange:
    """Resolve `spot` or a perpetual exchange (see `perp_exchange`)."""
    if exchange_id == 'spot':
      return self.spot
    elif exchange_id.partition('.')[0] == 'perp':
      return await self.perp_exchange(exchange_id)
    else:
      raise ValueError(f'Unknown Aster exchange: {exchange_id}')

  async def perp_exchange(self, exchange_id: str, /) -> PerpExchange:
    """Resolve `perp`, or `perp.<asset>` (`perp.USD1`): the same contracts, with the pool of
    that margin asset as its collateral. `PerpMarket.collateral_id()` names them so.

    Raises:
      ValueError: There is no such exchange, or no contract is margined in the asset.
    """
    name, _, asset = exchange_id.partition('.')
    if exchange_id == 'perp':
      return self.perp
    elif name == 'perp' and asset in await self.shared.contract_assets():
      return PerpExchange(shared=self.shared, asset=asset)
    else:
      raise ValueError(f'Unknown Aster perpetual exchange: {exchange_id}')
