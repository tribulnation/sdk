"""The Bitstamp trading venue: a `spot` and a `perp` exchange."""

from dataclasses import dataclass

from tribulnation.sdk.market import TradingVenue

from ..core import Shared
from .common import Public
from .exchanges import BitstampPerpExchange, BitstampSpotExchange


@dataclass(frozen=True, kw_only=True)
class BitstampMarket(Public, TradingVenue):
  """Bitstamp's spot markets and linear perpetuals: public data and, with an API key, one
  account's spot balances and orders.

  Market IDs are Bitstamp's names (`BTC/USD`, `BTC/USD-PERP`).
  """

  @classmethod
  def new(
    cls,
    *,
    api_key: str | None = None,
    api_secret: str | None = None,
    account_id: str | None = None,
  ):
    """Build a venue for one account, or for public data without a key and its secret.
    The environment is never read.

    Args:
      api_key: The account's API key.
      api_secret: The key's secret.
      account_id: Root SDK account key, the first segment of every market ID;
        defaults to the venue ID.
    """
    return cls(
      shared=Shared.new(api_key=api_key, api_secret=api_secret, account_id=account_id)
    )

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
