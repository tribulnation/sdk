"""The Bitstamp trading venue: a `spot` and a `perp` exchange."""

from dataclasses import dataclass

from tribulnation.sdk.market import TradingVenue

from ..core import Shared
from .common import Public
from .exchanges import BitstampPerpExchange, BitstampSpotExchange


@dataclass(frozen=True, kw_only=True)
class BitstampMarket(Public, TradingVenue):
  """Public data of Bitstamp's spot markets and linear perpetuals.

  Market IDs are Bitstamp's names (`BTC/USD`, `BTC/USD-PERP`).
  """

  @classmethod
  def new(cls, *, account_id: str | None = None):
    """Build a venue for public data; no credentials are read.

    Args:
      account_id: Root SDK account key, the first segment of every market ID;
        defaults to the venue ID.
    """
    return cls(shared=Shared.new(account_id=account_id))

  async def exchanges(self) -> list[TradingVenue.ExchangeDescription]:
    """The spot and perpetual exchanges."""
    return [
      {'id': 'spot', 'type': 'spot', 'name': 'Spot'},
      {'id': 'perp', 'type': 'perp', 'name': 'Perpetuals'},
    ]

  async def exchange(
    self, exchange_id: str, /
  ) -> BitstampSpotExchange | BitstampPerpExchange:
    """An exchange by ID.

    Raises:
      ValueError: The ID is neither `spot` nor `perp`.
    """
    if exchange_id == 'spot':
      return BitstampSpotExchange(shared=self.shared)
    elif exchange_id == 'perp':
      return BitstampPerpExchange(shared=self.shared)
    else:
      raise ValueError(f'Unknown Bitstamp exchange: {exchange_id!r}')
