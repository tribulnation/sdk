"""Gate's exchanges over one client and one account."""

from dataclasses import dataclass

from typing_extensions import Sequence
from tribulnation.sdk.market import TradingVenue

from .impl.mixin import VenueMixin
from .perp_exchange import GatePerpExchange
from .spot_exchange import GateSpotExchange


@dataclass(frozen=True, kw_only=True)
class GateMarket(VenueMixin, TradingVenue):
  """Gate's spot pairs and its USDT perpetuals, on one account."""

  async def exchange(self, exchange_id: str, /) -> GateSpotExchange | GatePerpExchange:
    """Open `spot` or `perp`.

    Raises:
      ValueError: There is no such exchange.
    """
    if exchange_id == 'spot':
      return GateSpotExchange(
        client=self.client, testnet=self.testnet, cache=self.cache
      )
    elif exchange_id == 'perp':
      return GatePerpExchange(
        client=self.client, testnet=self.testnet, cache=self.cache
      )
    else:
      raise ValueError(f'Unknown Gate exchange: {exchange_id!r}. Use spot or perp')

  async def exchanges(self) -> Sequence[TradingVenue.ExchangeDescription]:
    """List the two exchanges."""
    return [
      {'id': 'spot', 'type': 'spot', 'name': 'Spot'},
      {'id': 'perp', 'type': 'perp', 'name': 'USDT perpetuals'},
    ]
