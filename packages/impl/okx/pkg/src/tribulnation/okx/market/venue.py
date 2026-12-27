"""OKX's exchanges over one client and one account."""

from dataclasses import dataclass

from typing_extensions import Sequence
from tribulnation.sdk.market import TradingVenue

from .impl.mixin import VenueMixin
from .perp_exchange import OkxPerpExchange
from .spot_exchange import OkxSpotExchange


@dataclass(frozen=True, kw_only=True)
class OkxMarket(VenueMixin, TradingVenue):
  """OKX's spot pairs, and its linear swaps and X-Perps, on one site and one account."""

  async def exchange(self, exchange_id: str, /) -> OkxSpotExchange | OkxPerpExchange:
    """Open `spot` or `perp`.

    Raises:
      ValueError: There is no such exchange.
    """
    if exchange_id == 'spot':
      return OkxSpotExchange(client=self.client, demo=self.demo, cache=self.cache)
    elif exchange_id == 'perp':
      return OkxPerpExchange(client=self.client, demo=self.demo, cache=self.cache)
    else:
      raise ValueError(f'Unknown OKX exchange: {exchange_id!r}. Use spot or perp')

  async def exchanges(self) -> Sequence[TradingVenue.ExchangeDescription]:
    """List the two exchanges."""
    return [
      {'id': 'spot', 'type': 'spot', 'name': 'Spot'},
      {'id': 'perp', 'type': 'perp', 'name': 'Perpetuals'},
    ]
